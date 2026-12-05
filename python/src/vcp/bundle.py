"""
VCP Bundle Module

Represents a signed constitutional bundle.
"""

import json
import math
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

import rfc8785

from .canonicalize import (
    canonicalize_manifest,
    compute_content_hash,
    parse_json_strict,
    parse_rfc3339_utc,
)
from .pq import HYBRID_ALGORITHM, HYBRID_PREFIX
from .types import (
    AttestationType,
    Budget,
    BundleInfo,
    Composition,
    CompositionMode,
    Issuer,
    SafetyAttestation,
    Scope,
    Signature,
    Timestamps,
)

_ATTESTATION_SIGNED_FIELDS = (
    "auditor",
    "auditor_key_id",
    "reviewed_at",
    "attestation_type",
)


def canonicalize_safety_attestation(
    attestation: dict[str, Any],
    content_hash: str,
) -> bytes:
    """Return the canonical payload covered by an auditor signature."""
    payload = {field: attestation[field] for field in _ATTESTATION_SIGNED_FIELDS}
    payload["content_hash"] = content_hash
    return rfc8785.dumps(payload)


def _format_utc_datetime(value: datetime, field_name: str) -> str:
    """Serialize an aware datetime as RFC 3339 UTC with one ``Z`` suffix."""
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{field_name} must be timezone-aware")
    return value.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def _parse_utc_datetime(value: Any, field_name: str) -> datetime:
    """Parse an RFC 3339 datetime and normalize it to aware UTC."""
    return parse_rfc3339_utc(value, field_name)


_MANIFEST_TOKENIZERS = frozenset({"cl100k_base", "p50k_base", "r50k_base", "gpt2"})


def _validate_manifest_shape(data: dict[str, Any]) -> None:
    """Check selected schema constraints before dictionary construction.

    These checks cover part of ``schemas/vcp-manifest-v2.schema.json``;
    they do not establish full schema conformance or validate direct Manifest
    construction. Malformed values covered here raise a schema ValueError.
    """
    if not isinstance(data, dict):
        raise ValueError("manifest must be an object")
    if data.get("vcp_version") != "2.0":
        raise ValueError("manifest.vcp_version must be '2.0'")
    sections = {
        "bundle": ("id", "version", "content_hash"),
        "issuer": ("id", "public_key", "key_id"),
        "timestamps": ("iat", "nbf", "exp", "jti"),
        "safety_attestation": ("auditor", "auditor_key_id", "reviewed_at", "signature"),
        "signature": ("algorithm", "value"),
    }
    for section, fields in sections.items():
        block = data.get(section)
        if not isinstance(block, dict):
            raise ValueError(f"manifest.{section} must be an object")
        for name in fields:
            if not isinstance(block.get(name), str) or not block[name]:
                raise ValueError(f"manifest.{section}.{name} must be a non-empty string")
    try:
        uuid.UUID(data["timestamps"]["jti"])
    except ValueError as exc:
        raise ValueError("manifest.timestamps.jti must be a UUID") from exc
    budget = data.get("budget")
    if not isinstance(budget, dict):
        raise ValueError("manifest.budget must be an object")
    token_count = budget.get("token_count")
    if not isinstance(token_count, int) or isinstance(token_count, bool) or token_count < 1:
        raise ValueError("manifest.budget.token_count must be a positive integer")
    tokenizer = budget.get("tokenizer")
    if not isinstance(tokenizer, str) or tokenizer not in _MANIFEST_TOKENIZERS:
        raise ValueError("manifest.budget.tokenizer must be a supported tokenizer")
    if not isinstance(data["signature"].get("signed_fields"), list):
        raise ValueError("manifest.signature.signed_fields must be an array")


