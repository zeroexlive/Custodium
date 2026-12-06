//! Independent signing authorization (Phase 14, finding A01).
//!
//! A signing request must carry a canonical bound intent plus a
//! quorum of approval signatures from approval authorities whose
//! public keys are configured on the signer node itself. The
//! Django/API credential alone can therefore no longer obtain a
//! signature over an arbitrary digest or message: every
//! participating signer independently verifies the same intent,
//! its expiry, the exact signing payload hash, and the approval
//! quorum before joining the ceremony, and burns the intent id in
//! a persisted consumed registry so it cannot be replayed.
//!
//! Approval keys are Ed25519 keys in the `frost-ed25519` key
//! format already pinned by this workspace (32-byte scalar
//! signing key held only by the approval authority; 32-byte
//! verifying key configured on signers). No new cryptographic
//! primitive is introduced. This module does not reconstruct
//! chain transactions from intent fields; that per-chain check
//! remains a Phase 16 / independent-review gate, and production
//! signing stays disabled.

use std::collections::HashSet;

use serde::{Deserialize, Serialize};
use sha2::{Digest, Sha256};

use crate::SvcResult;

/// Maximum accepted intent lifetime, in seconds.
pub const MAX_INTENT_LIFETIME_SECS: i64 = 900;
/// Clock-skew allowance for `issued_at`, in seconds.
pub const MAX_CLOCK_SKEW_SECS: i64 = 60;

/// Networks whose signing semantics this build understands at the
/// intent layer. Unknown networks fail closed.
pub const KNOWN_NETWORKS: &[&str] = &[
    "ethereum",
    "ethereum-sepolia",
    "bsc",
    "bsc-testnet",
    "tron",
    "tron-nile",
    "solana",
    "solana-devnet",
    "ton",
    "ton-testnet",
];

/// Canonical bound intent. Amounts are integer base-unit strings;
/// floats never appear. `asset_id` is `network:identity` where
/// identity is the contract/mint/master address (or `native`),
/// never a bare symbol.
#[derive(Debug, Clone, Serialize, Deserialize, PartialEq, Eq)]
#[serde(deny_unknown_fields)]
pub struct SigningIntent {
    /// Schema version; only 1 is understood.
    pub version: u32,
    /// Unique single-use intent identifier.
    pub intent_id: String,
    /// Business operation this intent belongs to.
    pub operation_id: String,
    /// Tenant (organization) identifier.
    pub tenant_id: String,
    /// Project identifier.
    pub project_id: String,
    /// Wallet identifier.
    pub wallet_id: String,
    /// Signer-service key identifier; must match the request path.
    pub key_id: String,
    /// Network slug; must be a known network.
    pub network: String,
    /// `network:contract-or-native` asset identity.
    pub asset_id: String,
    /// withdrawal | sweep | gas_topup | consolidation
    pub operation: String,
    /// Source address (the wallet's address on `network`).
    pub source_address: String,
    /// Destination address approved for this operation.
    pub destination_address: String,
    /// Amount in integer base units, decimal string, positive.
    pub amount: String,
    /// Fee asset identity, same format as `asset_id`.
    pub fee_asset_id: String,
    /// Maximum fee in integer base units, decimal string.
    pub fee_max_amount: String,
    /// Hex SHA-256 of the full chain signable payload.
    pub payload_hash: String,
    /// Hex of the exact bytes being threshold-signed: the 32-byte
    /// digest itself for ECDSA, SHA-256(message) for FROST.
    pub signing_payload_hash: String,
    /// Policy version the approvals were evaluated against.
    pub policy_version: String,
    /// Chain nonce / sequence / blockhash binding, as text.
    pub nonce_or_sequence: String,
    /// Issue time, unix seconds.
    pub issued_at: i64,
    /// Expiry time, unix seconds (short-lived).
    pub expires_at: i64,
}

/// One approval authority's signature over the canonical intent.
#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Approval {
    /// Configured authority identifier.
    pub authority_id: String,
    /// Hex Ed25519 signature (64 bytes) over `canonical_bytes`.
    pub signature_hex: String,
}

/// An approval authority trust root configured on the signer.
#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct ApprovalAuthority {
    /// Authority identifier referenced by approvals.
    pub id: String,
    /// Hex verifying key (32 bytes).
    pub public_key_hex: String,
    /// Revoked authorities never count toward quorum.
    #[serde(default)]
    pub revoked: bool,
    /// Optional validity window start, unix seconds.
    #[serde(default)]
    pub valid_from: Option<i64>,
    /// Optional validity window end, unix seconds.
    #[serde(default)]
    pub valid_until: Option<i64>,
}

