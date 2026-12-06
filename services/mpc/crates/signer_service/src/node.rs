//! Signer node state and session orchestration.

use std::collections::HashMap;
use std::sync::{Arc, Mutex};

use serde::{Deserialize, Serialize};

use sha2::{Digest, Sha256};

use crate::authorization::{now_unix, verify_authorization, Approval, SigningIntent};
use crate::config::NodeConfig;
use crate::identity::ReplayCache;
use crate::store::ShareStore;
use crate::transport::{InboxRegistry, PeerNet};
use crate::SvcResult;

/// Lifecycle state of one session group on this node.
#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct SessionStatus {
    /// "running" | "completed" | "failed"
    pub state: String,
    /// Public result payload on completion (public keys, signatures).
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub result: Option<serde_json::Value>,
    /// Error description on failure.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub error: Option<String>,
    /// Last update, unix seconds (registry pruning).
    #[serde(default)]
    pub updated_at: i64,
}

/// Bound on tracked session groups per node.
pub const MAX_SESSIONS: usize = 256;
/// Bound on concurrently running ceremonies per node.
pub const MAX_CONCURRENT_SESSIONS: usize = 32;
/// Bound on tracked provisioning operations per node.
pub const MAX_OPERATIONS: usize = 256;

/// Request to start a session on a node (sent by the coordinator).
#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct StartSession {
    /// "ecdsa-keygen" | "ecdsa-sign" | "frost-keygen" | "frost-sign"
    pub flow: String,
    /// Session group id; stage session ids derive from it.
    pub group: String,
    /// Key identifier the session operates on.
    pub key_id: String,
    /// Threshold (keygen flows).
    #[serde(default)]
    pub t: Option<u16>,
    /// Participating party indices (signing flows).
    #[serde(default)]
    pub signers: Option<Vec<u16>>,
    /// ECDSA: 32-byte digest to sign, hex (signing flow).
    #[serde(default)]
    pub digest_hex: Option<String>,
    /// FROST: message to sign, base64 (signing flow).
    #[serde(default)]
    pub message_b64: Option<String>,
    /// Bound intent (signing flows; required, verified locally).
    #[serde(default)]
    pub intent: Option<SigningIntent>,
    /// Approval-authority signatures over the intent.
    #[serde(default)]
    pub approvals: Vec<Approval>,
}

/// Async provisioning operation status (coordinator-local).
#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct OperationStatus {
    /// "running" | "completed" | "failed"
    pub state: String,
    /// Public result on completion.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub result: Option<serde_json::Value>,
    /// Error description on failure.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub error: Option<String>,
    /// Last update, unix seconds.
    pub updated_at: i64,
}

/// One signer node.
pub struct Node {
    /// Static configuration.
    pub config: NodeConfig,
    /// Encrypted share store.
    pub store: Arc<ShareStore>,
    /// Peer networking context.
    pub net: PeerNet,
    /// Session inboxes.
    pub inboxes: Arc<InboxRegistry>,
    sessions: Arc<Mutex<HashMap<String, SessionStatus>>>,
    operations: Arc<Mutex<HashMap<String, OperationStatus>>>,
    keygen_lock: Arc<tokio::sync::Mutex<()>>,
    session_slots: Arc<tokio::sync::Semaphore>,
    consumed_lock: Mutex<()>,
    /// Peer-request replay cache (identity nonces).
    pub replay: ReplayCache,
}

impl Node {
    /// Build a node from configuration (opens the share store).
    pub fn new(config: NodeConfig) -> SvcResult<Arc<Self>> {
        config.validate()?;
        let store = ShareStore::open(&config.store_dir, &config.store_key_file)?;
        let client = reqwest::Client::builder()
            .connect_timeout(std::time::Duration::from_secs(5))
            .timeout(std::time::Duration::from_secs(30))
            .build()
            .map_err(crate::err)?;
        let net = PeerNet {
            client,
            peers: config.peers.clone(),
            me: config.party_index,
            cluster_token: config.cluster_token.clone(),
            identity: config.peer_identity.clone(),
        };
        Ok(Arc::new(Self {
            config,
            store: Arc::new(store),
            net,
            inboxes: Arc::new(InboxRegistry::default()),
            sessions: Arc::new(Mutex::new(HashMap::new())),
            operations: Arc::new(Mutex::new(HashMap::new())),
            keygen_lock: Arc::new(tokio::sync::Mutex::new(())),
            session_slots: Arc::new(tokio::sync::Semaphore::new(MAX_CONCURRENT_SESSIONS)),
            consumed_lock: Mutex::new(()),
            replay: ReplayCache::default(),
        }))
    }