@dataclass
class Manifest:
    """VCP Bundle Manifest."""

    vcp_version: str
    bundle: BundleInfo
    issuer: Issuer
    timestamps: Timestamps
    budget: Budget
    safety_attestation: SafetyAttestation
    signature: Signature
    scope: Scope | None = None
    composition: Composition | None = None
    revocation: dict[str, Any] | None = None
    metadata: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        """Convert manifest to dictionary."""
        result = {
            "vcp_version": self.vcp_version,
            "bundle": {
                "id": self.bundle.id,
                "version": self.bundle.version,
                "content_hash": self.bundle.content_hash,
                "content_encoding": self.bundle.content_encoding,
                "content_format": self.bundle.content_format,
            },
            "issuer": {
                "id": self.issuer.id,
                "public_key": self.issuer.public_key,
                "key_id": self.issuer.key_id,
            },
            "timestamps": {
                "iat": _format_utc_datetime(self.timestamps.iat, "timestamps.iat"),
                "nbf": _format_utc_datetime(self.timestamps.nbf, "timestamps.nbf"),
                "exp": _format_utc_datetime(self.timestamps.exp, "timestamps.exp"),
                "jti": self.timestamps.jti,
            },
            "budget": {
                "token_count": self.budget.token_count,
                "tokenizer": self.budget.tokenizer,
                "max_context_share": self.budget.max_context_share,
            },
            "safety_attestation": {
                "auditor": self.safety_attestation.auditor,
                "auditor_key_id": self.safety_attestation.auditor_key_id,
                "reviewed_at": _format_utc_datetime(
                    self.safety_attestation.reviewed_at,
                    "safety_attestation.reviewed_at",
                ),
                "attestation_type": self.safety_attestation.attestation_type.value,
                "signature": self.safety_attestation.signature,
            },
        }

        sig_dict: dict[str, Any] = {
            "algorithm": self.signature.algorithm,
            "value": self.signature.value,
            "signed_fields": self.signature.signed_fields,
        }
        if self.signature.threshold:
            sig_dict["threshold"] = self.signature.threshold
        if self.signature.signers:
            sig_dict["signers"] = self.signature.signers
        result["signature"] = sig_dict

        if self.scope:
            result["scope"] = {
                k: v
                for k, v in {
                    "model_families": self.scope.model_families or None,
                    "purposes": self.scope.purposes or None,
                    "environments": self.scope.environments or None,
                    "audiences": self.scope.audiences or None,
                    "regions": self.scope.regions or None,
                    "competence_requirements": self.scope.competence_requirements or None,
                }.items()
                if v
            }

        if self.composition:
            result["composition"] = {
                "layer": self.composition.layer,
                "mode": self.composition.mode.value,
                "conflicts_with": self.composition.conflicts_with,
                "requires": self.composition.requires,
            }

        if self.revocation:
            result["revocation"] = self.revocation

        if self.metadata:
            result["metadata"] = self.metadata

        return result

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "Manifest":
        """Parse manifest from dictionary."""
        _validate_manifest_shape(data)
        bundle = BundleInfo(
            id=data["bundle"]["id"],
            version=data["bundle"]["version"],
            content_hash=data["bundle"]["content_hash"],
            content_encoding=data["bundle"].get("content_encoding", "utf-8"),
            content_format=data["bundle"].get("content_format", "text/markdown"),
        )

        issuer = Issuer(
            id=data["issuer"]["id"],
            public_key=data["issuer"]["public_key"],
            key_id=data["issuer"]["key_id"],
        )

        timestamps = Timestamps(
            iat=_parse_utc_datetime(data["timestamps"]["iat"], "timestamps.iat"),
            nbf=_parse_utc_datetime(data["timestamps"]["nbf"], "timestamps.nbf"),
            exp=_parse_utc_datetime(data["timestamps"]["exp"], "timestamps.exp"),
            jti=data["timestamps"]["jti"],
        )

        budget = Budget(
            token_count=data["budget"]["token_count"],
            tokenizer=data["budget"]["tokenizer"],
            max_context_share=data["budget"].get("max_context_share", 0.25),
        )

        safety_attestation = SafetyAttestation(
            auditor=data["safety_attestation"]["auditor"],
            auditor_key_id=data["safety_attestation"]["auditor_key_id"],
            reviewed_at=_parse_utc_datetime(
                data["safety_attestation"]["reviewed_at"],
                "safety_attestation.reviewed_at",
            ),
            attestation_type=AttestationType(data["safety_attestation"]["attestation_type"]),
            signature=data["safety_attestation"]["signature"],
        )

        signature = Signature(
            algorithm=data["signature"]["algorithm"],
            value=data["signature"]["value"],
            signed_fields=data["signature"]["signed_fields"],
            threshold=data["signature"].get("threshold"),
            signers=data["signature"].get("signers"),
        )

        scope = None
        if "scope" in data:
            scope = Scope(
                model_families=data["scope"].get("model_families", []),
                purposes=data["scope"].get("purposes", []),
                environments=data["scope"].get("environments", []),
                audiences=data["scope"].get("audiences", []),
                regions=data["scope"].get("regions", []),
                competence_requirements=data["scope"].get("competence_requirements", {}),
            )

        composition = None
        if "composition" in data:
            composition = Composition(
                layer=data["composition"].get("layer", 2),
                mode=CompositionMode(data["composition"].get("mode", "extend")),
                conflicts_with=data["composition"].get("conflicts_with", []),
                requires=data["composition"].get("requires", []),
            )

        return cls(
            vcp_version=data["vcp_version"],
            bundle=bundle,
            issuer=issuer,
            timestamps=timestamps,
            budget=budget,
            safety_attestation=safety_attestation,
            signature=signature,
            scope=scope,
            composition=composition,
            revocation=data.get("revocation"),
            metadata=data.get("metadata", {}),
        )