/// Signer-local authorization policy (trust roots + quorum).
#[derive(Debug, Clone, Default, Serialize, Deserialize)]
pub struct AuthorizationPolicy {
    /// Configured approval authorities.
    #[serde(default)]
    pub authorities: Vec<ApprovalAuthority>,
    /// Distinct valid approvals required. Zero disables signing.
    #[serde(default)]
    pub quorum: usize,
    /// Policy versions this signer accepts; empty accepts none.
    #[serde(default)]
    pub allowed_policy_versions: Vec<String>,
}

fn canonical_value(value: &serde_json::Value) -> serde_json::Value {
    match value {
        serde_json::Value::Object(map) => {
            let mut keys: Vec<&String> = map.keys().collect();
            keys.sort();
            let mut out = serde_json::Map::new();
            for k in keys {
                out.insert(k.clone(), canonical_value(&map[k]));
            }
            serde_json::Value::Object(out)
        }
        serde_json::Value::Array(items) => {
            serde_json::Value::Array(items.iter().map(canonical_value).collect())
        }
        other => other.clone(),
    }
}

/// Canonical bytes approval authorities sign. Domain-separated,
/// sorted-key compact JSON; the Django client mirrors this exact
/// construction for its intent hash.
pub fn canonical_bytes(intent: &SigningIntent) -> SvcResult<Vec<u8>> {
    let value = serde_json::to_value(intent).map_err(crate::err)?;
    let text = serde_json::to_string(&canonical_value(&value)).map_err(crate::err)?;
    let mut out = b"custodium-intent-v1\0".to_vec();
    out.extend_from_slice(text.as_bytes());
    Ok(out)
}

/// Hex SHA-256 of the canonical intent bytes.
pub fn intent_hash(intent: &SigningIntent) -> SvcResult<String> {
    Ok(hex::encode(Sha256::digest(canonical_bytes(intent)?)))
}

fn is_integer_amount(s: &str, allow_zero: bool) -> bool {
    !s.is_empty()
        && s.len() <= 78
        && s.bytes().all(|b| b.is_ascii_digit())
        && (s == "0" || !s.starts_with('0'))
        && (allow_zero || s != "0")
}

fn is_hex32(s: &str) -> bool {
    s.len() == 64 && s.bytes().all(|b| b.is_ascii_hexdigit())
}

fn check_asset_id(network: &str, asset_id: &str, field: &str) -> SvcResult<()> {
    let Some((net, identity)) = asset_id.split_once(':') else {
        return Err(format!("{field} must be network:identity"));
    };
    if net != network || identity.is_empty() || identity.len() > 128 {
        return Err(format!("{field} does not belong to network {network}"));
    }
    Ok(())
}

/// Validate intent structure/semantics independent of approvals.
pub fn validate_intent(intent: &SigningIntent, now: i64) -> SvcResult<()> {
    if intent.version != 1 {
        return Err(format!("unsupported intent version {}", intent.version));
    }
    for (field, value) in [
        ("intent_id", &intent.intent_id),
        ("operation_id", &intent.operation_id),
        ("tenant_id", &intent.tenant_id),
        ("project_id", &intent.project_id),
        ("wallet_id", &intent.wallet_id),
        ("key_id", &intent.key_id),
        ("source_address", &intent.source_address),
        ("destination_address", &intent.destination_address),
        ("policy_version", &intent.policy_version),
        ("nonce_or_sequence", &intent.nonce_or_sequence),
    ] {
        if value.is_empty() || value.len() > 256 {
            return Err(format!("intent {field} is empty or too long"));
        }
    }
    crate::store::validate_key_id(&intent.key_id)?;
    if !KNOWN_NETWORKS.contains(&intent.network.as_str()) {
        return Err(format!("unknown network {}", intent.network));
    }
    if !matches!(
        intent.operation.as_str(),
        "withdrawal" | "sweep" | "gas_topup" | "consolidation"
    ) {
        return Err(format!("unknown operation {}", intent.operation));
    }
    check_asset_id(&intent.network, &intent.asset_id, "asset_id")?;
    check_asset_id(&intent.network, &intent.fee_asset_id, "fee_asset_id")?;
    if !is_integer_amount(&intent.amount, false) {
        return Err("intent amount must be a positive integer string".into());
    }
    if !is_integer_amount(&intent.fee_max_amount, true) {
        return Err("intent fee_max_amount must be an integer string".into());
    }
    if !is_hex32(&intent.payload_hash) || !is_hex32(&intent.signing_payload_hash) {
        return Err("intent payload hashes must be 64 hex chars".into());
    }
    if intent.issued_at > now + MAX_CLOCK_SKEW_SECS {
        return Err("intent issued_at is in the future".into());
    }
    if intent.expires_at <= now {
        return Err("intent has expired".into());
    }
    if intent.expires_at - intent.issued_at > MAX_INTENT_LIFETIME_SECS
        || intent.expires_at <= intent.issued_at
    {
        return Err("intent lifetime exceeds the maximum".into());
    }
    Ok(())
}

