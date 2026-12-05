"""
Tests for vcp.audit — Amendment J privacy-preserving audit logging.

Verifies:
    - Audit tier boundaries (minimal/standard/full/diagnostic)
    - GDPR log purge (right to erasure)
    - Privacy filter audit events
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from threading import Event, Lock, get_ident
from types import SimpleNamespace

import pytest

from vcp.audit import AuditEntry, AuditLevel, AuditLogger, _hash_for_privacy
from vcp.types import VerificationResult

# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


def _make_entry(level: AuditLevel = AuditLevel.STANDARD, **kwargs) -> AuditEntry:
    """Create a test audit entry with sensible defaults."""
    defaults = dict(
        timestamp=datetime(2026, 1, 10, 12, 0, 0, tzinfo=timezone.utc),
        session_id_hash=_hash_for_privacy("sess-1"),
        verification_result="VALID",
        checks_passed=["size", "schema", "signature"],
        bundle_id_hash=_hash_for_privacy("bundle-1"),
        content_hash="sha256:abc123",
        issuer_hash=_hash_for_privacy("issuer-1"),
        version="1.2.0",
        manifest_signature="base64sig...",
        audit_level=level,
        request_id=_hash_for_privacy("req-1"),
        duration_ms=42,
        token_count=500,
        content_preview="First 100 chars of content...",
    )
    defaults.update(kwargs)
    return AuditEntry(**defaults)


# ---------------------------------------------------------------------------
# Serialized sink admission and purge
# ---------------------------------------------------------------------------


def _emit(logger: AuditLogger, kind: str, session: str = "user-A") -> AuditEntry:
    if kind == "privacy":
        return logger.log_privacy_filter("platform", session, 1, 2, 1)
    manifest = SimpleNamespace(
        bundle=SimpleNamespace(id="bundle", content_hash="sha256:test", version="1.0.0"),
        issuer=SimpleNamespace(id="issuer"),
        signature=SimpleNamespace(value="base64:test"),
        budget=SimpleNamespace(token_count=1),
    )
    return logger.log_verification(
        SimpleNamespace(manifest=manifest, content="test"), VerificationResult.VALID, session
    )


class _ObservedBarrier:
    """Expose real lock contention and ownership without changing exclusion."""

    def __init__(self) -> None:
        self._lock = Lock()
        self.waiting = Event()
        self.owner: int | None = None

    def __enter__(self):
        if self._lock.locked():
            self.waiting.set()
        self._lock.acquire()
        self.owner = get_ident()
        return self

    def __exit__(self, *_exception):
        self.owner = None
        self._lock.release()


class TestSerializedSinks:
    @pytest.mark.parametrize("kind", ["verification", "privacy"])
    @pytest.mark.parametrize("level", [AuditLevel.FULL, AuditLevel.DIAGNOSTIC])
    def test_delivery_precedes_purge_and_future_logging_remains_allowed(self, kind, level) -> None:
        entered, release, handled = Event(), Event(), Event()
        barrier = _ObservedBarrier()
        retained, tombstones, order = [], [], []

        def callback(entry):
            assert barrier.owner == get_ident()
            if entry.verification_result == "PURGE_TOMBSTONE":
                tombstones.append(entry)
                order.append("tombstone")
                return
            entered.set()
            assert release.wait(5)
            retained.append(entry)
            order.append("delivery")

        def handler(session_hash, _purge_id):
            assert barrier.owner == get_ident()
            handled.set()
            retained[:] = [entry for entry in retained if entry.session_id_hash != session_hash]
            order.append("handler")
            return {"attempted": True}

        logger = AuditLogger(level, callback, serialize_sinks=True)
        logger._sink_lock = barrier
        logger.register_purge_handler(handler)

        def purge():
            return logger.purge_by_session("user-A")

        with ThreadPoolExecutor(max_workers=3) as pool:
            emission = pool.submit(_emit, logger, kind)
            try:
                assert entered.wait(5)
                deletion = pool.submit(purge)
                assert barrier.waiting.wait(5)
                assert not handled.is_set()
                assert len(pool.submit(logger.get_entries).result(timeout=5)) == 1
            finally:
                release.set()
            emission.result(timeout=5)
            receipt = deletion.result(timeout=5)
        assert retained == []
        assert order == ["delivery", "handler", "tombstone"]
        assert tombstones[0].session_id_hash == "redacted"
        assert receipt["sink_ordering"] == "serialized"
        assert receipt["external_purge_status"] == "unverified"
        _emit(logger, kind, "user-A")
        assert len(retained) == 1

    def test_purge_holds_barrier_through_handler_and_tombstone(self) -> None:
        barrier = _ObservedBarrier()
        handler_entered, handler_release = Event(), Event()
        tombstone_entered, tombstone_release, later_delivered = Event(), Event(), Event()

        def callback(entry):
            assert barrier.owner == get_ident()
            if entry.verification_result == "PURGE_TOMBSTONE":
                tombstone_entered.set()
                assert tombstone_release.wait(5)
            elif entry.session_id_hash == _hash_for_privacy("later"):
                later_delivered.set()

        def handler(_session_hash, _purge_id):
            assert barrier.owner == get_ident()
            handler_entered.set()
            assert handler_release.wait(5)
            return {}

        logger = AuditLogger(AuditLevel.FULL, callback, serialize_sinks=True)
        logger._sink_lock = barrier
        logger.register_purge_handler(handler)
        _emit(logger, "privacy")
        with ThreadPoolExecutor(max_workers=2) as pool:
            deletion = pool.submit(logger.purge_by_session, "user-A")
            try:
                assert handler_entered.wait(5)
                later = pool.submit(_emit, logger, "privacy", "later")
                assert barrier.waiting.wait(5)
                assert not later_delivered.is_set()
                handler_release.set()
                assert tombstone_entered.wait(5)
                assert not later_delivered.is_set()
            finally:
                handler_release.set()
                tombstone_release.set()
            deletion.result(timeout=5)
            later.result(timeout=5)
        assert later_delivered.is_set()

    @pytest.mark.parametrize(
        "operation",
        ["verification", "privacy", "get", "purge", "clear", "export", "track", "register"],
    )
    def test_callback_reentry_fails_before_nested_mutation(self, operation, tmp_path) -> None:
        calls = []

        def callback(_entry):
            operations = {
                "verification": lambda: _emit(logger, "verification"),
                "privacy": lambda: _emit(logger, "privacy"),
                "get": logger.get_entries,
                "purge": lambda: logger.purge_by_session("user-A"),
                "clear": logger.clear,
                "export": lambda: logger.export_json(str(tmp_path / "nested.json")),
                "track": lambda: logger.track_exported_path("nested.json"),
                "register": lambda: logger.register_purge_handler(lambda _h, _p: {}),
            }
            with pytest.raises(RuntimeError, match="forbid reentry"):
                operations[operation]()
            calls.append(True)

        logger = AuditLogger(AuditLevel.FULL, callback, serialize_sinks=True)
        _emit(logger, "privacy")
        assert calls == [True]
        assert len(logger.get_entries()) == 1
        assert not (tmp_path / "nested.json").exists()
        assert logger._exported_paths == []
        assert logger._purge_handlers == []
        logger.clear()
        assert logger.get_entries() == []

    def test_handler_reentry_is_a_reported_failure_and_releases_barrier(self) -> None:
        logger = AuditLogger(serialize_sinks=True)

        def handler(_hash, _purge):
            logger.clear()
            return {}

        logger.register_purge_handler(handler)
        receipt = logger.purge_by_session("user-A")
        assert receipt["external_purge_status"] == "handler_failed"
        assert "error" in receipt["external_sink_results"][0]
        logger.clear()

    @pytest.mark.parametrize("tombstone_failure", [False, True])
    def test_callback_failures_release_barrier_without_rollback(self, tombstone_failure) -> None:
        def callback(entry):
            if (entry.verification_result == "PURGE_TOMBSTONE") == tombstone_failure:
                raise ValueError("sink failed")

        logger = AuditLogger(AuditLevel.FULL, callback, serialize_sinks=True)
        with pytest.raises(ValueError, match="sink failed"):
            if tombstone_failure:
                _emit(logger, "privacy")
                logger.purge_by_session("user-A")
            else:
                _emit(logger, "privacy")
        assert len(logger.get_entries()) == (0 if tombstone_failure else 1)
        logger.clear()

    def test_async_and_malformed_sinks_do_not_report_completion(self) -> None:
        async def async_callback(_entry):
            raise AssertionError("async body must not execute")

        logger = AuditLogger(log_callback=async_callback, serialize_sinks=True)
        with pytest.raises(TypeError, match="synchronous completion"):
            _emit(logger, "privacy")
        logger.clear()

        async def async_handler(_hash, _purge):
            raise AssertionError("async body must not execute")

        for handler in (async_handler, lambda _h, _p: None):
            logger = AuditLogger(serialize_sinks=True)
            logger.register_purge_handler(handler)
            receipt = logger.purge_by_session("user-A")
            assert receipt["external_purge_status"] == "handler_failed"
            logger.clear()

    def test_legacy_callback_reentry_and_tombstone_hash_are_retained(self) -> None:
        captured = []

        def callback(entry):
            logger.get_entries()
            captured.append(entry)

        logger = AuditLogger(AuditLevel.FULL, callback)
        logger.register_purge_handler(lambda _h, _p: {"ok": True})
        _emit(logger, "privacy")
        receipt = logger.purge_by_session("user-A")
        assert captured[-1].session_id_hash == _hash_for_privacy("user-A")
        assert receipt["sink_ordering"] == "legacy_unordered"
        assert receipt["external_purge_status"] == "unverified"

    def test_legacy_handler_registration_keeps_live_iteration(self) -> None:
        logger = AuditLogger()
        called = []

        def later(_hash, _purge):
            called.append("later")
            return {}

        def first(_hash, _purge):
            called.append("first")
            logger.register_purge_handler(later)
            return {}

        logger.register_purge_handler(first)
        receipt = logger.purge_by_session("user-A")
        assert called == ["first", "later"]
        assert len(receipt["external_sink_results"]) == 2
        assert receipt["external_purge_status"] == "unverified"

    def test_unlinkable_entries_and_minimal_exports_keep_their_tier_limits(self, tmp_path) -> None:
        import json

        logger = AuditLogger(AuditLevel.STANDARD, serialize_sinks=True)
        _emit(logger, "privacy")
        receipt = logger.purge_by_session("user-A")
        assert receipt["entries_removed"] == 0
        assert logger.get_entries()[0].session_id_hash == "redacted"
        assert receipt["external_purge_status"] == "not_configured"
        logger = AuditLogger(AuditLevel.MINIMAL, serialize_sinks=True)
        _emit(logger, "verification")
        path = str(tmp_path / "minimal.json")
        logger.export_json(path)
        receipt = logger.purge_by_session("user-A")
        assert receipt["entries_removed"] == 1
        assert receipt["file_entries_removed"] == 0
        exported = json.loads((tmp_path / "minimal.json").read_text())
        assert "session_id_hash" not in exported["entries"][0]


# ---------------------------------------------------------------------------
# Amendment J: Audit tier boundaries
# ---------------------------------------------------------------------------


class TestAuditTierBoundaries:
    """Amendment J: each tier only exposes the fields it should."""

    def test_minimal_excludes_timestamp(self) -> None:
        d = _make_entry(AuditLevel.MINIMAL).to_dict()
        assert "timestamp" not in d

    def test_minimal_excludes_session_id(self) -> None:
        d = _make_entry(AuditLevel.MINIMAL).to_dict()
        assert "session_id_hash" not in d

    def test_minimal_excludes_issuer(self) -> None:
        d = _make_entry(AuditLevel.MINIMAL).to_dict()
        assert "issuer_hash" not in d["bundle_ref"]

    def test_minimal_excludes_version(self) -> None:
        d = _make_entry(AuditLevel.MINIMAL).to_dict()
        assert "version" not in d["bundle_ref"]

    def test_minimal_excludes_signature(self) -> None:
        d = _make_entry(AuditLevel.MINIMAL).to_dict()
        assert "manifest_signature" not in d

    def test_minimal_excludes_checks_passed(self) -> None:
        d = _make_entry(AuditLevel.MINIMAL).to_dict()
        assert "checks_passed" not in d["verification"]

    def test_minimal_includes_bundle_hash(self) -> None:
        d = _make_entry(AuditLevel.MINIMAL).to_dict()
        assert "id_hash" in d["bundle_ref"]
        assert "content_hash" in d["bundle_ref"]

    def test_minimal_includes_verification_result(self) -> None:
        d = _make_entry(AuditLevel.MINIMAL).to_dict()
        assert d["verification"]["result"] == "VALID"

    def test_minimal_excludes_duration(self) -> None:
        d = _make_entry(AuditLevel.MINIMAL).to_dict()
        assert "duration_ms" not in d["verification"]

    def test_minimal_excludes_content_preview(self) -> None:
        d = _make_entry(AuditLevel.MINIMAL).to_dict()
        assert "content_preview" not in d["bundle_ref"]

    def test_standard_includes_timestamp(self) -> None:
        d = _make_entry(AuditLevel.STANDARD).to_dict()
        assert "timestamp" in d
        # RFC 3339 UTC with a single trailing Z that round-trips
        assert d["timestamp"].endswith("Z") and "+00:00" not in d["timestamp"]
        parsed = datetime.fromisoformat(d["timestamp"].replace("Z", "+00:00"))
        assert parsed == datetime(2026, 1, 10, 12, 0, 0, tzinfo=timezone.utc)

    def test_standard_includes_session_and_issuer(self) -> None:
        d = _make_entry(AuditLevel.STANDARD).to_dict()
        assert "session_id_hash" in d
        assert "issuer_hash" in d["bundle_ref"]
        assert "version" in d["bundle_ref"]

    def test_standard_includes_checks_passed(self) -> None:
        d = _make_entry(AuditLevel.STANDARD).to_dict()
        assert "checks_passed" in d["verification"]

    def test_standard_excludes_duration(self) -> None:
        d = _make_entry(AuditLevel.STANDARD).to_dict()
        assert "duration_ms" not in d["verification"]

    def test_standard_excludes_content_preview(self) -> None:
        d = _make_entry(AuditLevel.STANDARD).to_dict()
        assert "content_preview" not in d["bundle_ref"]

    def test_full_includes_duration(self) -> None:
        d = _make_entry(AuditLevel.FULL).to_dict()
        assert d["verification"]["duration_ms"] == 42

    def test_full_includes_token_count(self) -> None:
        d = _make_entry(AuditLevel.FULL).to_dict()
        assert d["bundle_ref"]["token_count"] == 500

    def test_full_excludes_content_preview(self) -> None:
        d = _make_entry(AuditLevel.FULL).to_dict()
        assert "content_preview" not in d["bundle_ref"]

    def test_diagnostic_includes_content_preview(self) -> None:
        d = _make_entry(AuditLevel.DIAGNOSTIC).to_dict()
        assert "content_preview" in d["bundle_ref"]

    def test_diagnostic_includes_everything(self) -> None:
        d = _make_entry(AuditLevel.DIAGNOSTIC).to_dict()
        assert "timestamp" in d
        assert "session_id_hash" in d
        assert d["verification"]["duration_ms"] == 42
        assert d["bundle_ref"]["token_count"] == 500
        assert "content_preview" in d["bundle_ref"]

    def test_audit_version_is_1_1(self) -> None:
        d = _make_entry(AuditLevel.MINIMAL).to_dict()
        assert d["vcp_audit_version"] == "1.1"

    def test_to_json_roundtrip(self) -> None:
        import json

        entry = _make_entry(AuditLevel.STANDARD)
        parsed = json.loads(entry.to_json())
        assert parsed["verification"]["result"] == "VALID"


# ---------------------------------------------------------------------------
# GDPR log purge
# ---------------------------------------------------------------------------


class TestGDPRPurge:
    def test_purge_removes_matching_entries(self) -> None:
        logger = AuditLogger(level=AuditLevel.STANDARD)
        logger._entries.append(_make_entry(session_id_hash=_hash_for_privacy("user-A")))
        logger._entries.append(_make_entry(session_id_hash=_hash_for_privacy("user-B")))
        logger._entries.append(_make_entry(session_id_hash=_hash_for_privacy("user-A")))

        tombstone = logger.purge_by_session("user-A")
        assert tombstone["entries_removed"] == 2
        assert "purge_id" in tombstone
        assert "timestamp" in tombstone
        assert tombstone["scope"] == "in-memory audit entries + tracked exported JSON files"
        assert tombstone["external_sink_results"] == []
        # Tombstone must NOT contain session_id_hash (GDPR: the hash itself is PII)
        assert "session_id_hash" not in tombstone
        assert len(logger._entries) == 1
        assert logger._entries[0].session_id_hash == _hash_for_privacy("user-B")

    def test_purge_returns_zero_if_no_match(self) -> None:
        logger = AuditLogger(level=AuditLevel.STANDARD)
        logger._entries.append(_make_entry(session_id_hash=_hash_for_privacy("user-B")))

        tombstone = logger.purge_by_session("user-Z")
        assert tombstone["entries_removed"] == 0
        assert len(logger._entries) == 1

    def test_purge_on_empty_log(self) -> None:
        logger = AuditLogger(level=AuditLevel.STANDARD)
        tombstone = logger.purge_by_session("any")
        assert tombstone["entries_removed"] == 0

    @pytest.mark.parametrize("serialize_sinks", [False, True])
    def test_purge_scrubs_exported_json_file(self, tmp_path, serialize_sinks) -> None:
        logger = AuditLogger(level=AuditLevel.STANDARD, serialize_sinks=serialize_sinks)
        hash_a = _hash_for_privacy("user-A")
        hash_b = _hash_for_privacy("user-B")
        logger._entries.append(_make_entry(session_id_hash=hash_a))
        logger._entries.append(_make_entry(session_id_hash=hash_b))
        logger._entries.append(_make_entry(session_id_hash=hash_a))

        export_path = str(tmp_path / "audit_export.json")
        logger.export_json(export_path)

        # Clear in-memory so we test file-only purge
        logger._entries.clear()
        tombstone = logger.purge_by_session("user-A")

        assert tombstone["entries_removed"] == 0  # already cleared
        assert tombstone["file_entries_removed"] == 2
        assert export_path in tombstone["files_purged"]

        import json

        with open(export_path) as f:
            data = json.load(f)
        remaining = data["entries"]
        assert len(remaining) == 1
        # Remaining entry should be user-B (at STANDARD+, session_id_hash is present)
        assert remaining[0].get("session_id_hash") == hash_b

    def test_purge_replacement_is_private_and_never_unlinks_after_success(
        self, tmp_path, monkeypatch
    ) -> None:
        import json
        import os
        import stat

        logger = AuditLogger(level=AuditLevel.STANDARD)
        logger._entries.append(_make_entry(session_id_hash=_hash_for_privacy("user-A")))
        logger._entries.append(_make_entry(session_id_hash=_hash_for_privacy("user-B")))
        path = tmp_path / "export.json"
        logger.export_json(str(path))
        sentinel = tmp_path / "export.json.purge.tmp"
        sentinel.write_text("untouched")
        if os.name == "posix":
            path.chmod(0o644)
        replace = os.replace
        replacements = []

        def replace_and_reuse(source, destination):
            assert os.path.dirname(source) == str(tmp_path)
            if os.name == "posix":
                assert stat.S_IMODE(os.stat(source).st_mode) == 0o600
            replace(source, destination)
            # Simulate immediate reuse of the vacated temporary-file name.
            with open(source, "w", encoding="utf-8") as f:
                f.write("reused")
            replacements.append(source)

        def unexpected_unlink(_path):
            raise AssertionError("successful replacement must not unlink its vacated name")

        monkeypatch.setattr("vcp.audit.os.replace", replace_and_reuse)
        monkeypatch.setattr("vcp.audit.os.unlink", unexpected_unlink)
        receipt = logger.purge_by_session("user-A")
        assert receipt["file_entries_removed"] == 1
        assert sentinel.read_text() == "untouched"
        assert len(replacements) == 1
        with open(replacements[0], encoding="utf-8") as f:
            assert f.read() == "reused"
        assert json.loads(path.read_text())["entries"][0]["session_id_hash"] == _hash_for_privacy(
            "user-B"
        )
        if os.name == "posix":
            assert stat.S_IMODE(path.stat().st_mode) == 0o600

    @pytest.mark.parametrize("failure_stage", ["dump", "replace"])
    @pytest.mark.parametrize("cleanup_failure", [None, FileNotFoundError, PermissionError])
    def test_purge_rewrite_failure_preserves_primary_error(
        self, tmp_path, monkeypatch, caplog, failure_stage, cleanup_failure
    ) -> None:
        import os

        logger = AuditLogger(level=AuditLevel.STANDARD)
        logger._entries.append(_make_entry(session_id_hash=_hash_for_privacy("user-A")))
        path = tmp_path / "export.json"
        logger.export_json(str(path))
        before = path.read_bytes()
        primary = RuntimeError("primary rewrite failure")
        unlink = os.unlink
        cleanup_paths = []

        def fail_rewrite(*_args, **_kwargs):
            raise primary

        def cleanup(temporary_path):
            cleanup_paths.append(temporary_path)
            if cleanup_failure is FileNotFoundError:
                unlink(temporary_path)
                raise FileNotFoundError("already gone")
            if cleanup_failure is not None:
                raise cleanup_failure("private cleanup detail")
            unlink(temporary_path)

        target = "vcp.audit.json.dump" if failure_stage == "dump" else "vcp.audit.os.replace"
        monkeypatch.setattr(target, fail_rewrite)
        monkeypatch.setattr("vcp.audit.os.unlink", cleanup)
        with pytest.raises(RuntimeError) as caught:
            logger.purge_by_session("user-A")
        assert caught.value is primary
        assert path.read_bytes() == before
        assert len(cleanup_paths) == 1
        assert os.path.dirname(cleanup_paths[0]) == str(tmp_path)
        if cleanup_failure is not PermissionError:
            assert not os.path.exists(cleanup_paths[0])
        records = [r for r in caplog.records if r.name == "vcp.audit"]
        if cleanup_failure is PermissionError:
            assert len(records) == 1
            assert records[0].getMessage() == "Audit purge temporary-file cleanup failed"
            assert not records[0].args
            assert records[0].exc_info is None
        else:
            assert not records

    def test_purge_cleanup_logging_failure_preserves_primary_error(
        self, tmp_path, monkeypatch, caplog
    ) -> None:
        import logging

        logger = AuditLogger(level=AuditLevel.STANDARD)
        logger._entries.append(_make_entry(session_id_hash=_hash_for_privacy("user-A")))
        path = tmp_path / "export.json"
        logger.export_json(str(path))
        primary = RuntimeError("primary rewrite failure")

        def fail_rewrite(*_args, **_kwargs):
            raise primary

        def fail_cleanup(_path):
            raise PermissionError("private cleanup detail")

        logging_attempts = []

        class RaisingHandler(logging.Handler):
            def emit(self, record):
                logging_attempts.append(record)
                raise RuntimeError("logging handler failed")

        diagnostic = logging.getLogger("vcp.audit")
        monkeypatch.setattr(diagnostic, "handlers", [RaisingHandler()])
        monkeypatch.setattr("vcp.audit.json.dump", fail_rewrite)
        monkeypatch.setattr("vcp.audit.os.unlink", fail_cleanup)
        with caplog.at_level(logging.WARNING, logger="vcp.audit"), pytest.raises(RuntimeError) as caught:
            logger.purge_by_session("user-A")
        assert caught.value is primary
        assert len(logging_attempts) == 1

    def test_export_json_tracks_path(self, tmp_path) -> None:
        logger = AuditLogger(level=AuditLevel.STANDARD)
        p = str(tmp_path / "out.json")
        logger.export_json(p)
        assert p in logger._exported_paths

    def test_purge_handles_missing_export_file(self, tmp_path) -> None:
        logger = AuditLogger(level=AuditLevel.STANDARD)
        logger._exported_paths.append(str(tmp_path / "gone.json"))
        tombstone = logger.purge_by_session("user-X")
        assert tombstone["file_entries_removed"] == 0

    def test_purge_handler_called_with_hash_and_id(self) -> None:
        calls = []

        def handler(session_hash: str, purge_id: str) -> dict:
            calls.append((session_hash, purge_id))
            return {"redis_keys_deleted": 3}

        logger = AuditLogger(level=AuditLevel.STANDARD)
        logger.register_purge_handler(handler)
        logger._entries.append(_make_entry(session_id_hash=_hash_for_privacy("user-A")))

        tombstone = logger.purge_by_session("user-A")

        assert len(calls) == 1
        assert calls[0][0] == _hash_for_privacy("user-A")
        assert calls[0][1] == tombstone["purge_id"]
        assert tombstone["external_sink_results"] == [{"redis_keys_deleted": 3}]
        assert "1 external sink(s)" in tombstone["scope"]
        assert tombstone["external_purge_status"] == "unverified"

    def test_purge_handler_exception_does_not_crash(self) -> None:
        def bad_handler(session_hash: str, purge_id: str) -> dict:
            raise RuntimeError("redis down")

        logger = AuditLogger(level=AuditLevel.STANDARD)
        logger.register_purge_handler(bad_handler)

        tombstone = logger.purge_by_session("user-A")
        assert len(tombstone["external_sink_results"]) == 1
        assert "error" in tombstone["external_sink_results"][0]
        assert tombstone["external_purge_status"] == "handler_failed"

    def test_warns_when_callback_set_without_purge_handler(self, caplog) -> None:
        import logging as _logging

        captured = []
        logger = AuditLogger(
            level=AuditLevel.STANDARD,
            log_callback=captured.append,
        )
        logger._entries.append(_make_entry(session_id_hash=_hash_for_privacy("user-A")))

        with caplog.at_level(_logging.WARNING, logger="vcp.audit"):
            logger.purge_by_session("user-A")

        assert any("no purge handlers are registered" in r.message for r in caplog.records)

    def test_no_warning_when_purge_handler_registered(self, caplog) -> None:
        import logging as _logging

        logger = AuditLogger(
            level=AuditLevel.STANDARD,
            log_callback=lambda _: None,
        )
        logger.register_purge_handler(lambda h, p: {"ok": True})

        with caplog.at_level(_logging.WARNING, logger="vcp.audit"):
            logger.purge_by_session("user-A")

        assert not any("no purge handlers" in r.message for r in caplog.records)


# ---------------------------------------------------------------------------
# Privacy filter audit event
# ---------------------------------------------------------------------------


class TestPrivacyFilterAudit:
    def test_log_privacy_filter_creates_entry(self) -> None:
        logger = AuditLogger(level=AuditLevel.STANDARD)
        entry = logger.log_privacy_filter(
            platform_id="guitar-app",
            session_id="sess-1",
            fields_shared=5,
            fields_withheld=3,
            constraint_flags_active=2,
        )
        assert entry.verification_result == "PRIVACY_FILTER"
        assert len(logger._entries) == 1

    def test_log_privacy_filter_records_counts_in_checks(self) -> None:
        logger = AuditLogger(level=AuditLevel.STANDARD)
        entry = logger.log_privacy_filter(
            platform_id="guitar-app",
            session_id="sess-1",
            fields_shared=5,
            fields_withheld=3,
            constraint_flags_active=2,
        )
        assert "shared:5" in entry.checks_passed
        assert "withheld:3" in entry.checks_passed
        assert "constraints:2" in entry.checks_passed
        assert "private_fields_exposed:0" in entry.checks_passed

    def test_log_privacy_filter_hashes_platform_id(self) -> None:
        logger = AuditLogger(level=AuditLevel.STANDARD)
        entry = logger.log_privacy_filter(
            platform_id="guitar-app",
            session_id="sess-1",
            fields_shared=5,
            fields_withheld=3,
            constraint_flags_active=2,
        )
        assert entry.bundle_id_hash == _hash_for_privacy("guitar-app")

    def test_log_privacy_filter_fires_callback(self) -> None:
        captured = []
        logger = AuditLogger(
            level=AuditLevel.STANDARD,
            log_callback=captured.append,
        )
        logger.log_privacy_filter(
            platform_id="p",
            session_id="s",
            fields_shared=1,
            fields_withheld=0,
            constraint_flags_active=0,
        )
        assert len(captured) == 1
        assert captured[0].verification_result == "PRIVACY_FILTER"


# ---------------------------------------------------------------------------
# Hash privacy helper
# ---------------------------------------------------------------------------


class TestHashForPrivacy:
    def test_deterministic(self) -> None:
        assert _hash_for_privacy("test") == _hash_for_privacy("test")

    def test_different_inputs_different_hashes(self) -> None:
        assert _hash_for_privacy("a") != _hash_for_privacy("b")

    def test_prefix_format(self) -> None:
        assert _hash_for_privacy("x").startswith("sha256:")

    def test_truncated_to_32_hex(self) -> None:
        h = _hash_for_privacy("x")
        hex_part = h.split(":")[1]
        assert len(hex_part) == 32
