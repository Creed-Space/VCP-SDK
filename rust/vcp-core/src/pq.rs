//! Hybrid Ed25519+ML-DSA-65 signatures (`creed-hybrid-sig-v1`).
//!
//! Wire format, shared with every Creed implementation:
//!
//! * Algorithm name `Ed25519+ML-DSA-65`; prefix-tagged values use
//!   `ed25519+mldsa65:<base64>`.
//! * Public key = Ed25519 public key (32 bytes) || ML-DSA-65 public key
//!   (1952 bytes) = 1984 bytes.
//! * Signature = Ed25519 signature (64 bytes) || ML-DSA-65 signature
//!   (3309 bytes) = 3373 bytes. Both halves sign the same message bytes, with
//!   pure ML-DSA (FIPS 204) and an empty context string.
//! * A signature is valid only if **both** halves verify. Wrong lengths are
//!   invalid. There is no fallback to either half.
//! * ML-DSA-65 private keys are their 32-byte FIPS 204 seed.
//!
//! Hybrid trust anchors accept only hybrid signatures, and Ed25519 anchors
//! accept only Ed25519 signatures. Nothing here changes Ed25519-only
//! behaviour: callers choose this path only for an anchor or signing key that
//! is explicitly hybrid.
//!
//! ML-DSA-65 is provided by AWS-LC (`aws-lc-rs`). AWS-LC does not build for
//! `wasm32-unknown-unknown`; on that target every hybrid verification returns
//! `false` and hybrid signing returns an error, so hybrid material fails closed.

use base64::engine::general_purpose::STANDARD as BASE64;
use base64::Engine as _;
use ed25519_dalek::{Signer, SigningKey, Verifier, VerifyingKey};

use crate::error::{VcpError, VcpResult};
use crate::transport::canonicalize_manifest;

/// Algorithm name used where a field names the signature algorithm.
pub const HYBRID_ALGORITHM: &str = "Ed25519+ML-DSA-65";

/// Prefix used where a key or signature value is prefix-tagged.
pub const HYBRID_PREFIX: &str = "ed25519+mldsa65";

/// Ed25519 public key length in bytes.
pub const ED25519_PUBLIC_KEY_LEN: usize = 32;

/// Ed25519 signature length in bytes.
pub const ED25519_SIGNATURE_LEN: usize = 64;

/// ML-DSA-65 public key length in bytes (FIPS 204).
pub const MLDSA65_PUBLIC_KEY_LEN: usize = 1952;

/// ML-DSA-65 signature length in bytes (FIPS 204).
pub const MLDSA65_SIGNATURE_LEN: usize = 3309;

/// ML-DSA-65 private key seed length in bytes (FIPS 204 `xi`).
pub const MLDSA65_SEED_LEN: usize = 32;

/// Hybrid public key length: 32 + 1952.
pub const HYBRID_PUBLIC_KEY_LEN: usize = ED25519_PUBLIC_KEY_LEN + MLDSA65_PUBLIC_KEY_LEN;

/// Hybrid signature length: 64 + 3309.
pub const HYBRID_SIGNATURE_LEN: usize = ED25519_SIGNATURE_LEN + MLDSA65_SIGNATURE_LEN;

/// Return `true` when `algorithm` names the hybrid suite (ASCII case-insensitive).
#[must_use]
pub fn is_hybrid_algorithm(algorithm: &str) -> bool {
    algorithm.eq_ignore_ascii_case(HYBRID_ALGORITHM)
}

/// Return `true` when this build can verify and create ML-DSA-65 signatures.
#[must_use]
pub const fn mldsa_supported() -> bool {
    cfg!(not(all(target_arch = "wasm32", target_os = "unknown")))
}

/// Decode an `ed25519+mldsa65:<base64>` public key into its 1984 raw bytes.
///
/// Returns `None` for any other prefix, malformed base64, or a wrong length.
#[must_use]
pub fn decode_hybrid_public_key(value: &str) -> Option<Vec<u8>> {
    let (prefix, encoded) = value.split_once(':')?;
    if !prefix.eq_ignore_ascii_case(HYBRID_PREFIX) {
        return None;
    }
    let decoded = BASE64.decode(encoded).ok()?;
    (decoded.len() == HYBRID_PUBLIC_KEY_LEN).then_some(decoded)
}

