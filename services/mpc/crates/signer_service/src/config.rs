//! Node configuration (environment-driven; no secrets in code).

use std::path::PathBuf;
use std::sync::Arc;

use crate::authorization::AuthorizationPolicy;
use crate::identity::{peer_url_allowed, PeerIdentity};

/// Static configuration of one signer node.
pub struct NodeConfig {
    /// This node's party index, `0..n`.
    pub party_index: u16,
    /// Total number of participant nodes.
    pub n: u16,
    /// Base URLs of ALL nodes (index = party index), including self.
    pub peers: Vec<String>,
    /// Directory holding encrypted shares + public metadata.
    pub store_dir: PathBuf,
    /// File containing the 32-byte share-store encryption key
    /// (64 hex chars or exactly 32 raw bytes). One per node; never
    /// shared between nodes, never the API/cluster token.
    pub store_key_file: PathBuf,
    /// Bearer token for the client API (`/v1/*`) — Django's credential.
    /// It can request ceremonies but cannot authorize signing alone:
    /// signing additionally requires approval-authority signatures
    /// over a bound intent (see `authorization`).
    pub api_token: String,
    /// Bearer token for node-to-node endpoints (`/internal/*`),
    /// retained as a second factor behind per-node identity
    /// signatures (see `identity`).
    pub cluster_token: String,
    /// Bearer token for key-lifecycle administration
    /// (`/v1/keys/{id}/state`). Distinct from the API token so the
    /// Django credential cannot suspend/retire keys.
    pub admin_token: String,
    /// This node's peer identity keypair.
    pub peer_identity: Arc<PeerIdentity>,
    /// Configured peer identity public keys by party index; each
    /// entry lists the current key plus rotation predecessors.
    pub peer_public_keys: Vec<Vec<String>>,
    /// Approval-authority trust roots + quorum for signing.
    /// Default (empty) disables signing fail-closed.
    pub authorization: AuthorizationPolicy,
    /// Allow plain-HTTP loopback peer URLs (local tests only).
    pub allow_insecure_loopback_peers: bool,
    /// HTTP bind address for the standalone binary.
    pub bind: String,
}

impl NodeConfig {
    /// Validate cross-field invariants. Called by `Node::new` so
    /// programmatically built configs get the same checks as
    /// environment-built ones.
    pub fn validate(&self) -> Result<(), String> {
        if self.peers.len() < 2 || self.n as usize != self.peers.len() {
            return Err("peer list must contain at least 2 nodes and match n".into());
        }
        if (self.party_index as usize) >= self.peers.len() {
            return Err("party_index out of range for peers".into());
        }
        for url in &self.peers {
            if !peer_url_allowed(url, self.allow_insecure_loopback_peers) {
                return Err(format!(
                    "peer URL {url} is not HTTPS (plain HTTP is loopback-test-only)"
                ));
            }
        }
        if self.peer_public_keys.len() != self.peers.len()
            || self.peer_public_keys.iter().any(|keys| keys.is_empty())
        {
            return Err("peer identity public keys must be configured for every party".into());
        }
        let own = self.peer_identity.public_key_hex();
        if !self.peer_public_keys[self.party_index as usize]
            .iter()
            .any(|k| k.eq_ignore_ascii_case(&own))
        {
            return Err("configured peer public key does not match this node's identity".into());
        }
        if self.api_token.is_empty() || self.cluster_token.is_empty() || self.admin_token.is_empty()
        {
            return Err("api/cluster/admin tokens must be non-empty".into());
        }
        if self.api_token == self.cluster_token
            || self.api_token == self.admin_token
            || self.cluster_token == self.admin_token
        {
            return Err("api/cluster/admin tokens must be distinct".into());
        }
        if self.authorization.quorum > self.authorization.authorities.len() {
            return Err("approval quorum exceeds configured authorities".into());
        }
        Ok(())
    }

    /// Load configuration from environment variables (binary mode).
    pub fn from_env() -> Result<Self, String> {
        let get = |k: &str| std::env::var(k).map_err(|_| format!("missing env {k}"));
        let peers: Vec<String> = get("SIGNER_PEERS")?
            .split(',')
            .map(|s| s.trim().trim_end_matches('/').to_string())
            .filter(|s| !s.is_empty())
            .collect();
        let party_index: u16 = get("SIGNER_PARTY_INDEX")?
            .parse()
            .map_err(|_| "SIGNER_PARTY_INDEX must be a number")?;
        // SIGNER_PEER_PUBLIC_KEYS="0=hex,hex;1=hex;2=hex"
        // (comma separates rotation predecessors for one party).
        let mut peer_public_keys: Vec<Vec<String>> = vec![Vec::new(); peers.len()];
        for entry in get("SIGNER_PEER_PUBLIC_KEYS")?.split(';') {
            let (idx, keys) = entry
                .split_once('=')
                .ok_or("SIGNER_PEER_PUBLIC_KEYS entries must be index=hex[,hex]")?;
            let idx: usize = idx
                .trim()
                .parse()
                .map_err(|_| "SIGNER_PEER_PUBLIC_KEYS index must be a number")?;
            let slot = peer_public_keys
                .get_mut(idx)
                .ok_or("SIGNER_PEER_PUBLIC_KEYS index out of range")?;
            *slot = keys
                .split(',')
                .map(|k| k.trim().to_string())
                .filter(|k| !k.is_empty())
                .collect();
        }
        let authorization = match std::env::var("SIGNER_APPROVAL_POLICY_FILE") {
            Ok(path) if !path.is_empty() => {
                let text = std::fs::read_to_string(&path)
                    .map_err(|e| format!("cannot read approval policy file {path}: {e}"))?;
                serde_json::from_str(&text)
                    .map_err(|e| format!("approval policy file is invalid: {e}"))?
            }
            _ => AuthorizationPolicy::default(),
        };
        let config = Self {
            party_index,
            n: peers.len() as u16,
            peers,
            store_dir: PathBuf::from(get("SIGNER_STORE_DIR")?),
            store_key_file: PathBuf::from(get("SIGNER_STORE_KEY_FILE")?),
            api_token: get("SIGNER_API_TOKEN")?,
            cluster_token: get("SIGNER_CLUSTER_TOKEN")?,
            admin_token: get("SIGNER_ADMIN_TOKEN")?,
            peer_identity: Arc::new(PeerIdentity::load(&PathBuf::from(get(
                "SIGNER_PEER_IDENTITY_KEY_FILE",
            )?))?),
            peer_public_keys,
            authorization,
            allow_insecure_loopback_peers: matches!(
                std::env::var("SIGNER_ALLOW_INSECURE_LOOPBACK_PEERS")
                    .unwrap_or_default()
                    .as_str(),
                "1" | "true" | "yes"
            ),
            bind: std::env::var("SIGNER_BIND").unwrap_or_else(|_| "127.0.0.1:8401".into()),
        };
        for (name, token) in [
            ("SIGNER_API_TOKEN", &config.api_token),
            ("SIGNER_CLUSTER_TOKEN", &config.cluster_token),
            ("SIGNER_ADMIN_TOKEN", &config.admin_token),
        ] {
            if token.len() < 32 {
                return Err(format!("{name} must be at least 32 characters"));
            }
        }
        config.validate()?;
        Ok(config)
    }
}
