"""Security regression tests for signed VCP skills."""

from __future__ import annotations

import json
import os
import stat
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from vcp.skill_security import (
    MAX_SKILL_FILE_BYTES,
    compute_skill_hash,
    main,
    sign_skill,
    verify_skill,
)
from vcp.trust import TrustAnchor, TrustConfig


def _make_signed_skill(tmp_path: Path) -> tuple[Path, TrustConfig]:
    skill = tmp_path / "skill"
    skill.mkdir()
    (skill / "SKILL.md").write_text(
        "---\nname: safe-skill\nversion: 1.0.0\n---\n# Safe skill\n",
        encoding="utf-8",
    )
    private_key = Ed25519PrivateKey.generate()
    key_path = tmp_path / "key.pem"
    key_path.write_bytes(
        private_key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    manifest = sign_skill(skill, key_path, issuer="test-issuer")
    public_key = private_key.public_key().public_bytes(
        serialization.Encoding.Raw,
        serialization.PublicFormat.Raw,
    )
    import base64

    now = datetime.now(timezone.utc)
    anchor = TrustAnchor(
        id="test-issuer",
        key_id=manifest["issuer"]["key_id"],
        algorithm="ed25519",
        public_key=base64.b64encode(public_key).decode("ascii"),
        anchor_type="issuer",
        valid_from=now - timedelta(days=1),
        valid_until=now + timedelta(days=1),
    )
    trust = TrustConfig()
    trust.add_issuer("test-issuer", anchor)
    return skill, trust


def test_trusted_signature_verification_succeeds(tmp_path: Path) -> None:
    skill, trust = _make_signed_skill(tmp_path)
    valid, reason = verify_skill(skill, trust)
    assert valid, reason


def test_signed_hash_binds_content_to_each_file(tmp_path: Path) -> None:
    skill, trust = _make_signed_skill(tmp_path)
    skill_file = skill / "SKILL.md"
    original = skill_file.read_text(encoding="utf-8")
    marker = "\n\n=== SKILL.md ===\n"
    guide = skill / "GUIDE.md"
    guide.write_text("alpha", encoding="utf-8")
    skill_file.write_text(original + marker + "tail", encoding="utf-8")
    manifest = sign_skill(skill, tmp_path / "key.pem", issuer="test-issuer")
    assert verify_skill(skill, trust)[0]

    # These allocations had identical delimiter-concatenated hash input.
    guide.write_text("alpha" + marker + original, encoding="utf-8")
    skill_file.write_text("tail", encoding="utf-8")
    assert compute_skill_hash(skill) != manifest["skill"]["content_hash"]
    valid, reason = verify_skill(skill, trust)
    assert not valid
    assert "Content modified" in reason


@pytest.mark.parametrize("scheme", [None, "legacy", "vcp-skill-files-v999", 1])
@pytest.mark.parametrize("structural_only", [False, True])
def test_legacy_or_unknown_hash_schemes_are_never_accepted(
    tmp_path: Path, scheme: object, structural_only: bool
) -> None:
    skill, trust = _make_signed_skill(tmp_path)
    path = skill / "manifest.json"
    manifest = json.loads(path.read_text(encoding="utf-8"))
    if scheme is None:
        manifest["skill"].pop("content_hash_scheme")
    else:
        manifest["skill"]["content_hash_scheme"] = scheme
    path.write_text(json.dumps(manifest), encoding="utf-8")
    before = path.read_bytes()
    valid, reason = (
        verify_skill(skill, allow_structural_only=True)
        if structural_only
        else verify_skill(skill, trust)
    )
    assert not valid
    assert "legacy skill hash scheme" in reason
    assert path.read_bytes() == before
    with pytest.raises(ValueError, match="preserve the legacy manifest"):
        sign_skill(skill, tmp_path / "key.pem", issuer="test-issuer")
    assert path.read_bytes() == before


@pytest.mark.skipif(os.name == "nt", reason="POSIX mode bits are not portable to Windows")
def test_signed_manifest_is_private_by_default(tmp_path: Path) -> None:
    skill, _trust = _make_signed_skill(tmp_path)
    mode = stat.S_IMODE((skill / "manifest.json").stat().st_mode)
    assert mode == 0o600


def test_verification_requires_explicit_trust_mode(tmp_path: Path) -> None:
    skill, _trust = _make_signed_skill(tmp_path)
    valid, reason = verify_skill(skill)
    assert not valid
    assert "Trust configuration is required" in reason

    structural, structural_reason = verify_skill(skill, allow_structural_only=True)
    assert structural, structural_reason


def test_manifest_signed_fields_must_be_complete(tmp_path: Path) -> None:
    skill, trust = _make_signed_skill(tmp_path)
    manifest_path = skill / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest["signature"]["signed_fields"].remove("skill")
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    valid, reason = verify_skill(skill, trust)
    assert not valid
    assert "signed_fields" in reason


def test_duplicate_manifest_keys_are_rejected(tmp_path: Path) -> None:
    skill, _trust = _make_signed_skill(tmp_path)
    manifest_path = skill / "manifest.json"
    manifest_path.write_text(
        '{"vcp_version":"2.0","vcp_version":"1.0"}',
        encoding="utf-8",
    )
    valid, reason = verify_skill(skill, allow_structural_only=True)
    assert not valid
    assert "Duplicate JSON object key" in reason


@pytest.mark.parametrize(
    "timestamps",
    [
        "not-an-object",
        {"iat": None, "nbf": None, "exp": None, "jti": "x"},
        {"iat": "2026-01-01", "nbf": "2026-01-01", "exp": "2026-01-02", "jti": "x"},
    ],
)
def test_malformed_timestamps_return_a_verification_failure(
    tmp_path: Path,
    timestamps: object,
) -> None:
    skill, _trust = _make_signed_skill(tmp_path)
    manifest_path = skill / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest["timestamps"] = timestamps
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    valid, reason = verify_skill(skill, allow_structural_only=True)
    assert not valid
    assert "timestamp" in reason.lower()


@pytest.mark.parametrize("expires_days", [True, False, 0, 91, 1.5])
def test_signing_rejects_invalid_validity_bounds(tmp_path: Path, expires_days: object) -> None:
    skill, _trust = _make_signed_skill(tmp_path)
    key_path = tmp_path / "unused-key.pem"
    with pytest.raises(ValueError, match="expires_days"):
        sign_skill(skill, key_path, expires_days=expires_days)  # type: ignore[arg-type]


def test_declared_file_list_must_match_directory(tmp_path: Path) -> None:
    skill, _trust = _make_signed_skill(tmp_path)
    manifest_path = skill / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest["skill"]["files"] = []
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    valid, reason = verify_skill(skill, allow_structural_only=True)
    assert not valid
    assert "file list" in reason


def test_symbolic_links_are_rejected(tmp_path: Path) -> None:
    skill = tmp_path / "skill"
    skill.mkdir()
    outside = tmp_path / "outside.md"
    outside.write_text("outside", encoding="utf-8")
    (skill / "SKILL.md").symlink_to(outside)
    with pytest.raises(ValueError, match="Symbolic links"):
        compute_skill_hash(skill)


def test_oversized_markdown_is_rejected(tmp_path: Path) -> None:
    skill = tmp_path / "skill"
    skill.mkdir()
    (skill / "SKILL.md").write_bytes(b"x" * (MAX_SKILL_FILE_BYTES + 1))
    with pytest.raises(ValueError, match="exceeds"):
        compute_skill_hash(skill)


@pytest.mark.parametrize("newline", ["\n", "\r\n", "\r"])
def test_signing_preserves_universal_newline_frontmatter(tmp_path: Path, newline: str) -> None:
    skill, trust = _make_signed_skill(tmp_path)
    content = "---\nname: newline-skill\nversion: 1.2.3\n---\n\n# Rules\n"
    (skill / "SKILL.md").write_bytes(content.encode("utf-8"))
    expected_hash = compute_skill_hash(skill)
    (skill / "SKILL.md").write_bytes(content.replace("\n", newline).encode("utf-8"))
    assert compute_skill_hash(skill) == expected_hash
    manifest = sign_skill(skill, tmp_path / "key.pem", issuer="test-issuer")
    assert manifest["skill"]["name"] == "newline-skill"
    assert manifest["skill"]["version"] == "1.2.3"
    assert manifest["skill"]["content_hash"] == expected_hash
    valid, reason = verify_skill(skill, trust)
    assert valid, reason


@pytest.mark.parametrize("unsafe_kind", ["symlink", "oversized"])
def test_signing_checks_markdown_before_frontmatter(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, unsafe_kind: str
) -> None:
    import vcp.skill_security as security

    skill = tmp_path / "skill"
    skill.mkdir()
    if unsafe_kind == "symlink":
        outside = tmp_path / "outside.md"
        outside.write_text("outside", encoding="utf-8")
        (skill / "SKILL.md").symlink_to(outside)
    else:
        monkeypatch.setattr(security, "MAX_SKILL_FILE_BYTES", 8)
        (skill / "SKILL.md").write_bytes(b"x" * 9)

    def unexpected_parse(_content: str) -> dict[str, object]:
        pytest.fail("unsafe Markdown reached frontmatter parsing")

    monkeypatch.setattr(security, "_parse_frontmatter", unexpected_parse)
    with pytest.raises(ValueError, match="Symbolic links|exceeds"):
        sign_skill(skill, tmp_path / "missing-key.pem", issuer="test-issuer")


def test_cli_requires_explicit_verification_mode(tmp_path: Path) -> None:
    skill, _trust = _make_signed_skill(tmp_path)
    assert main(["verify", str(skill)]) == 1
    assert main(["verify", str(skill), "--structural-only"]) == 0


@pytest.mark.parametrize("size", [8, 9])
def test_bounded_utf8_read_accepts_exact_cap_and_rejects_one_over(
    tmp_path: Path, size: int
) -> None:
    import vcp.skill_security as security

    path = tmp_path / "manifest.json"
    path.write_bytes(b"x" * size)
    if size == 8:
        assert security._read_bounded_utf8(path, 8) == "x" * 8
    else:
        with pytest.raises(ValueError, match="exceeds 8 bytes"):
            security._read_bounded_utf8(path, 8)


@pytest.mark.parametrize("limit_kind", ["file", "total"])
@pytest.mark.parametrize("over_limit", [False, True])
def test_hash_checks_actual_bytes_after_inspection(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    limit_kind: str,
    over_limit: bool,
) -> None:
    import vcp.skill_security as security

    skill = tmp_path / "skill"
    skill.mkdir()
    first = skill / "A.md"
    second = skill / "B.md"
    first.write_bytes(b"a")
    second.write_bytes(b"b")
    monkeypatch.setattr(security, "MAX_SKILL_FILE_BYTES", 8)
    monkeypatch.setattr(security, "MAX_SKILL_TOTAL_BYTES", 12)
    inspect = security._skill_markdown_files

    def inspect_then_grow(directory: Path) -> list[Path]:
        files = inspect(directory)
        first.write_bytes(b"a" * (8 + int(over_limit) if limit_kind == "file" else 6))
        second.write_bytes(b"b" * (1 if limit_kind == "file" else 6 + int(over_limit)))
        return files

    monkeypatch.setattr(security, "_skill_markdown_files", inspect_then_grow)
    if over_limit:
        message = "exceeds 8 bytes" if limit_kind == "file" else "exceeds 12 total bytes"
        with pytest.raises(ValueError, match=message):
            compute_skill_hash(skill)
    else:
        assert compute_skill_hash(skill).startswith("sha256:")