/// Encode raw hybrid public key bytes as `ed25519+mldsa65:<base64>`.
///
/// # Errors
///
/// Returns [`VcpError::SignatureError`] when the key is not 1984 bytes.
pub fn encode_hybrid_public_key(public_key: &[u8]) -> VcpResult<String> {
    if public_key.len() != HYBRID_PUBLIC_KEY_LEN {
        return Err(VcpError::SignatureError(format!(
            "hybrid public key must be exactly {HYBRID_PUBLIC_KEY_LEN} bytes, got {}",
            public_key.len()
        )));
    }
    Ok(format!("{HYBRID_PREFIX}:{}", BASE64.encode(public_key)))
}

#[cfg(not(all(target_arch = "wasm32", target_os = "unknown")))]
fn mldsa_verify(public_key: &[u8], message: &[u8], signature: &[u8]) -> bool {
    use aws_lc_rs::signature::{UnparsedPublicKey, ML_DSA_65};
    UnparsedPublicKey::new(&ML_DSA_65, public_key)
        .verify(message, signature)
        .is_ok()
}

#[cfg(all(target_arch = "wasm32", target_os = "unknown"))]
fn mldsa_verify(_public_key: &[u8], _message: &[u8], _signature: &[u8]) -> bool {
    false
}

#[cfg(not(all(target_arch = "wasm32", target_os = "unknown")))]
fn mldsa_keypair(seed: &[u8]) -> VcpResult<aws_lc_rs::signature::PqdsaKeyPair> {
    use aws_lc_rs::signature::{PqdsaKeyPair, ML_DSA_65_SIGNING};
    if seed.len() != MLDSA65_SEED_LEN {
        return Err(VcpError::SignatureError(format!(
            "ML-DSA-65 seed must be exactly {MLDSA65_SEED_LEN} bytes, got {}",
            seed.len()
        )));
    }
    PqdsaKeyPair::from_seed(&ML_DSA_65_SIGNING, seed)
        .map_err(|e| VcpError::SignatureError(format!("invalid ML-DSA-65 seed: {e}")))
}

#[cfg(not(all(target_arch = "wasm32", target_os = "unknown")))]
fn mldsa_public_key(seed: &[u8]) -> VcpResult<Vec<u8>> {
    use aws_lc_rs::signature::KeyPair as _;
    Ok(mldsa_keypair(seed)?.public_key().as_ref().to_vec())
}

#[cfg(not(all(target_arch = "wasm32", target_os = "unknown")))]
fn mldsa_sign(seed: &[u8], message: &[u8]) -> VcpResult<Vec<u8>> {
    let key_pair = mldsa_keypair(seed)?;
    let mut signature = vec![0u8; MLDSA65_SIGNATURE_LEN];
    let written = key_pair
        .sign(message, &mut signature)
        .map_err(|_| VcpError::SignatureError("ML-DSA-65 signing failed".into()))?;
    if written != MLDSA65_SIGNATURE_LEN {
        return Err(VcpError::SignatureError(
            "ML-DSA-65 signature has an unexpected length".into(),
        ));
    }
    Ok(signature)
}

#[cfg(all(target_arch = "wasm32", target_os = "unknown"))]
fn mldsa_public_key(_seed: &[u8]) -> VcpResult<Vec<u8>> {
    Err(VcpError::SignatureError(
        "ML-DSA-65 is unavailable on wasm32-unknown-unknown".into(),
    ))
}

#[cfg(all(target_arch = "wasm32", target_os = "unknown"))]
fn mldsa_sign(_seed: &[u8], _message: &[u8]) -> VcpResult<Vec<u8>> {
    Err(VcpError::SignatureError(
        "ML-DSA-65 is unavailable on wasm32-unknown-unknown".into(),
    ))
}

fn ed25519_signing_key(secret_key: &[u8]) -> VcpResult<SigningKey> {
    let key_bytes: [u8; 32] = secret_key.try_into().map_err(|_| {
        VcpError::SignatureError(format!(
            "Ed25519 secret key must be exactly 32 bytes, got {}",
            secret_key.len()
        ))
    })?;
    Ok(SigningKey::from_bytes(&key_bytes))
}

/// Derive the 1984-byte hybrid public key from an Ed25519 secret key and an
/// ML-DSA-65 seed.
///
/// # Errors
///
/// Returns [`VcpError::SignatureError`] for wrong key lengths, or when ML-DSA
/// is unavailable on this target.
pub fn hybrid_public_key(ed25519_secret_key: &[u8], mldsa65_seed: &[u8]) -> VcpResult<Vec<u8>> {
    let ed = ed25519_signing_key(ed25519_secret_key)?;
    let mut public_key = ed.verifying_key().to_bytes().to_vec();
    public_key.extend_from_slice(&mldsa_public_key(mldsa65_seed)?);
    Ok(public_key)
}

