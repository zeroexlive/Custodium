//! Per-node peer identity (Phase 14, finding A02).
//!
//! Every node-to-node request is signed with the sending node's
//! own Ed25519 identity key (same pinned `frost-ed25519` key
//! format as approval authorities) and verified against the
//! public key configured for that party index. The shared
//! cluster token remains as a second factor only; possession of
//! it no longer lets a caller impersonate a specific party,
//! inject protocol messages as another participant, or replay a
//! captured request (timestamp window + bounded nonce cache).
//! Confidentiality requires HTTPS peer URLs (TLS termination at
//! the node host / mesh); plain HTTP is accepted only for
//! loopback peers when explicitly allowed for local testing.

use std::collections::HashMap;
use std::sync::Mutex;

use sha2::{Digest, Sha256};

use crate::SvcResult;

/// Header carrying the sending party index.
pub const HEADER_SENDER: &str = "x-custodium-sender";
/// Header carrying the request unix timestamp.
pub const HEADER_TIMESTAMP: &str = "x-custodium-timestamp";
/// Header carrying the unique request nonce.
pub const HEADER_NONCE: &str = "x-custodium-nonce";
/// Header carrying the hex identity signature.
pub const HEADER_SIGNATURE: &str = "x-custodium-signature";

/// Accepted peer-request clock window, seconds either way.
pub const MAX_PEER_CLOCK_SKEW_SECS: i64 = 300;
/// Bound on remembered peer nonces (replay cache).
pub const MAX_REPLAY_NONCES: usize = 10_000;

/// One internal peer request to sign or verify.
#[derive(Clone, Copy)]
pub struct PeerRequest<'a> {
    /// Sending party index.
    pub sender: u16,
    /// Recipient party index.
    pub recipient: u16,
    /// HTTP method.
    pub method: &'a str,
    /// Request path.
    pub path: &'a str,
    /// Unix timestamp.
    pub timestamp: i64,
    /// Unique nonce.
    pub nonce: &'a str,
    /// Exact request body bytes.
    pub body: &'a [u8],
}

/// Canonical bytes a peer signs for one internal request.
pub fn peer_canonical_bytes(req: &PeerRequest<'_>) -> Vec<u8> {
    format!(
        "custodium-peer-v1\n{}\n{}\n{}\n{}\n{}\n{}\n{}",
        req.sender,
        req.recipient,
        req.method,
        req.path,
        req.timestamp,
        req.nonce,
        hex::encode(Sha256::digest(req.body))
    )
    .into_bytes()
}

/// One node's peer identity keypair.
pub struct PeerIdentity {
    signing: frost_ed25519::SigningKey,
}

impl PeerIdentity {
    /// Load from a file containing the 32-byte signing scalar,
    /// hex-encoded (64 chars) or raw.
    pub fn load(path: &std::path::Path) -> SvcResult<Self> {
        let raw = std::fs::read(path)
            .map_err(|e| format!("cannot read peer identity key file {}: {e}", path.display()))?;
        let bytes: Vec<u8> = if raw.len() == 32 {
            raw
        } else {
            let text = String::from_utf8_lossy(&raw);
            hex::decode(text.trim())
                .map_err(|_| "peer identity key file must be 32 raw bytes or 64 hex chars")?
        };
        let signing = frost_ed25519::SigningKey::deserialize(&bytes)
            .map_err(|_| "peer identity key is not a valid signing scalar")?;
        Ok(Self { signing })
    }

    /// Build directly from scalar bytes (tests / synthetic keys).
    pub fn from_scalar_bytes(bytes: &[u8]) -> SvcResult<Self> {
        let signing = frost_ed25519::SigningKey::deserialize(bytes)
            .map_err(|_| "peer identity key is not a valid signing scalar")?;
        Ok(Self { signing })
    }

    /// Hex verifying key to configure on peer nodes.
    pub fn public_key_hex(&self) -> String {
        let verifying = frost_ed25519::VerifyingKey::from(&self.signing);
        hex::encode(verifying.serialize().unwrap_or_default())
    }

    /// Sign one internal request; returns the hex signature.
    pub fn sign_request(&self, req: &PeerRequest<'_>) -> String {
        let bytes = peer_canonical_bytes(req);
        let sig = self.signing.sign(rand::rngs::OsRng, &bytes);
        hex::encode(sig.serialize().unwrap_or_default())
    }
}

