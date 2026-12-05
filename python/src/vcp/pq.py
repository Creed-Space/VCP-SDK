"""Hybrid Ed25519+ML-DSA-65 signatures (``creed-hybrid-sig-v1``).

Wire format, shared with every Creed implementation:

* Algorithm name ``Ed25519+ML-DSA-65``; prefix-tagged values use
  ``ed25519+mldsa65:<base64>``.
* Public key = Ed25519 public key (32 bytes) || ML-DSA-65 public key
  (1952 bytes) = 1984 bytes.
* Signature = Ed25519 signature (64 bytes) || ML-DSA-65 signature
  (3309 bytes) = 3373 bytes. Both halves sign the same message bytes, with pure
  ML-DSA (FIPS 204) and an empty context string.
* A signature is valid only if both halves verify. Wrong lengths are invalid.
  There is no fallback to either half.
* ML-DSA-65 private keys are their 32-byte FIPS 204 seed.

Hybrid trust anchors accept only hybrid signatures and Ed25519 anchors accept
only Ed25519 signatures. Callers reach this module only for an anchor or signing
key that is explicitly hybrid, so Ed25519-only deployments are unaffected.

``cryptography`` provides ML-DSA-65 in its ``mldsa`` module (verified here with
the 50.0.0 wheels). The import is deferred to the hybrid path: on an older
``cryptography`` every hybrid verification returns ``False`` (fail closed) and
hybrid signing raises :class:`HybridUnavailableError`.
"""

from __future__ import annotations

import base64
import binascii

HYBRID_ALGORITHM = "Ed25519+ML-DSA-65"
HYBRID_PREFIX = "ed25519+mldsa65"
ED25519_PUBLIC_KEY_LEN = 32
ED25519_SIGNATURE_LEN = 64
MLDSA65_PUBLIC_KEY_LEN = 1952
MLDSA65_SIGNATURE_LEN = 3309
MLDSA65_SEED_LEN = 32
HYBRID_PUBLIC_KEY_LEN = ED25519_PUBLIC_KEY_LEN + MLDSA65_PUBLIC_KEY_LEN
HYBRID_SIGNATURE_LEN = ED25519_SIGNATURE_LEN + MLDSA65_SIGNATURE_LEN


class HybridUnavailableError(RuntimeError):
    """Raised when the installed ``cryptography`` cannot provide ML-DSA-65."""


def is_hybrid_algorithm(algorithm: object) -> bool:
    """Return True when ``algorithm`` names the hybrid suite (ASCII case-insensitive)."""
    return isinstance(algorithm, str) and algorithm.lower() == HYBRID_ALGORITHM.lower()


def _mldsa() -> object | None:
    try:
        from cryptography.hazmat.primitives.asymmetric import mldsa
    except ImportError:
        return None
    return mldsa


def mldsa_supported() -> bool:
    """Return True when ML-DSA-65 signing and verification are available."""
    mldsa = _mldsa()
    if mldsa is None:
        return False
    try:
        mldsa.MLDSA65PrivateKey.from_seed_bytes(bytes(MLDSA65_SEED_LEN))  # type: ignore[attr-defined]
    except Exception:  # UnsupportedAlgorithm on backends without ML-DSA
        return False
    return True