/// Sign `message` with both halves and return the 3373-byte hybrid signature.
///
/// # Errors
///
/// Returns [`VcpError::SignatureError`] for wrong key lengths, or when ML-DSA
/// is unavailable on this target.
pub fn sign_hybrid(
    message: &[u8],
    ed25519_secret_key: &[u8],
    mldsa65_seed: &[u8],
) -> VcpResult<Vec<u8>> {
    let ed = ed25519_signing_key(ed25519_secret_key)?;
    let mut signature = ed.sign(message).to_bytes().to_vec();
    signature.extend_from_slice(&mldsa_sign(mldsa65_seed, message)?);
    Ok(signature)
}

/// Verify raw hybrid signature bytes. Both halves must verify.
///
/// Returns `false` for a wrong public key or signature length, an invalid
/// Ed25519 point, or when either half fails.
#[must_use]
pub fn verify_hybrid(message: &[u8], public_key: &[u8], signature: &[u8]) -> bool {
    if public_key.len() != HYBRID_PUBLIC_KEY_LEN || signature.len() != HYBRID_SIGNATURE_LEN {
        return false;
    }
    let (classical_key, pq_key) = public_key.split_at(ED25519_PUBLIC_KEY_LEN);
    let (classical_sig, pq_sig) = signature.split_at(ED25519_SIGNATURE_LEN);
    let Ok(classical_key) = <[u8; 32]>::try_from(classical_key) else {
        return false;
    };
    let Ok(classical_sig) = <[u8; 64]>::try_from(classical_sig) else {
        return false;
    };
    let Ok(verifying_key) = VerifyingKey::from_bytes(&classical_key) else {
        return false;
    };
    let classical_valid = verifying_key
        .verify(
            message,
            &ed25519_dalek::Signature::from_bytes(&classical_sig),
        )
        .is_ok();
    // Evaluate both halves before combining; neither half is ever sufficient.
    let pq_valid = mldsa_verify(pq_key, message, pq_sig);
    classical_valid && pq_valid
}

/// Verify a base64 hybrid signature (an optional `base64:` prefix is accepted,
/// matching [`crate::transport::verify_ed25519_signature`]).
///
/// # Errors
///
/// Returns [`VcpError::SignatureError`] when the public key or signature is
/// malformed (wrong length or invalid base64).
pub fn verify_hybrid_signature(
    message: &[u8],
    public_key: &[u8],
    signature_b64: &str,
) -> VcpResult<bool> {
    if public_key.len() != HYBRID_PUBLIC_KEY_LEN {
        return Err(VcpError::SignatureError(format!(
            "hybrid public key must be exactly {HYBRID_PUBLIC_KEY_LEN} bytes, got {}",
            public_key.len()
        )));
    }
    let raw_b64 = signature_b64
        .strip_prefix("base64:")
        .unwrap_or(signature_b64);
    let signature = BASE64
        .decode(raw_b64)
        .map_err(|e| VcpError::SignatureError(format!("invalid base64 signature: {e}")))?;
    if signature.len() != HYBRID_SIGNATURE_LEN {
        return Err(VcpError::SignatureError(format!(
            "hybrid signature must be exactly {HYBRID_SIGNATURE_LEN} bytes"
        )));
    }
    Ok(verify_hybrid(message, public_key, &signature))
}

/// Sign a manifest's canonical bytes (excluding `"signature"`) with the hybrid
/// suite and return standard base64.
///
/// # Errors
///
/// Returns an error for malformed keys, canonicalization failure, or when
/// ML-DSA is unavailable on this target.
pub fn sign_manifest_hybrid(
    manifest: &serde_json::Value,
    ed25519_secret_key: &[u8],
    mldsa65_seed: &[u8],
) -> VcpResult<String> {
    let canonical = canonicalize_manifest(manifest)?;
    Ok(BASE64.encode(sign_hybrid(&canonical, ed25519_secret_key, mldsa65_seed)?))
}

/// Verify a hybrid manifest signature over the same canonical bytes that the
/// Ed25519 manifest signature covers.
///
/// # Errors
///
/// Returns an error for malformed keys or signatures, or canonicalization failure.
pub fn verify_manifest_hybrid_signature(
    manifest: &serde_json::Value,
    public_key: &[u8],
    signature_b64: &str,
) -> VcpResult<bool> {
    let canonical = canonicalize_manifest(manifest)?;
    verify_hybrid_signature(&canonical, public_key, signature_b64)
}

