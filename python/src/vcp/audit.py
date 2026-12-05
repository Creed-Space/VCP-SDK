"""
VCP Audit Module

Privacy-preserving audit logging for VCP operations.
"""

import hashlib
import inspect
import json
import logging
import os
import tempfile
import threading
import uuid
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from enum import Enum
from typing import Any

from .metrics import vcp_audit_events_total

logger = logging.getLogger(__name__)

# Per-process random salt for privacy hashing. Makes hashes non-reversible
# from known inputs while remaining deterministic within a process lifetime
# (required for purge_by_session matching).
_PRIVACY_SALT: bytes = os.urandom(32)


class AuditLevel(Enum):
    """Audit log detail levels."""

    MINIMAL = "minimal"
    STANDARD = "standard"
    FULL = "full"
    DIAGNOSTIC = "diagnostic"


@dataclass
class AuditEntry:
    """A VCP audit log entry."""

    timestamp: datetime
    session_id_hash: str
    verification_result: str
    checks_passed: list[str]
    bundle_id_hash: str
    content_hash: str
    issuer_hash: str
    version: str
    manifest_signature: str
    audit_level: AuditLevel = AuditLevel.STANDARD

    # Optional fields for higher audit levels
    request_id: str | None = None
    duration_ms: int | None = None
    token_count: int | None = None
    content_preview: str | None = None  # For diagnostic level only

    def to_dict(self) -> dict[str, Any]:
        """Convert to dictionary for logging.

        Respects Amendment J audit tier boundaries:
            minimal:    bundle ID hash, content hash, verification result only
            standard:   + timestamps, session, issuer, version, signature
            full:       + duration, token count (complete manifest, no content)
            diagnostic: + content preview (first 100 chars)
        """
        verification: dict[str, Any] = {
            "result": self.verification_result,
        }
        bundle_ref: dict[str, Any] = {
            "id_hash": self.bundle_id_hash,
            "content_hash": self.content_hash,
        }
        result: dict[str, Any] = {
            "vcp_audit_version": "1.1",
            "audit_level": self.audit_level.value,
            "verification": verification,
            "bundle_ref": bundle_ref,
        }

        # MINIMAL: only bundle hash + verification result (above)

        # STANDARD+: add timestamps, session, issuer, version, signature, checks
        if self.audit_level in (
            AuditLevel.STANDARD,
            AuditLevel.FULL,
            AuditLevel.DIAGNOSTIC,
        ):
            result["timestamp"] = _format_utc_timestamp(self.timestamp)
            result["session_id_hash"] = self.session_id_hash
            result["manifest_signature"] = self.manifest_signature
            verification["checks_passed"] = self.checks_passed
            bundle_ref["issuer_hash"] = self.issuer_hash
            bundle_ref["version"] = self.version

            if self.request_id:
                result["request_id"] = self.request_id

        # FULL+: add duration, token count
        if self.audit_level in (AuditLevel.FULL, AuditLevel.DIAGNOSTIC):
            if self.duration_ms is not None:
                verification["duration_ms"] = self.duration_ms
            if self.token_count is not None:
                bundle_ref["token_count"] = self.token_count

        # DIAGNOSTIC only: content preview
        if self.audit_level == AuditLevel.DIAGNOSTIC and self.content_preview:
            bundle_ref["content_preview"] = self.content_preview

        return result

    def to_json(self, indent: int | None = None) -> str:
        """Serialize to JSON."""
        return json.dumps(self.to_dict(), indent=indent)


def _format_utc_timestamp(value: datetime) -> str:
    """Format a datetime as RFC 3339 UTC with a single trailing ``Z``.

    Naive datetimes are treated as UTC; aware datetimes are converted.
    """
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def _hash_for_privacy(value: str, salt: bytes | None = None) -> str:
    """Hash a value for privacy-preserving logging.

    Uses a per-process random salt by default so hashes are not reversible
    from known inputs, but remain deterministic within the same process
    (required for purge_by_session matching). Pass a stable ``salt`` to make
    hashes comparable across process restarts.
    """
    salted = (salt if salt is not None else _PRIVACY_SALT) + value.encode()
    return f"sha256:{hashlib.sha256(salted).hexdigest()[:32]}"


