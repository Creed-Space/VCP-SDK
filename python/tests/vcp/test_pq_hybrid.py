"""Ed25519+ML-DSA-65 hybrid signatures: shared vectors and every SDK surface."""

from __future__ import annotations

import base64
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from vcp import pq
from vcp.bundle import Bundle, BundleBuilder
from vcp.messaging import create_message, sign_message, validate_message, verify_message
from vcp.orchestrator import Orchestrator
from vcp.skill_security import sign_skill, verify_skill
from vcp.trust import TrustAnchor, TrustConfig
from vcp.types import VerificationResult

pytestmark = pytest.mark.skipif(
    not pq.mldsa_supported(), reason="cryptography backend has no ML-DSA-65"
)

FIXTURE = (
    Path(__file__).resolve().parents[3] / "conformance" / "transport" / "hybrid_signature.json"
)


def _fixture() -> dict:
    return json.loads(FIXTURE.read_text(encoding="utf-8"))


def test_fixture_constants_match_module() -> None:
    data = _fixture()
    assert data["alg_id"] == pq.HYBRID_ALGORITHM
    assert data["prefix_id"] == pq.HYBRID_PREFIX
    assert data["pk_len"] == pq.HYBRID_PUBLIC_KEY_LEN
    assert data["sig_len"] == pq.HYBRID_SIGNATURE_LEN
    assert data["mldsa_context"] == ""


@pytest.mark.parametrize("vector", _fixture()["vectors"], ids=lambda v: v["id"])
def test_shared_vectors(vector: dict) -> None:
    public_key = bytes.fromhex(vector["public_key_hex"])
    message = bytes.fromhex(vector["message_hex"])
    signature = bytes.fromhex(vector["signature_hex"])
    assert pq.verify_hybrid(public_key, message, signature) is vector["expected"]["valid"]
    if vector["procedure"] == "derive_and_verify":
        derived = pq.hybrid_public_key(
            bytes.fromhex(vector["ed25519_seed_hex"]),
            bytes.fromhex(vector["mldsa65_seed_hex"]),
        )
        assert derived == public_key


def test_sign_roundtrip_and_halves_never_suffice() -> None:
    ed = Ed25519PrivateKey.generate()
    seed = bytes(range(32))
    public_key = pq.hybrid_public_key(ed, seed)
    signature = pq.sign_hybrid(ed, seed, b"message")
    assert len(signature) == pq.HYBRID_SIGNATURE_LEN
    assert pq.verify_hybrid(public_key, b"message", signature)
    assert not pq.verify_hybrid(public_key, b"message", signature[:64])
    assert not pq.verify_hybrid(public_key[:32], b"message", signature[:64])
    assert not pq.verify_hybrid(public_key, b"other", signature)
    encoded = pq.encode_hybrid_public_key(public_key)
    assert encoded.startswith("ed25519+mldsa65:")
    assert pq.decode_hybrid_public_key(encoded) == public_key
    with pytest.raises(ValueError):
        pq.decode_hybrid_public_key(encoded.replace("ed25519+mldsa65:", "ed25519:"))
    with pytest.raises(ValueError):
        pq.sign_hybrid(ed, b"short", b"message")


# -- Orchestrator -----------------------------------------------------------


def _ed_key(private: Ed25519PrivateKey) -> str:
    raw = private.public_key().public_bytes(
        encoding=serialization.Encoding.Raw, format=serialization.PublicFormat.Raw
    )
    return f"ed25519:{base64.b64encode(raw).decode()}"


def _anchor(entity: str, key_id: str, algorithm: str, public_key: str, kind: str) -> TrustAnchor:
    now = datetime.now(timezone.utc)
    return TrustAnchor(
        id=entity,
        key_id=key_id,
        algorithm=algorithm,
        public_key=public_key,
        anchor_type=kind,
        valid_from=now - timedelta(days=1),
        valid_until=now + timedelta(days=1),
    )