    /// This node's party index.
    pub fn me(&self) -> u16 {
        self.config.party_index
    }

    fn prune_sessions(&self) {
        let cutoff = now_unix() - 3600;
        self.sessions
            .lock()
            .expect("lock")
            .retain(|_, st| st.state == "running" || st.updated_at > cutoff);
    }

    /// Register a session group as running. Duplicate group ids
    /// and registry overflow are conflicts (fail closed).
    pub fn begin_session(&self, group: &str) -> SvcResult<()> {
        self.prune_sessions();
        let mut sessions = self.sessions.lock().expect("lock");
        if sessions.contains_key(group) {
            return Err(format!("session {group} already exists"));
        }
        if sessions.len() >= MAX_SESSIONS {
            return Err("session registry is full".into());
        }
        sessions.insert(
            group.to_string(),
            SessionStatus {
                state: "running".into(),
                result: None,
                error: None,
                updated_at: now_unix(),
            },
        );
        Ok(())
    }

    /// Mark a session group as completed with a public result.
    pub fn complete_session(&self, group: &str, result: serde_json::Value) {
        self.sessions.lock().expect("lock").insert(
            group.to_string(),
            SessionStatus {
                state: "completed".into(),
                result: Some(result),
                error: None,
                updated_at: now_unix(),
            },
        );
    }

    /// Mark a session group as failed.
    pub fn fail_session(&self, group: &str, error: String) {
        self.sessions.lock().expect("lock").insert(
            group.to_string(),
            SessionStatus {
                state: "failed".into(),
                result: None,
                error: Some(error),
                updated_at: now_unix(),
            },
        );
    }

    /// Current status of a session group, if known.
    pub fn session_status(&self, group: &str) -> Option<SessionStatus> {
        self.sessions.lock().expect("lock").get(group).cloned()
    }

    /// Record an async provisioning operation (bounded registry).
    pub fn put_operation(&self, id: &str, status: OperationStatus) -> SvcResult<()> {
        let cutoff = now_unix() - 3600;
        let mut operations = self.operations.lock().expect("lock");
        operations.retain(|_, st| st.state == "running" || st.updated_at > cutoff);
        if !operations.contains_key(id) && operations.len() >= MAX_OPERATIONS {
            return Err("operation registry is full".into());
        }
        operations.insert(id.to_string(), status);
        Ok(())
    }

    /// Current status of an async operation, if known.
    pub fn operation_status(&self, id: &str) -> Option<OperationStatus> {
        self.operations.lock().expect("lock").get(id).cloned()
    }

    /// Public metadata for a key, if present.
    pub fn local_meta(&self, key_id: &str) -> SvcResult<Option<serde_json::Value>> {
        match self.store.load_public(&meta_name(key_id))? {
            Some(text) => Ok(Some(serde_json::from_str(&text).map_err(crate::err)?)),
            None => Ok(None),
        }
    }

    /// Lifecycle state of a key (`active` for pre-Phase-14
    /// metadata without a state field).
    pub fn key_state(&self, key_id: &str) -> SvcResult<Option<String>> {
        Ok(self.local_meta(key_id)?.map(|meta| {
            meta.get("state")
                .and_then(|v| v.as_str())
                .unwrap_or("active")
                .to_string()
        }))
    }