/// Verify intent + approval quorum against signer-local policy.
/// `expected_signing_payload_hash` is the hex digest (ECDSA) or
/// hex SHA-256 of the message (FROST) actually being signed.
pub fn verify_authorization(
    policy: &AuthorizationPolicy,
    intent: &SigningIntent,
    approvals: &[Approval],
    expected_key_id: &str,
    expected_signing_payload_hash: &str,
    now: i64,
) -> SvcResult<String> {
    validate_intent(intent, now)?;
    if intent.key_id != expected_key_id {
        return Err("intent key_id does not match the signing key".into());
    }
    if !intent
        .signing_payload_hash
        .eq_ignore_ascii_case(expected_signing_payload_hash)
    {
        return Err("signing payload does not match the approved intent".into());
    }
    if policy.quorum == 0 || policy.authorities.is_empty() {
        return Err("no approval authorities configured; signing disabled".into());
    }
    if !policy
        .allowed_policy_versions
        .iter()
        .any(|v| v == &intent.policy_version)
    {
        return Err(format!(
            "policy version {} is not accepted by this signer",
            intent.policy_version
        ));
    }
    let bytes = canonical_bytes(intent)?;
    let mut counted: HashSet<&str> = HashSet::new();
    for approval in approvals {
        if !counted.insert(approval.authority_id.as_str()) {
            return Err(format!(
                "duplicate approval from authority {}",
                approval.authority_id
            ));
        }
        let Some(authority) = policy
            .authorities
            .iter()
            .find(|a| a.id == approval.authority_id)
        else {
            return Err(format!(
                "unknown approval authority {}",
                approval.authority_id
            ));
        };
        if authority.revoked {
            return Err(format!("approval authority {} is revoked", authority.id));
        }
        if authority.valid_from.is_some_and(|from| now < from)
            || authority.valid_until.is_some_and(|until| now > until)
        {
            return Err(format!(
                "approval authority {} is outside its validity window",
                authority.id
            ));
        }
        let key_bytes = hex::decode(&authority.public_key_hex)
            .map_err(|_| format!("authority {} public key is not hex", authority.id))?;
        let verifying = frost_ed25519::VerifyingKey::deserialize(&key_bytes)
            .map_err(|_| format!("authority {} public key is invalid", authority.id))?;
        let sig_bytes = hex::decode(&approval.signature_hex)
            .map_err(|_| "approval signature is not hex".to_string())?;
        let signature = frost_ed25519::Signature::deserialize(&sig_bytes)
            .map_err(|_| "approval signature is malformed".to_string())?;
        verifying
            .verify(&bytes, &signature)
            .map_err(|_| format!("approval signature from {} is invalid", authority.id))?;
    }
    if counted.len() < policy.quorum {
        return Err(format!(
            "approval quorum not met: {} of {} required",
            counted.len(),
            policy.quorum
        ));
    }
    intent_hash(intent)
}

/// Current unix time in seconds.
pub fn now_unix() -> i64 {
    std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .map(|d| d.as_secs() as i64)
        .unwrap_or(0)
}

#[cfg(test)]
pub(crate) mod tests {
    use super::*;

    pub(crate) fn test_intent(now: i64) -> SigningIntent {
        SigningIntent {
            version: 1,
            intent_id: "intent-1".into(),
            operation_id: "op-1".into(),
            tenant_id: "org-1".into(),
            project_id: "proj-1".into(),
            wallet_id: "wallet-1".into(),
            key_id: "wallet-1-ecdsa".into(),
            network: "ethereum".into(),
            asset_id: "ethereum:native".into(),
            operation: "withdrawal".into(),
            source_address: "0x1111111111111111111111111111111111111111".into(),
            destination_address: "0x2222222222222222222222222222222222222222".into(),
            amount: "1000000000000000000".into(),
            fee_asset_id: "ethereum:native".into(),
            fee_max_amount: "2100000000000000".into(),
            payload_hash: "aa".repeat(32),
            signing_payload_hash: "bb".repeat(32),
            policy_version: "pol-1".into(),
            nonce_or_sequence: "7".into(),
            issued_at: now - 10,
            expires_at: now + 300,
        }
    }