def _bundle(
    hybrid_issuer: bool, hybrid_auditor: bool, bundle_id: str = "test.pq.bundle"
) -> tuple[Bundle, TrustConfig]:
    issuer, auditor = Ed25519PrivateKey.generate(), Ed25519PrivateKey.generate()
    issuer_seed, auditor_seed = b"\x11" * 32, b"\x22" * 32
    if hybrid_issuer:
        issuer_key = pq.encode_hybrid_public_key(pq.hybrid_public_key(issuer, issuer_seed))
        issuer_alg = pq.HYBRID_ALGORITHM

        def sign_manifest(payload: bytes) -> str:
            return base64.b64encode(pq.sign_hybrid(issuer, issuer_seed, payload)).decode()

    else:
        issuer_key, issuer_alg = _ed_key(issuer), "ed25519"

        def sign_manifest(payload: bytes) -> str:
            return base64.b64encode(issuer.sign(payload)).decode()

    if hybrid_auditor:
        auditor_key = pq.encode_hybrid_public_key(pq.hybrid_public_key(auditor, auditor_seed))
        auditor_alg = pq.HYBRID_ALGORITHM

        def sign_attestation(payload: bytes) -> str:
            return base64.b64encode(pq.sign_hybrid(auditor, auditor_seed, payload)).decode()

    else:
        auditor_key, auditor_alg = _ed_key(auditor), "ed25519"

        def sign_attestation(payload: bytes) -> str:
            return base64.b64encode(auditor.sign(payload)).decode()

    bundle = (
        BundleBuilder(bundle_id, "1.0.0")
        .with_content("Be helpful and harmless.")
        .with_issuer("pq-issuer", issuer_key, "pq-issuer-key")
        .with_auditor("pq-auditor", "pq-auditor-key")
        .build(sign_manifest=sign_manifest, sign_attestation=sign_attestation)
    )
    trust = TrustConfig()
    trust.add_issuer(
        "pq-issuer", _anchor("pq-issuer", "pq-issuer-key", issuer_alg, issuer_key, "issuer")
    )
    trust.add_auditor(
        "pq-auditor", _anchor("pq-auditor", "pq-auditor-key", auditor_alg, auditor_key, "auditor")
    )
    return bundle, trust


def test_builder_declares_suite_from_issuer_key() -> None:
    assert _bundle(True, True)[0].manifest.signature.algorithm == pq.HYBRID_ALGORITHM
    assert _bundle(False, False)[0].manifest.signature.algorithm == "ed25519"


def test_hybrid_bundle_verifies_with_and_without_require_pq() -> None:
    bundle, trust = _bundle(True, True)
    assert Orchestrator(trust).verify(bundle) is VerificationResult.VALID
    bundle, trust = _bundle(True, True)
    assert Orchestrator(trust, require_pq=True).verify(bundle) is VerificationResult.VALID


def test_ed25519_unchanged_and_require_pq_rejects_it() -> None:
    bundle, trust = _bundle(False, False)
    assert Orchestrator(trust).verify(bundle) is VerificationResult.VALID
    bundle, trust = _bundle(False, False)
    result = Orchestrator(trust, require_pq=True).verify(bundle)
    assert result is VerificationResult.INVALID_SIGNATURE
    bundle, trust = _bundle(True, False)
    result = Orchestrator(trust, require_pq=True).verify(bundle)
    assert result is VerificationResult.INVALID_ATTESTATION


def test_suite_must_match_anchor() -> None:
    hybrid_bundle, hybrid_trust = _bundle(True, True)
    ed_bundle, ed_trust = _bundle(False, False)
    # Hybrid bundle against Ed25519 anchors and the reverse are both rejected.
    hybrid_bundle.manifest.issuer.public_key = ed_bundle.manifest.issuer.public_key
    assert Orchestrator(ed_trust).verify(hybrid_bundle) is VerificationResult.INVALID_SIGNATURE
    ed_bundle2, _ = _bundle(False, False)
    assert Orchestrator(hybrid_trust).verify(ed_bundle2) is VerificationResult.INVALID_SIGNATURE


def test_hybrid_anchor_ignores_injected_ed25519_verifier() -> None:
    bundle, trust = _bundle(True, True)
    calls: list[object] = []

    def always_true(*args: object) -> bool:
        calls.append(args)
        return True

    bundle.manifest.signature.value = "base64:" + base64.b64encode(b"\0" * 3373).decode()
    result = Orchestrator(trust, verify_signature=always_true).verify(bundle)
    assert result is VerificationResult.INVALID_SIGNATURE
    assert calls == []


def test_ed25519_half_alone_is_rejected() -> None:
    bundle, trust = _bundle(True, True)
    raw = base64.b64decode(bundle.manifest.signature.value.removeprefix("base64:"))
    bundle.manifest.signature.value = "base64:" + base64.b64encode(raw[:64]).decode()
    assert Orchestrator(trust).verify(bundle) is VerificationResult.INVALID_SIGNATURE


# -- Messaging --------------------------------------------------------------


def _message():
    return create_message(
        "escalation",
        "agent://sender",
        "agent://parent",
        {"severity": "info", "reason": "pq test", "context": "⏰🌅", "requires_ack": False},
    )


def test_messaging_hybrid_roundtrip() -> None:
    secret = b"\x05" * 32
    seed = b"\x06" * 32
    ed = Ed25519PrivateKey.from_private_bytes(secret)
    hybrid_key = pq.hybrid_public_key(ed, seed)
    ed_key = hybrid_key[:32]
    signed = sign_message(_message(), secret, mldsa_seed=seed)
    assert len(signed.signature or "") == len("base64:") + 4500
    assert validate_message(signed) == []
    assert verify_message(signed, hybrid_key)
    assert verify_message(signed, hybrid_key, require_pq=True)
    # The Ed25519 key never accepts a hybrid signature and vice versa.
    assert not verify_message(signed, ed_key)
    classic = sign_message(_message(), secret)
    assert len(classic.signature or "") == len("base64:") + 88
    assert verify_message(classic, ed_key)
    assert not verify_message(classic, ed_key, require_pq=True)
    assert not verify_message(classic, hybrid_key)