#[cfg(all(test, not(all(target_arch = "wasm32", target_os = "unknown"))))]
mod tests {
    use super::*;

    #[derive(serde::Deserialize)]
    struct Fixture {
        alg_id: String,
        prefix_id: String,
        pk_len: usize,
        sig_len: usize,
        vectors: Vec<Vector>,
    }

    #[derive(serde::Deserialize)]
    struct Vector {
        id: String,
        procedure: String,
        ed25519_seed_hex: Option<String>,
        mldsa65_seed_hex: Option<String>,
        public_key_hex: String,
        message_hex: String,
        signature_hex: String,
        expected: Expected,
    }

    #[derive(serde::Deserialize)]
    struct Expected {
        valid: bool,
    }

    fn hex(value: &str) -> Vec<u8> {
        (0..value.len())
            .step_by(2)
            .map(|i| u8::from_str_radix(&value[i..i + 2], 16).unwrap())
            .collect()
    }

    fn fixture() -> Fixture {
        serde_json::from_str(include_str!("../testdata/hybrid_signature.json")).unwrap()
    }

    #[test]
    fn fixture_constants_match_format() {
        let f = fixture();
        assert_eq!(f.alg_id, HYBRID_ALGORITHM);
        assert_eq!(f.prefix_id, HYBRID_PREFIX);
        assert_eq!(f.pk_len, HYBRID_PUBLIC_KEY_LEN);
        assert_eq!(f.sig_len, HYBRID_SIGNATURE_LEN);
    }

    #[test]
    fn shared_vectors_verify_exactly_as_expected() {
        let f = fixture();
        assert_eq!(f.vectors.len(), 9);
        for v in &f.vectors {
            let pk = hex(&v.public_key_hex);
            let msg = hex(&v.message_hex);
            let sig = hex(&v.signature_hex);
            assert_eq!(verify_hybrid(&msg, &pk, &sig), v.expected.valid, "{}", v.id);
            if v.procedure == "derive_and_verify" {
                let derived = hybrid_public_key(
                    &hex(v.ed25519_seed_hex.as_deref().unwrap()),
                    &hex(v.mldsa65_seed_hex.as_deref().unwrap()),
                )
                .unwrap();
                assert_eq!(derived, pk, "{} public key derivation", v.id);
            }
        }
    }

    #[test]
    fn sign_then_verify_roundtrip_and_both_halves_required() {
        let f = fixture();
        let v = &f.vectors[1];
        let ed = hex(v.ed25519_seed_hex.as_deref().unwrap());
        let ml = hex(v.mldsa65_seed_hex.as_deref().unwrap());
        let pk = hybrid_public_key(&ed, &ml).unwrap();
        let msg = b"vcp hybrid roundtrip";
        let sig = sign_hybrid(msg, &ed, &ml).unwrap();
        assert_eq!(sig.len(), HYBRID_SIGNATURE_LEN);
        assert!(verify_hybrid(msg, &pk, &sig));
        // The Ed25519 half alone, and a signature over other bytes, never verify.
        assert!(!verify_hybrid(msg, &pk, &sig[..ED25519_SIGNATURE_LEN]));
        assert!(!verify_hybrid(b"other", &pk, &sig));
        let b64 = BASE64.encode(&sig);
        assert!(verify_hybrid_signature(msg, &pk, &format!("base64:{b64}")).unwrap());
        assert!(verify_hybrid_signature(msg, &pk, &BASE64.encode(&sig[..64])).is_err());
    }

    #[test]
    fn manifest_roundtrip_and_key_encoding() {
        let ed = [7u8; 32];
        let ml = [9u8; 32];
        let pk = hybrid_public_key(&ed, &ml).unwrap();
        let encoded = encode_hybrid_public_key(&pk).unwrap();
        assert!(encoded.starts_with("ed25519+mldsa65:"));
        assert_eq!(decode_hybrid_public_key(&encoded).unwrap(), pk);
        assert!(decode_hybrid_public_key(&format!("ed25519:{}", BASE64.encode(&pk))).is_none());
        let manifest = serde_json::json!({"bundle": {"id": "pq"}, "signature": {"value": "x"}});
        let sig = sign_manifest_hybrid(&manifest, &ed, &ml).unwrap();
        assert!(verify_manifest_hybrid_signature(&manifest, &pk, &sig).unwrap());
        let tampered = serde_json::json!({"bundle": {"id": "pq2"}});
        assert!(!verify_manifest_hybrid_signature(&tampered, &pk, &sig).unwrap());
        assert!(sign_hybrid(b"x", &ed, &[0u8; 31]).is_err());
    }
}