    pub(crate) fn authority(id: &str, seed: u8) -> (ApprovalAuthority, frost_ed25519::SigningKey) {
        let signing =
            frost_ed25519::SigningKey::deserialize(&[seed; 32]).expect("valid scalar seed");
        let verifying = frost_ed25519::VerifyingKey::from(&signing);
        (
            ApprovalAuthority {
                id: id.into(),
                public_key_hex: hex::encode(verifying.serialize().expect("serialize")),
                revoked: false,
                valid_from: None,
                valid_until: None,
            },
            signing,
        )
    }

    pub(crate) fn approve(
        id: &str,
        signing: &frost_ed25519::SigningKey,
        intent: &SigningIntent,
    ) -> Approval {
        let sig = signing.sign(rand::rngs::OsRng, &canonical_bytes(intent).expect("bytes"));
        Approval {
            authority_id: id.into(),
            signature_hex: hex::encode(sig.serialize().expect("serialize")),
        }
    }

    #[test]
    fn quorum_of_distinct_authorities_verifies() {
        let now = 1_800_000_000;
        let intent = test_intent(now);
        let (a1, s1) = authority("auth-1", 3);
        let (a2, s2) = authority("auth-2", 5);
        let policy = AuthorizationPolicy {
            authorities: vec![a1, a2],
            quorum: 2,
            allowed_policy_versions: vec!["pol-1".into()],
        };
        let approvals = vec![
            approve("auth-1", &s1, &intent),
            approve("auth-2", &s2, &intent),
        ];
        assert!(verify_authorization(
            &policy,
            &intent,
            &approvals,
            "wallet-1-ecdsa",
            &"bb".repeat(32),
            now
        )
        .is_ok());
        // One approval is below quorum; the same authority twice
        // is a duplicate, not a quorum.
        assert!(verify_authorization(
            &policy,
            &intent,
            &approvals[..1],
            "wallet-1-ecdsa",
            &"bb".repeat(32),
            now
        )
        .is_err());
        let dup = vec![approvals[0].clone(), approvals[0].clone()];
        assert!(verify_authorization(
            &policy,
            &intent,
            &dup,
            "wallet-1-ecdsa",
            &"bb".repeat(32),
            now
        )
        .is_err());
    }

    #[test]
    fn tampered_intent_wrong_payload_and_expiry_fail() {
        let now = 1_800_000_000;
        let intent = test_intent(now);
        let (a1, s1) = authority("auth-1", 3);
        let policy = AuthorizationPolicy {
            authorities: vec![a1],
            quorum: 1,
            allowed_policy_versions: vec!["pol-1".into()],
        };
        let approvals = vec![approve("auth-1", &s1, &intent)];
        let mut tampered = intent.clone();
        tampered.destination_address = "0x3333333333333333333333333333333333333333".into();
        assert!(verify_authorization(
            &policy,
            &tampered,
            &approvals,
            "wallet-1-ecdsa",
            &"bb".repeat(32),
            now
        )
        .is_err());
        assert!(verify_authorization(
            &policy,
            &intent,
            &approvals,
            "wallet-1-ecdsa",
            &"cc".repeat(32),
            now
        )
        .is_err());
        assert!(verify_authorization(
            &policy,
            &intent,
            &approvals,
            "wallet-1-ecdsa",
            &"bb".repeat(32),
            now + 301
        )
        .is_err());
        // Unknown network / symbol-only asset / float amount fail.
        let mut bad = intent.clone();
        bad.network = "bitcoin".into();
        assert!(validate_intent(&bad, now).is_err());
        let mut bad = intent.clone();
        bad.asset_id = "USDT".into();
        assert!(validate_intent(&bad, now).is_err());
        let mut bad = intent;
        bad.amount = "1.5".into();
        assert!(validate_intent(&bad, now).is_err());
    }

    #[test]
    fn revoked_and_unconfigured_authorities_fail_closed() {
        let now = 1_800_000_000;
        let intent = test_intent(now);
        let (mut a1, s1) = authority("auth-1", 3);
        a1.revoked = true;
        let policy = AuthorizationPolicy {
            authorities: vec![a1],
            quorum: 1,
            allowed_policy_versions: vec!["pol-1".into()],
        };
        let approvals = vec![approve("auth-1", &s1, &intent)];
        assert!(verify_authorization(
            &policy,
            &intent,
            &approvals,
            "wallet-1-ecdsa",
            &"bb".repeat(32),
            now
        )
        .is_err());
        assert!(verify_authorization(
            &AuthorizationPolicy::default(),
            &intent,
            &approvals,
            "wallet-1-ecdsa",
            &"bb".repeat(32),
            now
        )
        .is_err());
    }
}