    /// Transition a key's lifecycle state, validating the move.
    /// Creates placeholder metadata for `recovery_required` /
    /// `generating` when a partial DKG left no metadata, so the
    /// key can never be silently re-created over partial shares.
    pub fn set_key_state(&self, key_id: &str, state: &str) -> SvcResult<serde_json::Value> {
        crate::store::validate_key_id(key_id)?;
        let mut meta = self.local_meta(key_id)?.unwrap_or_else(|| {
            serde_json::json!({
                "key_id": key_id, "curve": "", "t": 0, "n": self.config.n,
                "public_key": "", "state": "requested",
            })
        });
        let current = meta
            .get("state")
            .and_then(|v| v.as_str())
            .unwrap_or("active")
            .to_string();
        let allowed: &[&str] = match current.as_str() {
            "requested" => &["generating", "recovery_required", "retired"],
            "generating" => &["active", "recovery_required", "retired"],
            "active" => &["suspended", "recovery_required", "retired"],
            "suspended" => &["active", "recovery_required", "retired"],
            "recovery_required" => &["generating", "retired"],
            "retired" => &[],
            _ => &[],
        };
        if current != state && !allowed.contains(&state) {
            return Err(format!(
                "key {key_id} cannot transition from {current} to {state}"
            ));
        }
        meta["state"] = serde_json::Value::String(state.to_string());
        self.store
            .save_public(&meta_name(key_id), &meta.to_string())?;
        Ok(meta)
    }

    /// Burn an intent id in the persisted consumed registry.
    /// Replays — including after a node restart — are refused.
    pub fn burn_intent(&self, intent: &SigningIntent, intent_hash: &str) -> SvcResult<()> {
        let _guard = self.consumed_lock.lock().expect("lock");
        // Prune expired consumed records opportunistically.
        let now = now_unix();
        if let Ok(names) = self.store.list_public("consumed-") {
            for name in names.iter().take(64) {
                if let Ok(Some(text)) = self.store.load_public(name) {
                    let expired = serde_json::from_str::<serde_json::Value>(&text)
                        .ok()
                        .and_then(|v| v.get("expires_at").and_then(|e| e.as_i64()))
                        .is_some_and(|expiry| expiry < now - 3600);
                    if expired {
                        let _ = self.store.delete_public(name);
                    }
                }
            }
        }
        let name = format!(
            "consumed-{}",
            hex::encode(Sha256::digest(intent.intent_id.as_bytes()))
        );
        if self.store.load_public(&name)?.is_some() {
            return Err(format!(
                "intent {} has already been consumed",
                intent.intent_id
            ));
        }
        let record = serde_json::json!({
            "intent_id": intent.intent_id,
            "intent_hash": intent_hash,
            "key_id": intent.key_id,
            "expires_at": intent.expires_at,
            "consumed_at": now,
        });
        self.store.save_public(&name, &record.to_string())
    }

    /// Verify authorization for a signing session and burn the
    /// intent. Every participating signer runs this locally.
    fn authorize_signing(&self, req: &StartSession, signing_payload_hash: &str) -> SvcResult<()> {
        let intent = req
            .intent
            .as_ref()
            .ok_or("signing requires a bound intent and approvals")?;
        match self.key_state(&req.key_id)?.as_deref() {
            Some("active") => {}
            Some(state) => {
                return Err(format!(
                    "key {} is {state}; only active keys can sign",
                    req.key_id
                ))
            }
            None => return Err(format!("unknown key {}", req.key_id)),
        }
        let hash = verify_authorization(
            &self.config.authorization,
            intent,
            &req.approvals,
            &req.key_id,
            signing_payload_hash,
            now_unix(),
        )?;
        self.burn_intent(intent, &hash)
    }