class AuditLogger:
    """Privacy-preserving audit logger for VCP operations."""

    def __init__(
        self,
        level: AuditLevel = AuditLevel.STANDARD,
        log_callback: Callable[[AuditEntry], None] | None = None,
        privacy_salt: bytes | None = None,
        *,
        serialize_sinks: bool = False,
    ):
        """
        Initialize audit logger.

        Args:
            level: Detail level for logging
            log_callback: Function to call with audit entries
                         (entry: AuditEntry) -> None
            privacy_salt: Optional stable secret salt for privacy hashing.
                         Defaults to a per-process random salt, in which case
                         :meth:`purge_by_session` can only match entries and
                         exported files produced by this process. Operators
                         that need cross-restart purges must supply a stable
                         secret salt and re-register exported paths with
                         :meth:`track_exported_path`.
            serialize_sinks: Fixed opt-in for serialized, synchronous sink delivery
                         and purge operations. The host must ensure sinks never
                         re-enter this logger on the same thread, wait on blocked
                         mutating operations, or continue writes after returning.
                         Cross-thread/inter-logger dependency cycles and other
                         producers require host-owned ordering.
                         Legacy callbacks remain supported without these guarantees.

        Working if admitted deliveries finish before purge handlers and tombstones,
        same-thread reentry fails promptly, and external erasure remains unverified.
        """
        if not isinstance(serialize_sinks, bool):
            raise TypeError("serialize_sinks must be a boolean")
        self.level = level
        self._log_callback: Callable[[AuditEntry], Any] | None = log_callback
        self._privacy_salt = privacy_salt
        self._entries: list[AuditEntry] = []
        self._exported_paths: list[str] = []
        self._purge_handlers: list[Callable[[str, str], Any]] = []
        self._lock = threading.Lock()
        self._serialize_sinks = serialize_sinks
        self._sink_lock = threading.Lock()
        self._sink_context = threading.local()

    def _reject_sink_reentry(self) -> None:
        if self._serialize_sinks and getattr(self._sink_context, "active", False):
            raise RuntimeError("Serialized audit sinks forbid reentry into this logger")

    @contextmanager
    def _sink_operation(self) -> Iterator[None]:
        self._reject_sink_reentry()
        if not self._serialize_sinks:
            yield
            return
        with self._sink_lock:
            try:
                self._sink_context.active = True
                yield
            finally:
                self._sink_context.active = False

    def _require_synchronous_result(self, result: Any) -> None:
        if self._serialize_sinks and inspect.isawaitable(result):
            if inspect.iscoroutine(result):
                result.close()
            raise TypeError("Serialized audit sinks require synchronous completion")

    def _deliver_callback(self, entry: AuditEntry) -> None:
        if self._log_callback:
            result = self._log_callback(entry)
            self._require_synchronous_result(result)

    def _append_and_deliver(self, entry: AuditEntry, event_type: str) -> None:
        with self._sink_operation():
            with self._lock:
                self._entries.append(entry)
            vcp_audit_events_total.labels(event_type=event_type).inc()
            self._deliver_callback(entry)

    def _hash(self, value: str) -> str:
        """Privacy-hash ``value`` with this logger's salt."""
        return _hash_for_privacy(value, self._privacy_salt)

    def track_exported_path(self, path: str) -> None:
        """Register a previously exported JSON file for future purges.

        :meth:`export_json` tracks paths automatically for the lifetime of
        the process; call this after a restart to re-attach earlier exports.
        """
        with self._sink_operation():
            with self._lock:
                if path not in self._exported_paths:
                    self._exported_paths.append(path)

    def log_verification(
        self,
        bundle: Any,  # Bundle
        result: Any,  # VerificationResult
        session_id: str,
        request_id: str | None = None,
        duration_ms: int | None = None,
    ) -> AuditEntry:
        """
        Log a verification operation.

        Args:
            bundle: Verified bundle
            result: Verification result
            session_id: Session identifier (will be hashed)
            request_id: Optional request ID (will be hashed)
            duration_ms: Verification duration in milliseconds

        Returns:
            Created audit entry
        """
        self._reject_sink_reentry()
        from .types import VerificationResult

        manifest = bundle.manifest

        # Map outcomes to checks guaranteed to have completed. Enum ordinals
        # are wire identifiers, not pipeline-stage indexes, and the same
        # outcome can occur at more than one stage. Keep this conservative.
        checks_by_result: dict[VerificationResult, list[str]] = {
            VerificationResult.VALID: [
                "size",
                "hash",
                "issuer",
                "signature",
                "auditor",
                "attestation",
                "revocation",
                "temporal",
                "replay",
                "budget",
                "scope",
                "content_safety",
            ],
            VerificationResult.HASH_MISMATCH: ["size"],
            VerificationResult.UNTRUSTED_ISSUER: ["size", "hash"],
            VerificationResult.INVALID_SIGNATURE: ["size", "hash", "issuer"],
            VerificationResult.UNTRUSTED_AUDITOR: [
                "size",
                "hash",
                "issuer",
                "signature",
            ],
            VerificationResult.INVALID_ATTESTATION: [
                "size",
                "hash",
                "issuer",
                "signature",
                "auditor",
            ],
            VerificationResult.REVOKED: [
                "size",
                "hash",
                "issuer",
                "signature",
                "auditor",
                "attestation",
            ],
            VerificationResult.REVOCATION_UNAVAILABLE: [
                "size",
                "hash",
                "issuer",
                "signature",
                "auditor",
                "attestation",
            ],
            VerificationResult.NOT_YET_VALID: [
                "size",
                "hash",
                "issuer",
                "signature",
                "auditor",
                "attestation",
                "revocation",
            ],
            VerificationResult.EXPIRED: [
                "size",
                "hash",
                "issuer",
                "signature",
                "auditor",
                "attestation",
                "revocation",
            ],
            VerificationResult.FUTURE_TIMESTAMP: [
                "size",
                "hash",
                "issuer",
                "signature",
                "auditor",
                "attestation",
                "revocation",
            ],
            VerificationResult.REPLAY_DETECTED: [
                "size",
                "hash",
                "issuer",
                "signature",
                "auditor",
                "attestation",
                "revocation",
                "temporal",
            ],
            VerificationResult.BUDGET_EXCEEDED: [
                "size",
                "hash",
                "issuer",
                "signature",
                "auditor",
                "attestation",
                "revocation",
                "temporal",
                "replay",
            ],
            VerificationResult.SCOPE_MISMATCH: [
                "size",
                "hash",
                "issuer",
                "signature",
                "auditor",
                "attestation",
                "revocation",
                "temporal",
                "replay",
                "budget",
            ],
        }
        checks = checks_by_result.get(result, [])

        # Extract signature value (truncated for log)
        sig = manifest.signature.value
        if sig.startswith("base64:"):
            sig = sig[7:]
        sig_truncated = sig[:32] + "..." if len(sig) > 32 else sig

        entry = AuditEntry(
            timestamp=datetime.now(timezone.utc),
            session_id_hash=self._hash(session_id),
            verification_result=result.name,
            checks_passed=checks,
            bundle_id_hash=self._hash(manifest.bundle.id),
            content_hash=manifest.bundle.content_hash,
            issuer_hash=self._hash(manifest.issuer.id),
            version=manifest.bundle.version,
            manifest_signature=sig_truncated,
            audit_level=self.level,
            request_id=(self._hash(request_id) if request_id else None),
            duration_ms=(
                duration_ms if self.level in (AuditLevel.FULL, AuditLevel.DIAGNOSTIC) else None
            ),
            token_count=(
                manifest.budget.token_count
                if self.level in (AuditLevel.FULL, AuditLevel.DIAGNOSTIC)
                else None
            ),
            content_preview=(bundle.content[:100] if self.level == AuditLevel.DIAGNOSTIC else None),
        )

        self._append_and_deliver(entry, "verification")

        return entry

    def get_entries(self, since: datetime | None = None) -> list[AuditEntry]:
        """
        Get audit entries.

        Args:
            since: Only return entries after this time

        Returns:
            List of audit entries
        """
        self._reject_sink_reentry()
        with self._lock:
            if since:
                return [e for e in self._entries if e.timestamp > since]
            return list(self._entries)

    def log_privacy_filter(
        self,
        platform_id: str,
        session_id: str,
        fields_shared: int,
        fields_withheld: int,
        constraint_flags_active: int,
    ) -> AuditEntry:
        """Log a privacy filtering operation (Amendment J §5).

        Creates a lightweight audit entry recording that context was filtered
        for a platform. Private field values are never included — only counts.

        Args:
            platform_id: Platform identifier (will be hashed)
            session_id: Session identifier (will be hashed)
            fields_shared: Number of fields shared
            fields_withheld: Number of fields withheld
            constraint_flags_active: Number of active boolean constraint flags

        Returns:
            Created audit entry
        """
        self._reject_sink_reentry()
        # Only include session_id_hash at FULL+ tier. At STANDARD, the
        # privacy-filter event (which records that context was *withheld*)
        # should not itself emit a linkable session identifier.
        include_session = self.level in (AuditLevel.FULL, AuditLevel.DIAGNOSTIC)

        entry = AuditEntry(
            timestamp=datetime.now(timezone.utc),
            session_id_hash=(self._hash(session_id) if include_session else "redacted"),
            verification_result="PRIVACY_FILTER",
            checks_passed=[
                f"shared:{fields_shared}",
                f"withheld:{fields_withheld}",
                f"constraints:{constraint_flags_active}",
                "private_fields_exposed:0",
            ],
            bundle_id_hash=self._hash(platform_id),
            content_hash="n/a",
            issuer_hash="n/a",
            version="n/a",
            manifest_signature="n/a",
            audit_level=self.level,
        )

        self._append_and_deliver(entry, "privacy_filter")

        return entry

    def clear(self) -> None:
        """Clear stored entries."""
        with self._sink_operation():
            with self._lock:
                self._entries.clear()

    def register_purge_handler(
        self,
        handler: Callable[[str, str], dict[str, Any]],
    ) -> None:
        """Register an external sink's purge handler.

        When :meth:`purge_by_session` runs, each registered handler is
        called with ``(session_id_hash, purge_id)`` and should delete
        that session's data from its store, returning a dict describing
        attempted processing (included verbatim in the receipt). A result
        dictionary is host-provided evidence, never verification of deletion.
        Serialized purges use a stable handler snapshot; later registrations apply
        next time. Legacy purges retain live-list iteration.

        If ``log_callback`` is set without any purge handler, purge_by_session
        will log a warning — the callback sink likely holds data that won't
        be reached.

        Args:
            handler: ``(session_id_hash: str, purge_id: str) -> dict[str, Any]``
        """
        with self._sink_operation():
            with self._lock:
                self._purge_handlers.append(handler)

    def purge_by_session(self, session_id: str) -> dict[str, Any]:
        """Attempt session-scoped audit deletion and report processing coverage.

        Attempts to purge matching entries from:
        1. The in-memory entry list
        2. Any JSON files previously written via :meth:`export_json`
        3. Any external sinks via registered purge handlers

        Matching requires a stored session hash; redacted entries and MINIMAL
        exports cannot be matched this way. Cross-restart matching requires a
        stable salt and reattached paths. Previously returned references,
        unregistered copies and other producers remain host responsibilities.
        Handler dictionaries may contain identifiers; the receipt does not
        establish complete erasure or regulatory compliance.

        Opted-in ordering begins at admission to the operation barrier. A
        concurrent emission admitted after purge is a new permitted operation,
        even if its preparation began earlier. Synchronous sinks must not
        re-enter any public method of this logger on the same thread or wait
        for work blocked on its mutating operations. Independent-thread getters
        remain shallow snapshots, not purge-completion acknowledgments.
        Failures can occur after insertion or deletion; nothing is transactional.
        Legacy tombstones retain the session hash; opted-in tombstones redact it.

        Args:
            session_id: Raw session identifier (will be hashed for comparison)

        Returns:
            Tombstone receipt dict with purge_id, timestamp, entries_removed,
            files_purged, external_sink_results, and scope description.
        """
        with self._sink_operation():
            target_hash = self._hash(session_id)
            purge_id = str(uuid.uuid4())

            with self._lock:
                before = len(self._entries)
                self._entries = [e for e in self._entries if e.session_id_hash != target_hash]
                removed = before - len(self._entries)

                # Scrub exported JSON files while still holding the lock so
                # concurrent export_json() calls cannot interleave.
                files_purged = self._purge_exported_files(target_hash)
                handlers = (
                    tuple(self._purge_handlers) if self._serialize_sinks else self._purge_handlers
                )
            total_file_entries = sum(files_purged.values())

            # Propagate purge to registered external sinks
            external_results: list[dict[str, Any]] = []
            handler_failed = False
            for handler in handlers:
                try:
                    result = handler(target_hash, purge_id)
                    self._require_synchronous_result(result)
                    if self._serialize_sinks and not isinstance(result, dict):
                        raise TypeError("Serialized purge handlers must return a dictionary")
                    external_results.append(result)
                except Exception:
                    handler_failed = True
                    logger.exception(
                        "[GDPR] External purge handler failed for purge_id=%s",
                        purge_id,
                    )
                    external_results.append({"error": "handler raised exception"})

            # Warn if log_callback is set but no purge handlers are registered.
            if self._log_callback and not handlers:
                logger.warning(
                    "[GDPR] log_callback is set but no purge handlers are registered. "
                    "Data delivered to the callback sink may not be purged. "
                    "Registered handlers declare attempted scope; "
                    "external erasure remains unverified."
                )

            if removed > 0 or total_file_entries > 0 or external_results:
                vcp_audit_events_total.labels(event_type="purge").inc()

            scope_parts = ["in-memory audit entries", "tracked exported JSON files"]
            if handlers:
                scope_parts.append(f"{len(handlers)} external sink(s) (purge handlers attempted)")

            external_status = "not_configured"
            if self._log_callback or handlers:
                external_status = "handler_failed" if handler_failed else "unverified"

            tombstone: dict[str, Any] = {
                "purge_id": purge_id,
                "timestamp": _format_utc_timestamp(datetime.now(timezone.utc)),
                "entries_removed": removed,
                "file_entries_removed": total_file_entries,
                "files_purged": files_purged,
                "external_sink_results": external_results,
                "scope": " + ".join(scope_parts),
                "sink_ordering": "serialized" if self._serialize_sinks else "legacy_unordered",
                "external_purge_status": external_status,
            }

            if self._log_callback and (removed > 0 or total_file_entries > 0 or external_results):
                purge_entry = AuditEntry(
                    timestamp=datetime.now(timezone.utc),
                    session_id_hash="redacted" if self._serialize_sinks else target_hash,
                    verification_result="PURGE_TOMBSTONE",
                    checks_passed=[
                        f"memory_removed:{removed}",
                        f"file_removed:{total_file_entries}",
                        f"external_sinks:{len(external_results)}",
                    ],
                    bundle_id_hash=purge_id,
                    content_hash="n/a",
                    issuer_hash="n/a",
                    version="n/a",
                    manifest_signature="n/a",
                    audit_level=self.level,
                )
                self._deliver_callback(purge_entry)

            return tombstone

    def export_json(self, path: str) -> None:
        """Export entries to JSON file.

        The path is tracked so that :meth:`purge_by_session` can also
        scrub session data from previously exported files.
        """
        with self._sink_operation():
            with self._lock:
                with open(path, "w", encoding="utf-8") as f:
                    entries = [e.to_dict() for e in self._entries]
                    json.dump({"entries": entries}, f, indent=2)
                if path not in self._exported_paths:
                    self._exported_paths.append(path)

    def _purge_exported_files(self, session_id_hash: str) -> dict[str, int]:
        """Remove entries matching session_id_hash from all exported JSON files.

        Rewrites each file using atomic replacement with a same-directory
        temporary file. Rewritten exports have owner-only POSIX permissions
        (0600); previous file metadata is not preserved. Files that no longer
        exist are silently skipped and removed from the tracking list.

        Returns:
            Dict mapping file path to number of entries removed from that file.
        """
        results: dict[str, int] = {}
        surviving_paths: list[str] = []

        for path in self._exported_paths:
            if not os.path.isfile(path):
                continue
            surviving_paths.append(path)

            with open(path, encoding="utf-8") as f:
                data = json.load(f)

            entries = data.get("entries", [])
            before = len(entries)
            filtered = [e for e in entries if e.get("session_id_hash") != session_id_hash]
            removed = before - len(filtered)

            if removed > 0:
                tmp_path: str | None = None
                data["entries"] = filtered
                try:
                    # Exclusive creation uses owner-only permissions (0600).
                    with tempfile.NamedTemporaryFile(
                        mode="w",
                        encoding="utf-8",
                        dir=os.path.dirname(os.path.abspath(path)),
                        prefix=".vcp-audit-",
                        suffix=".purge.tmp",
                        delete=False,
                    ) as f:
                        tmp_path = f.name
                        json.dump(data, f, indent=2)
                    os.replace(tmp_path, path)
                    tmp_path = None
                finally:
                    if tmp_path is not None:
                        try:
                            os.unlink(tmp_path)
                        except FileNotFoundError:
                            pass
                        except OSError:
                            try:
                                logger.warning("Audit purge temporary-file cleanup failed")
                            except Exception:
                                # A custom logging sink must not replace the rewrite error.
                                pass
                results[path] = removed

        self._exported_paths = surviving_paths
        return results