def decode_hybrid_public_key(value: object) -> bytes:
    """Decode an ``ed25519+mldsa65:<base64>`` key into its 1984 raw bytes."""
    if not isinstance(value, str):
        raise ValueError("Hybrid public key must be a string")
    prefix, separator, encoded = value.partition(":")
    if separator != ":" or prefix.lower() != HYBRID_PREFIX or not encoded:
        raise ValueError(f"Expected an {HYBRID_PREFIX}:<base64> public key")
    try:
        key_bytes = base64.b64decode(encoded, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise ValueError("Hybrid public key is not valid base64") from exc
    if len(key_bytes) != HYBRID_PUBLIC_KEY_LEN:
        raise ValueError(f"Hybrid public keys must be exactly {HYBRID_PUBLIC_KEY_LEN} bytes")
    return key_bytes


def encode_hybrid_public_key(public_key: bytes) -> str:
    """Encode raw hybrid public key bytes as ``ed25519+mldsa65:<base64>``."""
    if not isinstance(public_key, bytes) or len(public_key) != HYBRID_PUBLIC_KEY_LEN:
        raise ValueError(f"Hybrid public keys must be exactly {HYBRID_PUBLIC_KEY_LEN} bytes")
    return f"{HYBRID_PREFIX}:{base64.b64encode(public_key).decode('ascii')}"


def verify_hybrid(public_key: bytes, message: bytes, signature: bytes) -> bool:
    """Verify raw hybrid signature bytes. Both halves must verify."""
    if (
        not isinstance(public_key, bytes)
        or not isinstance(message, bytes)
        or not isinstance(signature, bytes)
        or len(public_key) != HYBRID_PUBLIC_KEY_LEN
        or len(signature) != HYBRID_SIGNATURE_LEN
    ):
        return False
    mldsa = _mldsa()
    if mldsa is None:
        return False
    from cryptography.exceptions import InvalidSignature, UnsupportedAlgorithm
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

    classical_valid = True
    try:
        Ed25519PublicKey.from_public_bytes(public_key[:ED25519_PUBLIC_KEY_LEN]).verify(
            signature[:ED25519_SIGNATURE_LEN], message
        )
    except (InvalidSignature, ValueError):
        classical_valid = False
    pq_valid = True
    try:
        mldsa.MLDSA65PublicKey.from_public_bytes(  # type: ignore[attr-defined]
            public_key[ED25519_PUBLIC_KEY_LEN:]
        ).verify(signature[ED25519_SIGNATURE_LEN:], message)
    except (InvalidSignature, UnsupportedAlgorithm, ValueError):
        pq_valid = False
    return classical_valid and pq_valid


def _private_keys(ed25519_private_key: object, mldsa65_seed: bytes) -> tuple[object, object]:
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    if isinstance(ed25519_private_key, bytes):
        ed25519_private_key = Ed25519PrivateKey.from_private_bytes(ed25519_private_key)
    if not isinstance(ed25519_private_key, Ed25519PrivateKey):
        raise TypeError("ed25519_private_key must be an Ed25519PrivateKey or 32 raw bytes")
    if not isinstance(mldsa65_seed, bytes) or len(mldsa65_seed) != MLDSA65_SEED_LEN:
        raise ValueError(f"ML-DSA-65 seed must be exactly {MLDSA65_SEED_LEN} bytes")
    mldsa = _mldsa()
    if mldsa is None:
        raise HybridUnavailableError("the installed cryptography package has no ML-DSA")
    try:
        pq_key = mldsa.MLDSA65PrivateKey.from_seed_bytes(mldsa65_seed)  # type: ignore[attr-defined]
    except Exception as exc:
        raise HybridUnavailableError("ML-DSA-65 is unavailable on this backend") from exc
    return ed25519_private_key, pq_key


def hybrid_public_key(ed25519_private_key: object, mldsa65_seed: bytes) -> bytes:
    """Return the 1984-byte hybrid public key for the two private keys."""
    classical, pq_key = _private_keys(ed25519_private_key, mldsa65_seed)
    return bytes(
        classical.public_key().public_bytes_raw()  # type: ignore[attr-defined]
        + pq_key.public_key().public_bytes_raw()  # type: ignore[attr-defined]
    )


def sign_hybrid(ed25519_private_key: object, mldsa65_seed: bytes, message: bytes) -> bytes:
    """Sign ``message`` with both halves and return the 3373-byte signature."""
    if not isinstance(message, bytes):
        raise TypeError("message must be bytes")
    classical, pq_key = _private_keys(ed25519_private_key, mldsa65_seed)
    signature = classical.sign(message) + pq_key.sign(message)  # type: ignore[attr-defined]
    if len(signature) != HYBRID_SIGNATURE_LEN:
        raise HybridUnavailableError("hybrid signature has an unexpected length")
    return bytes(signature)


def load_mldsa65_seed(data: bytes) -> bytes:
    """Parse an ML-DSA-65 seed file: 32 raw bytes or 64 hexadecimal characters."""
    if len(data) == MLDSA65_SEED_LEN:
        return data
    text = data.strip()
    if len(text) == MLDSA65_SEED_LEN * 2:
        try:
            return bytes.fromhex(text.decode("ascii"))
        except (UnicodeDecodeError, ValueError) as exc:
            raise ValueError("ML-DSA-65 seed must be 32 raw bytes or 64 hex characters") from exc
    raise ValueError("ML-DSA-65 seed must be 32 raw bytes or 64 hex characters")