    /// Start a session described by `req` on this node (spawns the
    /// protocol task; returns immediately). Duplicate groups and
    /// admission overflow are refused synchronously.
    pub fn start_session(self: &Arc<Self>, req: StartSession) -> SvcResult<()> {
        self.begin_session(&req.group)?;
        let permit = match self.session_slots.clone().try_acquire_owned() {
            Ok(permit) => permit,
            Err(_) => {
                self.fail_session(&req.group, "too many concurrent sessions".into());
                return Err("too many concurrent sessions".into());
            }
        };
        let node = self.clone();
        tokio::spawn(async move {
            let _permit = permit;
            let timeout_secs = if req.flow.ends_with("keygen") {
                1800
            } else {
                600
            };
            let result = tokio::time::timeout(
                std::time::Duration::from_secs(timeout_secs),
                node.run_session(&req),
            )
            .await
            .unwrap_or_else(|_| Err(format!("session {} timed out", req.group)));
            for stage in ["aux", "keygen", "sign", "dkg"] {
                node.inboxes.close(&format!("{}:{stage}", req.group));
            }
            match result {
                Ok(value) => node.complete_session(&req.group, value),
                Err(e) => node.fail_session(&req.group, e),
            }
        });
        Ok(())
    }

    async fn run_session(self: &Arc<Self>, req: &StartSession) -> SvcResult<serde_json::Value> {
        match req.flow.as_str() {
            "ecdsa-keygen" => {
                let _guard = self.keygen_lock.lock().await;
                self.set_key_state(&req.key_id, "generating")?;
                let out = crate::ecdsa::run_ecdsa_keygen(
                    self,
                    &req.group,
                    &req.key_id,
                    req.t.unwrap_or(0),
                )
                .await;
                if out.is_err() {
                    let _ = self.set_key_state(&req.key_id, "recovery_required");
                }
                out
            }
            "ecdsa-sign" => {
                let signers = req.signers.clone().unwrap_or_default();
                if !signers.contains(&self.me()) {
                    return Ok(serde_json::json!({}));
                }
                let digest_hex = req.digest_hex.clone().unwrap_or_default();
                let digest = hex::decode(&digest_hex).map_err(crate::err)?;
                let digest: [u8; 32] = digest
                    .try_into()
                    .map_err(|_| "digest must be 32 bytes".to_string())?;
                self.authorize_signing(req, &hex::encode(digest))?;
                crate::ecdsa::run_ecdsa_sign(self, &req.group, &req.key_id, &signers, &digest).await
            }
            "frost-keygen" => {
                let _guard = self.keygen_lock.lock().await;
                self.set_key_state(&req.key_id, "generating")?;
                let out = crate::frost::run_frost_keygen(
                    self,
                    &req.group,
                    &req.key_id,
                    req.t.unwrap_or(0),
                )
                .await;
                if out.is_err() {
                    let _ = self.set_key_state(&req.key_id, "recovery_required");
                }
                out
            }
            "frost-sign" => {
                let signers = req.signers.clone().unwrap_or_default();
                if !signers.contains(&self.me()) {
                    return Ok(serde_json::json!({}));
                }
                let message = base64::Engine::decode(
                    &base64::engine::general_purpose::STANDARD,
                    req.message_b64.clone().unwrap_or_default(),
                )
                .map_err(crate::err)?;
                if message.len() > 1_048_576 {
                    return Err("signing message exceeds the size bound".into());
                }
                self.authorize_signing(req, &hex::encode(Sha256::digest(&message)))?;
                let is_aggregator = signers.first() == Some(&self.me());
                crate::frost::run_frost_sign(
                    self,
                    &req.group,
                    &req.key_id,
                    &signers,
                    &message,
                    is_aggregator,
                )
                .await
            }
            other => Err(format!("unknown flow {other}")),
        }
    }
}

/// Store name of the ECDSA share for a key.
pub fn ecdsa_share_name(key_id: &str) -> String {
    format!("ecdsa-{key_id}")
}

/// Store name of the FROST key package for a key.
pub fn frost_share_name(key_id: &str) -> String {
    format!("frost-{key_id}")
}

/// Store name of the FROST public key package for a key.
pub fn frost_pub_name(key_id: &str) -> String {
    format!("frostpub-{key_id}")
}

/// Store name of the public key metadata for a key.
pub fn meta_name(key_id: &str) -> String {
    format!("meta-{key_id}")
}

/// Store name of the reusable ECDSA aux info for this node set.
pub const AUX_NAME: &str = "aux-default";