/// Verify a peer request signature against the configured public
/// keys for `sender` (current key plus rotation predecessors).
pub fn verify_peer_request(
    public_keys_hex: &[String],
    req: &PeerRequest<'_>,
    signature_hex: &str,
) -> SvcResult<()> {
    let sender = req.sender;
    if public_keys_hex.is_empty() {
        return Err(format!(
            "no peer identity key configured for party {sender}"
        ));
    }
    let sig_bytes =
        hex::decode(signature_hex).map_err(|_| "peer signature is not hex".to_string())?;
    let signature = frost_ed25519::Signature::deserialize(&sig_bytes)
        .map_err(|_| "peer signature is malformed".to_string())?;
    let bytes = peer_canonical_bytes(req);
    for key_hex in public_keys_hex {
        let key_bytes = hex::decode(key_hex)
            .map_err(|_| format!("peer identity key for party {sender} is not hex"))?;
        let verifying = frost_ed25519::VerifyingKey::deserialize(&key_bytes)
            .map_err(|_| format!("peer identity key for party {sender} is invalid"))?;
        if verifying.verify(&bytes, &signature).is_ok() {
            return Ok(());
        }
    }
    Err(format!("peer signature from party {sender} is invalid"))
}

/// Bounded replay cache for peer request nonces.
#[derive(Default)]
pub struct ReplayCache {
    seen: Mutex<HashMap<String, i64>>,
}

impl ReplayCache {
    /// Record `(sender, nonce)`; error if already seen within the
    /// clock window. Expired entries are pruned; the cache never
    /// grows past `MAX_REPLAY_NONCES` (new requests fail closed
    /// rather than evicting live nonces).
    pub fn check_and_record(&self, sender: u16, nonce: &str, now: i64) -> SvcResult<()> {
        if nonce.is_empty() || nonce.len() > 128 {
            return Err("peer nonce is empty or too long".into());
        }
        let mut seen = self.seen.lock().expect("lock");
        seen.retain(|_, expiry| *expiry > now);
        let key = format!("{sender}:{nonce}");
        if seen.contains_key(&key) {
            return Err("peer request replay detected".into());
        }
        if seen.len() >= MAX_REPLAY_NONCES {
            return Err("peer replay cache is full".into());
        }
        seen.insert(key, now + MAX_PEER_CLOCK_SKEW_SECS * 2);
        Ok(())
    }
}

/// Whether a peer base URL is acceptable: HTTPS always; HTTP
/// only for loopback when explicitly allowed (local tests).
pub fn peer_url_allowed(url: &str, allow_insecure_loopback: bool) -> bool {
    if let Some(rest) = url.strip_prefix("https://") {
        return !rest.is_empty();
    }
    if allow_insecure_loopback {
        if let Some(rest) = url.strip_prefix("http://") {
            let host = rest.split(['/', ':']).next().unwrap_or("");
            return matches!(host, "127.0.0.1" | "localhost" | "[::1]");
        }
    }
    false
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn peer_signature_binds_sender_recipient_path_and_body() {
        let id = PeerIdentity::from_scalar_bytes(&[7u8; 32]).expect("identity");
        let keys = vec![id.public_key_hex()];
        let req = PeerRequest {
            sender: 1,
            recipient: 0,
            method: "POST",
            path: "/internal/inbox",
            timestamp: 100,
            nonce: "n-1",
            body: b"{}",
        };
        let sig = id.sign_request(&req);
        assert!(verify_peer_request(&keys, &req, &sig).is_ok());
        // Impersonating another sender, redirecting to another
        // recipient, or altering the body all fail.
        let impersonated = PeerRequest { sender: 2, ..req };
        assert!(verify_peer_request(&keys, &impersonated, &sig).is_err());
        let redirected = PeerRequest {
            recipient: 2,
            ..req
        };
        assert!(verify_peer_request(&keys, &redirected, &sig).is_err());
        let tampered = PeerRequest {
            body: b"{\"x\":1}",
            ..req
        };
        assert!(verify_peer_request(&keys, &tampered, &sig).is_err());
        assert!(verify_peer_request(&[], &req, &sig).is_err());
    }

    #[test]
    fn replay_cache_rejects_duplicates_and_prunes() {
        let cache = ReplayCache::default();
        assert!(cache.check_and_record(1, "abc", 100).is_ok());
        assert!(cache.check_and_record(1, "abc", 101).is_err());
        assert!(cache.check_and_record(2, "abc", 101).is_ok());
        assert!(cache
            .check_and_record(1, "abc", 100 + MAX_PEER_CLOCK_SKEW_SECS * 2 + 1)
            .is_ok());
    }

    #[test]
    fn peer_url_policy() {
        assert!(peer_url_allowed("https://signer-b.internal:8443", false));
        assert!(!peer_url_allowed("http://signer-b.internal:8443", true));
        assert!(!peer_url_allowed("http://127.0.0.1:8401", false));
        assert!(peer_url_allowed("http://127.0.0.1:8401", true));
    }
}