@dataclass
class Bundle:
    """VCP Bundle - manifest and content together."""

    manifest: Manifest
    content: str

    def to_dict(self) -> dict[str, Any]:
        """Convert bundle to dictionary."""
        return {
            "manifest": self.manifest.to_dict(),
            "content": self.content,
        }

    def to_json(self, indent: int | None = 2) -> str:
        """Serialize bundle to JSON."""
        return json.dumps(self.to_dict(), indent=indent)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "Bundle":
        """Parse bundle from dictionary."""
        return cls(
            manifest=Manifest.from_dict(data["manifest"]),
            content=data["content"],
        )

    @classmethod
    def from_json(cls, json_str: str) -> "Bundle":
        """Parse bundle from JSON string."""
        data = parse_json_strict(json_str)
        if not isinstance(data, dict):
            raise ValueError("Bundle JSON must contain an object")
        return cls.from_dict(data)


class BundleBuilder:
    """Builder for creating VCP bundles."""

    def __init__(self, bundle_id: str, version: str):
        self.bundle_id = bundle_id
        self.version = version
        self.content: str | None = None
        self.issuer_id: str | None = None
        self.issuer_public_key: str | None = None
        self.issuer_key_id: str | None = None
        self.auditor: str | None = None
        self.auditor_key_id: str | None = None
        self.attestation_type = AttestationType.INJECTION_SAFE
        self.tokenizer = "cl100k_base"
        self.max_context_share = 0.25
        self.scope: Scope | None = None
        self.composition: Composition | None = None
        self.revocation: dict[str, Any] | None = None
        self.metadata: dict[str, Any] = {}
        self.expires_days = 7

    def with_content(self, content: str) -> "BundleBuilder":
        """Set constitution content."""
        self.content = content
        return self

    def with_issuer(self, issuer_id: str, public_key: str, key_id: str) -> "BundleBuilder":
        """Set issuer information."""
        self.issuer_id = issuer_id
        self.issuer_public_key = public_key
        self.issuer_key_id = key_id
        return self

    def with_auditor(
        self,
        auditor: str,
        key_id: str,
        attestation_type: AttestationType = AttestationType.INJECTION_SAFE,
    ) -> "BundleBuilder":
        """Set safety auditor information."""
        self.auditor = auditor
        self.auditor_key_id = key_id
        self.attestation_type = attestation_type
        return self

    def with_budget(
        self,
        tokenizer: str = "cl100k_base",
        max_context_share: float = 0.25,
    ) -> "BundleBuilder":
        """Set token budget parameters."""
        self.tokenizer = tokenizer
        self.max_context_share = max_context_share
        return self

    def with_scope(self, scope: Scope) -> "BundleBuilder":
        """Set scope binding."""
        self.scope = scope
        return self

    def with_composition(self, composition: Composition) -> "BundleBuilder":
        """Set composition settings."""
        self.composition = composition
        return self

    def with_revocation(self, check_uri: str, crl_uri: str | None = None) -> "BundleBuilder":
        """Set revocation URIs."""
        self.revocation = {"check_uri": check_uri}
        if crl_uri:
            self.revocation["crl_uri"] = crl_uri
        return self

    def with_metadata(self, metadata: dict[str, Any]) -> "BundleBuilder":
        """Set custom metadata."""
        self.metadata = metadata
        return self

    def with_expires_days(self, days: int) -> "BundleBuilder":
        """Set expiration in days from now (1 to 90; the verifier rejects longer)."""
        if not isinstance(days, int) or isinstance(days, bool) or not 1 <= days <= 90:
            raise ValueError("expires_days must be an integer between 1 and 90")
        self.expires_days = days
        return self

    def build(
        self,
        sign_manifest: Callable[..., str],  # (manifest_bytes) -> str
        sign_attestation: Callable[..., str],  # (attestation_bytes) -> str
        count_tokens: Callable[..., int] | None = None,  # (content, tokenizer) -> int
    ) -> Bundle:
        """
        Build the bundle with signatures.

        Args:
            sign_manifest: Function to sign manifest bytes, returns base64 signature
            sign_attestation: Function to sign attestation bytes, returns base64 signature
            count_tokens: Optional function to count tokens

        Returns:
            Complete signed Bundle
        """
        if not self.content:
            raise ValueError("Content is required")
        if not self.issuer_id or not self.issuer_public_key or not self.issuer_key_id:
            raise ValueError("Issuer information is required")
        if not self.auditor or not self.auditor_key_id:
            raise ValueError("Auditor information is required")

        now = datetime.now(timezone.utc)
        from datetime import timedelta

        # Compute content hash
        content_hash = compute_content_hash(self.content)

        # Count tokens
        if count_tokens:
            token_count = count_tokens(self.content, self.tokenizer)
        else:
            # Rough estimate: ~4 chars per token
            token_count = max(1, math.ceil(len(self.content.encode("utf-8")) / 4))
        if not isinstance(token_count, int) or isinstance(token_count, bool) or token_count < 1:
            raise ValueError("count_tokens must return a positive integer")

        # Build attestation and sign it
        attestation_data = {
            "auditor": self.auditor,
            "auditor_key_id": self.auditor_key_id,
            "reviewed_at": _format_utc_datetime(now, "safety_attestation.reviewed_at"),
            "attestation_type": self.attestation_type.value,
            "content_hash": content_hash,
        }
        attestation_bytes = canonicalize_safety_attestation(
            attestation_data,
            content_hash,
        )
        attestation_sig = sign_attestation(attestation_bytes)

        # Build manifest without signature
        manifest_dict: dict[str, Any] = {
            "vcp_version": "2.0",
            "bundle": {
                "id": self.bundle_id,
                "version": self.version,
                "content_hash": content_hash,
                "content_encoding": "utf-8",
                "content_format": "text/markdown",
            },
            "issuer": {
                "id": self.issuer_id,
                "public_key": self.issuer_public_key,
                "key_id": self.issuer_key_id,
            },
            "timestamps": {
                "iat": _format_utc_datetime(now, "timestamps.iat"),
                "nbf": _format_utc_datetime(now, "timestamps.nbf"),
                "exp": _format_utc_datetime(
                    now + timedelta(days=self.expires_days), "timestamps.exp"
                ),
                "jti": str(uuid.uuid4()),
            },
            "budget": {
                "token_count": token_count,
                "tokenizer": self.tokenizer,
                "max_context_share": self.max_context_share,
            },
            "safety_attestation": {
                "auditor": self.auditor,
                "auditor_key_id": self.auditor_key_id,
                "reviewed_at": _format_utc_datetime(now, "safety_attestation.reviewed_at"),
                "attestation_type": self.attestation_type.value,
                "signature": f"base64:{attestation_sig}",
            },
        }

        if self.scope:
            manifest_dict["scope"] = {
                k: v
                for k, v in {
                    "model_families": self.scope.model_families or None,
                    "purposes": self.scope.purposes or None,
                    "environments": self.scope.environments or None,
                    "audiences": self.scope.audiences or None,
                    "regions": self.scope.regions or None,
                    "competence_requirements": self.scope.competence_requirements or None,
                }.items()
                if v
            }

        if self.composition:
            manifest_dict["composition"] = {
                "layer": self.composition.layer,
                "mode": self.composition.mode.value,
                "conflicts_with": self.composition.conflicts_with,
                "requires": self.composition.requires,
            }

        if self.revocation:
            manifest_dict["revocation"] = self.revocation

        if self.metadata:
            manifest_dict["metadata"] = self.metadata

        # Determine signed fields
        signed_fields = [
            "vcp_version",
            "bundle",
            "issuer",
            "timestamps",
            "budget",
            "safety_attestation",
        ]
        if self.scope:
            signed_fields.append("scope")
        if self.composition:
            signed_fields.append("composition")
        if self.revocation:
            signed_fields.append("revocation")
        if self.metadata:
            signed_fields.append("metadata")

        # Add signature placeholder for canonicalization
        # The issuer key's tag selects the suite. An ``ed25519+mldsa65:`` key
        # declares the Ed25519+ML-DSA-65 hybrid suite, and ``sign_manifest`` must
        # then return a hybrid signature; every other key keeps ``ed25519``.
        manifest_dict["signature"] = {
            "algorithm": (
                HYBRID_ALGORITHM
                if self.issuer_public_key.lower().startswith(f"{HYBRID_PREFIX}:")
                else "ed25519"
            ),
            "value": "",
            "signed_fields": signed_fields,
        }

        # Canonicalize and sign
        canonical = canonicalize_manifest(manifest_dict)
        sig = sign_manifest(canonical)
        manifest_dict["signature"]["value"] = f"base64:{sig}"

        # Build final manifest
        manifest = Manifest.from_dict(manifest_dict)

        return Bundle(manifest=manifest, content=self.content)