# -- Skill signing ----------------------------------------------------------


def test_skill_hybrid_sign_and_verify(tmp_path: Path) -> None:
    skill = tmp_path / "skill"
    skill.mkdir()
    (skill / "SKILL.md").write_text("---\nname: pq-skill\nversion: 1.0.0\n---\nBody.\n")
    private = Ed25519PrivateKey.generate()
    key_path = tmp_path / "key.pem"
    key_path.write_bytes(
        private.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    seed = b"\x33" * 32
    seed_path = tmp_path / "mldsa.seed"
    seed_path.write_text(seed.hex())
    manifest = sign_skill(skill, key_path, mldsa_seed_path=seed_path)
    assert manifest["signature"]["algorithm"] == pq.HYBRID_ALGORITHM
    hybrid_key = pq.encode_hybrid_public_key(pq.hybrid_public_key(private, seed))
    key_id = manifest["issuer"]["key_id"]

    def trust(algorithm: str, public_key: str) -> TrustConfig:
        config = TrustConfig()
        config.add_issuer(
            "creed.space", _anchor("creed.space", key_id, algorithm, public_key, "issuer")
        )
        return config

    assert verify_skill(skill, trust(pq.HYBRID_ALGORITHM, hybrid_key))[0]
    assert verify_skill(skill, trust(pq.HYBRID_ALGORITHM, hybrid_key), require_pq=True)[0]
    ok, reason = verify_skill(skill, trust("ed25519", _ed_key(private)))
    assert not ok and "does not match" in reason

    classic = sign_skill(skill, key_path)
    assert classic["signature"]["algorithm"] == "ed25519"
    assert classic["issuer"]["key_id"] != key_id
    key_id = classic["issuer"]["key_id"]
    assert verify_skill(skill, trust("ed25519", _ed_key(private)))[0]
    ok, _ = verify_skill(skill, trust("ed25519", _ed_key(private)), require_pq=True)
    assert not ok


def test_messaging_schema_accepts_both_signature_suites() -> None:
    from jsonschema import Draft202012Validator

    from vcp.messaging import message_to_dict

    schema_path = Path(__file__).resolve().parents[3] / "schemas" / "vcp-messaging-v2.0.schema.json"
    validator = Draft202012Validator(json.loads(schema_path.read_text(encoding="utf-8")))
    secret, seed = b"\x07" * 32, b"\x08" * 32
    for signed in (
        sign_message(_message(), secret),
        sign_message(_message(), secret, mldsa_seed=seed),
    ):
        assert list(validator.iter_errors(message_to_dict(signed))) == []
    bad = message_to_dict(sign_message(_message(), secret))
    bad["signature"] = bad["signature"][:-4] + "A==="
    assert list(validator.iter_errors(bad)) != []


def test_manifest_schema_accepts_both_signature_suites() -> None:
    from jsonschema import Draft202012Validator

    schema_path = Path(__file__).resolve().parents[3] / "schemas" / "vcp-manifest-v2.schema.json"
    validator = Draft202012Validator(json.loads(schema_path.read_text(encoding="utf-8")))
    for hybrid in (False, True):
        bundle, _ = _bundle(hybrid, hybrid, bundle_id="creed://creed.space/pq-schema")
        manifest = bundle.manifest.to_dict()
        assert list(validator.iter_errors(manifest)) == []
        if hybrid:
            assert manifest["signature"]["algorithm"] == pq.HYBRID_ALGORITHM
            assert manifest["issuer"]["public_key"].startswith("ed25519+mldsa65:")
    bundle, _ = _bundle(True, True, bundle_id="creed://creed.space/pq-schema")
    short_key = bundle.manifest.to_dict()
    short_key["issuer"]["public_key"] = short_key["issuer"]["public_key"][:-4] + "A==="
    assert list(validator.iter_errors(short_key)) != []
    wrong_alg = bundle.manifest.to_dict()
    wrong_alg["signature"]["algorithm"] = "ed25519+ml-dsa-65"
    assert list(validator.iter_errors(wrong_alg)) != []


def test_require_pq_refuses_structural_only_skill(tmp_path: Path) -> None:
    from vcp.skill_security import main as skill_cli

    skill = tmp_path / "skill"
    skill.mkdir()
    (skill / "SKILL.md").write_text("---\nname: pq-skill\nversion: 1.0.0\n---\nBody.\n")
    key_path = tmp_path / "key.pem"
    key_path.write_bytes(
        Ed25519PrivateKey.generate().private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    sign_skill(skill, key_path)
    assert verify_skill(skill, None, allow_structural_only=True)[0]
    ok, reason = verify_skill(skill, None, allow_structural_only=True, require_pq=True)
    assert not ok and "Post-quantum policy" in reason
    assert skill_cli(["verify", str(skill), "--structural-only"]) == 0
    assert skill_cli(["verify", str(skill), "--structural-only", "--require-pq"]) == 1
