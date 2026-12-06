//! HTTP API.
//!
//! Client surface (`/v1/*`, API token — used by the Django signer
//! client): key creation (DKG across the node set, optionally
//! async), public-key lookup, lifecycle administration (separate
//! admin token), and threshold signing. Signing requires a bound
//! intent plus approval-authority quorum signatures; the API
//! token alone cannot obtain a signature (Phase 14, A01). The
//! node receiving a client request acts as *coordinator*: it
//! starts the session on the participating peers and collects
//! public results. The coordinator never receives key shares.
//!
//! Internal surface (`/internal/*`, cluster token + per-node
//! identity signature — node-to-node only): session start,
//! session status, health, key-state propagation, protocol inbox.

use std::sync::Arc;
use std::time::Duration;

use axum::extract::{DefaultBodyLimit, Path, Query, State};
use axum::http::{HeaderMap, StatusCode, Uri};
use axum::routing::{get, post};
use axum::{Json, Router};
use serde::Deserialize;
use sha2::{Digest, Sha256};

use crate::authorization::{now_unix, verify_authorization, Approval, SigningIntent};
use crate::identity::{
    verify_peer_request, PeerRequest, HEADER_NONCE, HEADER_SENDER, HEADER_SIGNATURE,
    HEADER_TIMESTAMP, MAX_PEER_CLOCK_SKEW_SECS,
};
use crate::node::{Node, OperationStatus, SessionStatus, StartSession};
use crate::transport::InboxEnvelope;
use crate::SvcResult;

/// Maximum HTTP body accepted by any signer endpoint.
pub const MAX_BODY_BYTES: usize = 4 * 1024 * 1024;

type ApiError = (StatusCode, Json<serde_json::Value>);
type ApiResult<T> = Result<T, ApiError>;

/// Build the axum router for a node.
pub fn router(node: Arc<Node>) -> Router {
    Router::new()
        .route("/healthz", get(healthz))
        .route("/v1/keys", post(create_key))
        .route("/v1/keys/{key_id}", get(get_key))
        .route("/v1/keys/{key_id}/sign", post(sign))
        .route("/v1/keys/{key_id}/state", post(set_key_state))
        .route("/v1/operations/{operation_id}", get(get_operation))
        .route("/internal/health", get(internal_health))
        .route("/internal/inbox", post(inbox))
        .route("/internal/sessions/start", post(start_session))
        .route("/internal/sessions/{group}", get(session_status))
        .route(
            "/internal/keys/{key_id}/state",
            post(internal_set_key_state),
        )
        .layer(DefaultBodyLimit::max(MAX_BODY_BYTES))
        .with_state(node)
}

fn token_matches(headers: &HeaderMap, token: &str) -> bool {
    let Some(provided) = headers
        .get("authorization")
        .and_then(|v| v.to_str().ok())
        .and_then(|v| v.strip_prefix("Bearer "))
    else {
        return false;
    };
    // Constant-time comparison over the longer length.
    let mut diff = provided.len() ^ token.len();
    for i in 0..provided.len().max(token.len()) {
        let a = provided.as_bytes().get(i).copied().unwrap_or(0);
        let b = token.as_bytes().get(i).copied().unwrap_or(0);
        diff |= (a ^ b) as usize;
    }
    diff == 0
}

fn fail(status: StatusCode, code: &str, message: impl Into<String>) -> ApiError {
    (
        status,
        Json(serde_json::json!({
            "error": {"code": code, "message": message.into()}
        })),
    )
}

fn unauthorized(what: &str) -> ApiError {
    fail(
        StatusCode::UNAUTHORIZED,
        "unauthorized",
        format!("bad {what} token"),
    )
}

async fn healthz() -> Json<serde_json::Value> {
    Json(serde_json::json!({"status": "ok"}))
}

// ----------------------------------------------------------------
// Client API (coordinator role)
// ----------------------------------------------------------------

/// Request body for key creation.
#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct CreateKey {
    /// Key identifier (also the store name stem).
    pub key_id: String,
    /// "secp256k1" | "ed25519"
    pub curve: String,
    /// Threshold.
    pub t: u16,
}

#[derive(Debug, Deserialize)]
struct CreateKeyQuery {
    #[serde(default, rename = "async")]
    async_: bool,
}

async fn create_key(
    State(node): State<Arc<Node>>,
    headers: HeaderMap,
    Query(query): Query<CreateKeyQuery>,
    Json(body): Json<CreateKey>,
) -> ApiResult<(StatusCode, Json<serde_json::Value>)> {
    if !token_matches(&headers, &node.config.api_token) {
        return Err(unauthorized("API"));
    }
    validate_create(&node, &body)?;
    if let Some(meta) = node
        .local_meta(&body.key_id)
        .map_err(|e| fail(StatusCode::INTERNAL_SERVER_ERROR, "store_error", e))?
    {
        return existing_key_response(&meta, &body);
    }
    if query.async_ {
        let operation_id = uuid::Uuid::new_v4().to_string();
        node.put_operation(
            &operation_id,
            OperationStatus {
                state: "running".into(),
                result: None,
                error: None,
                updated_at: now_unix(),
            },
        )
        .map_err(|e| fail(StatusCode::TOO_MANY_REQUESTS, "operation_registry_full", e))?;
        let node2 = node.clone();
        let op = operation_id.clone();
        let key_id = body.key_id.clone();
        tokio::spawn(async move {
            let status = match coordinate_create_key(&node2, &body).await {
                Ok(meta) => OperationStatus {
                    state: "completed".into(),
                    result: Some(meta),
                    error: None,
                    updated_at: now_unix(),
                },
                Err((_, _, message)) => OperationStatus {
                    state: "failed".into(),
                    result: None,
                    error: Some(message),
                    updated_at: now_unix(),
                },
            };
            let _ = node2.put_operation(&op, status);
        });
        return Ok((
            StatusCode::ACCEPTED,
            Json(serde_json::json!({
                "operation_id": operation_id,
                "key_id": key_id,
                "state": "generating",
            })),
        ));
    }
    match coordinate_create_key(&node, &body).await {
        Ok(meta) => Ok((StatusCode::CREATED, Json(meta))),
        Err((status, code, message)) => Err(fail(status, &code, message)),
    }
}

fn validate_create(node: &Arc<Node>, body: &CreateKey) -> ApiResult<()> {
    crate::store::validate_key_id(&body.key_id)
        .map_err(|e| fail(StatusCode::UNPROCESSABLE_ENTITY, "invalid_key_id", e))?;
    if !matches!(body.curve.as_str(), "secp256k1" | "ed25519") {
        return Err(fail(
            StatusCode::UNPROCESSABLE_ENTITY,
            "unsupported_curve",
            format!("unsupported curve {}", body.curve),
        ));
    }
    if body.t < 2 || body.t > node.config.n {
        return Err(fail(
            StatusCode::UNPROCESSABLE_ENTITY,
            "invalid_threshold",
            format!("threshold must satisfy 2 <= t <= n ({})", node.config.n),
        ));
    }
    Ok(())
}

fn existing_key_response(
    meta: &serde_json::Value,
    body: &CreateKey,
) -> ApiResult<(StatusCode, Json<serde_json::Value>)> {
    let state = meta
        .get("state")
        .and_then(|v| v.as_str())
        .unwrap_or("active");
    let same = meta.get("curve").and_then(|v| v.as_str()) == Some(body.curve.as_str())
        && meta.get("t").and_then(|v| v.as_u64()) == Some(body.t as u64);
    match state {
        "active" if same => Ok((StatusCode::OK, Json(meta.clone()))),
        "active" => Err(fail(
            StatusCode::CONFLICT,
            "key_conflict",
            format!(
                "key {} already exists with different parameters",
                body.key_id
            ),
        )),
        "generating" | "requested" => Err(fail(
            StatusCode::CONFLICT,
            "key_generating",
            format!("key {} is already being generated", body.key_id),
        )),
        "recovery_required" => Err(fail(
            StatusCode::CONFLICT,
            "key_recovery_required",
            format!(
                "key {} needs recovery; refusing to re-create over partial shares",
                body.key_id
            ),
        )),
        other => Err(fail(
            StatusCode::CONFLICT,
            "key_conflict",
            format!("key {} is {other}", body.key_id),
        )),
    }
}

async fn coordinate_create_key(
    node: &Arc<Node>,
    body: &CreateKey,
) -> Result<serde_json::Value, (StatusCode, String, String)> {
    let flow = match body.curve.as_str() {
        "secp256k1" => "ecdsa-keygen",
        "ed25519" => "frost-keygen",
        other => {
            return Err((
                StatusCode::UNPROCESSABLE_ENTITY,
                "unsupported_curve".into(),
                format!("unsupported curve {other}"),
            ))
        }
    };
    let n = node.config.n;
    let group = uuid::Uuid::new_v4().to_string();
    let start = serde_json::json!({
        "flow": flow,
        "group": group,
        "key_id": body.key_id,
        "t": body.t,
    });
    let all: Vec<u16> = (0..n).collect();
    for peer in &all {
        if let Err(e) = node
            .net
            .post_json(*peer, "/internal/sessions/start", &start)
            .await
        {
            mark_recovery_required(node, &body.key_id).await;
            return Err((
                StatusCode::BAD_GATEWAY,
                "provisioning_failed".into(),
                format!("starting DKG on peer {peer} failed: {e}"),
            ));
        }
    }
    // Key creation includes ECDSA aux generation (minutes on first
    // key) — allow a long deadline.
    let statuses = match await_peers(node, &all, &group, 1800).await {
        Ok(statuses) => statuses,
        Err(e) => {
            mark_recovery_required(node, &body.key_id).await;
            return Err((StatusCode::BAD_GATEWAY, "provisioning_failed".into(), e));
        }
    };
    let first = statuses[0].result.clone().ok_or((
        StatusCode::BAD_GATEWAY,
        "provisioning_failed".into(),
        "coordinator peer returned no result".into(),
    ))?;
    let public_key = first.get("public_key").cloned().unwrap_or_default();
    if public_key.as_str().unwrap_or("").is_empty() {
        mark_recovery_required(node, &body.key_id).await;
        return Err((
            StatusCode::BAD_GATEWAY,
            "provisioning_failed".into(),
            "DKG returned an empty group public key".into(),
        ));
    }
    for st in &statuses {
        let pk = st
            .result
            .as_ref()
            .and_then(|r| r.get("public_key").cloned())
            .unwrap_or_default();
        if pk != public_key {
            mark_recovery_required(node, &body.key_id).await;
            return Err((
                StatusCode::BAD_GATEWAY,
                "key_agreement_failed".into(),
                "participant nodes disagree on the group public key".into(),
            ));
        }
    }
    Ok(first)
}

async fn mark_recovery_required(node: &Arc<Node>, key_id: &str) {
    let body = serde_json::json!({"state": "recovery_required"});
    for peer in 0..node.config.n {
        let _ = node
            .net
            .post_json(peer, &format!("/internal/keys/{key_id}/state"), &body)
            .await;
    }
}

async fn get_key(
    State(node): State<Arc<Node>>,
    headers: HeaderMap,
    Path(key_id): Path<String>,
) -> ApiResult<Json<serde_json::Value>> {
    if !token_matches(&headers, &node.config.api_token) {
        return Err(unauthorized("API"));
    }
    match node.local_meta(&key_id) {
        Ok(Some(meta)) => Ok(Json(meta)),
        Ok(None) => Err(fail(
            StatusCode::NOT_FOUND,
            "unknown_key",
            format!("unknown key {key_id}"),
        )),
        Err(e) => Err(fail(StatusCode::INTERNAL_SERVER_ERROR, "store_error", e)),
    }
}

async fn get_operation(
    State(node): State<Arc<Node>>,
    headers: HeaderMap,
    Path(operation_id): Path<String>,
) -> ApiResult<Json<serde_json::Value>> {
    if !token_matches(&headers, &node.config.api_token) {
        return Err(unauthorized("API"));
    }
    match node.operation_status(&operation_id) {
        Some(status) => Ok(Json(
            serde_json::to_value(status).unwrap_or(serde_json::Value::Null),
        )),
        None => Err(fail(
            StatusCode::NOT_FOUND,
            "unknown_operation",
            format!("unknown operation {operation_id}"),
        )),
    }
}

#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
struct SetKeyState {
    state: String,
}

async fn set_key_state(
    State(node): State<Arc<Node>>,
    headers: HeaderMap,
    Path(key_id): Path<String>,
    Json(body): Json<SetKeyState>,
) -> ApiResult<Json<serde_json::Value>> {
    if !token_matches(&headers, &node.config.admin_token) {
        return Err(unauthorized("admin"));
    }
    if !matches!(
        body.state.as_str(),
        "active" | "suspended" | "retired" | "recovery_required"
    ) {
        return Err(fail(
            StatusCode::UNPROCESSABLE_ENTITY,
            "invalid_key_state",
            format!("state {} cannot be set administratively", body.state),
        ));
    }
    let payload = serde_json::json!({"state": body.state});
    let mut last = None;
    for peer in 0..node.config.n {
        match node
            .net
            .post_json(peer, &format!("/internal/keys/{key_id}/state"), &payload)
            .await
        {
            Ok(meta) => last = Some(meta),
            Err(e) => {
                return Err(fail(
                    StatusCode::BAD_GATEWAY,
                    "partial_state_transition",
                    format!("peer {peer} rejected the state transition: {e}"),
                ))
            }
        }
    }
    Ok(Json(last.unwrap_or_default()))
}

/// Request body for signing. A bound intent and approval quorum
/// are mandatory; bare digest/message signing is refused.
#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Sign {
    /// Participating party indices; omitted = health-aware
    /// selection of exactly t healthy parties.
    #[serde(default)]
    pub signers: Option<Vec<u16>>,
    /// ECDSA: 32-byte digest, hex.
    #[serde(default)]
    pub digest_hex: Option<String>,
    /// FROST: message, base64.
    #[serde(default)]
    pub message_b64: Option<String>,
    /// Bound intent approved by the approval authorities.
    pub intent: SigningIntent,
    /// Approval-authority signatures over the intent.
    pub approvals: Vec<Approval>,
}

/// Choose exactly `t` healthy parties, preferring the coordinator
/// itself, then ascending party index. Deterministic given the
/// health set; returns `None` when fewer than t are healthy.
pub fn select_quorum(healthy: &[bool], t: u16, me: u16) -> Option<Vec<u16>> {
    let mut chosen: Vec<u16> = Vec::new();
    if healthy.get(me as usize).copied().unwrap_or(false) {
        chosen.push(me);
    }
    for (i, ok) in healthy.iter().enumerate() {
        if chosen.len() >= t as usize {
            break;
        }
        if *ok && i as u16 != me {
            chosen.push(i as u16);
        }
    }
    if chosen.len() == t as usize {
        Some(chosen)
    } else {
        None
    }
}

async fn sign(
    State(node): State<Arc<Node>>,
    headers: HeaderMap,
    Path(key_id): Path<String>,
    Json(body): Json<Sign>,
) -> ApiResult<Json<serde_json::Value>> {
    if !token_matches(&headers, &node.config.api_token) {
        return Err(unauthorized("API"));
    }
    match coordinate_sign(&node, &key_id, &body).await {
        Ok(result) => Ok(Json(result)),
        Err((status, code, message)) => Err(fail(status, &code, message)),
    }
}

async fn coordinate_sign(
    node: &Arc<Node>,
    key_id: &str,
    body: &Sign,
) -> Result<serde_json::Value, (StatusCode, String, String)> {
    let bad =
        |code: &str, message: String| (StatusCode::UNPROCESSABLE_ENTITY, code.into(), message);
    let meta = node
        .local_meta(key_id)
        .map_err(|e| (StatusCode::INTERNAL_SERVER_ERROR, "store_error".into(), e))?
        .ok_or((
            StatusCode::NOT_FOUND,
            "unknown_key".into(),
            format!("unknown key {key_id}"),
        ))?;
    let state = meta
        .get("state")
        .and_then(|v| v.as_str())
        .unwrap_or("active");
    if state != "active" {
        return Err((
            StatusCode::CONFLICT,
            "key_not_active".into(),
            format!("key {key_id} is {state}; only active keys can sign"),
        ));
    }
    let curve = meta.get("curve").and_then(|v| v.as_str()).unwrap_or("");
    let t = meta.get("t").and_then(|v| v.as_u64()).unwrap_or(0) as u16;
    let (flow, extra, payload_hash) = match curve {
        "secp256k1" => {
            let digest_hex = body
                .digest_hex
                .clone()
                .ok_or_else(|| bad("missing_digest", "digest_hex required".into()))?;
            let digest = hex::decode(&digest_hex)
                .map_err(|_| bad("invalid_digest", "digest_hex is not hex".into()))?;
            if digest.len() != 32 {
                return Err(bad("invalid_digest", "digest must be 32 bytes".into()));
            }
            (
                "ecdsa-sign",
                serde_json::json!({"digest_hex": digest_hex}),
                hex::encode(&digest),
            )
        }
        "ed25519" => {
            let message_b64 = body
                .message_b64
                .clone()
                .ok_or_else(|| bad("missing_message", "message_b64 required".into()))?;
            let message =
                base64::Engine::decode(&base64::engine::general_purpose::STANDARD, &message_b64)
                    .map_err(|_| bad("invalid_message", "message_b64 is not base64".into()))?;
            if message.len() > 1_048_576 {
                return Err(bad(
                    "message_too_large",
                    "signing message exceeds the size bound".into(),
                ));
            }
            (
                "frost-sign",
                serde_json::json!({"message_b64": message_b64}),
                hex::encode(Sha256::digest(&message)),
            )
        }
        other => {
            return Err(bad(
                "unsupported_curve",
                format!("unsupported curve {other}"),
            ))
        }
    };
    // Coordinator-side authorization check before any session
    // starts; each participating signer re-verifies and burns
    // the intent locally.
    verify_authorization(
        &node.config.authorization,
        &body.intent,
        &body.approvals,
        key_id,
        &payload_hash,
        now_unix(),
    )
    .map_err(|e| (StatusCode::FORBIDDEN, "authorization_failed".into(), e))?;

    let signers = match &body.signers {
        Some(signers) => {
            if signers.len() != t as usize {
                return Err(bad(
                    "invalid_signer_set",
                    format!("signer set must contain exactly t={t} parties"),
                ));
            }
            let mut sorted = signers.clone();
            sorted.sort_unstable();
            sorted.dedup();
            if sorted.len() != signers.len() || sorted.iter().any(|&i| i >= node.config.n) {
                return Err(bad(
                    "invalid_signer_set",
                    "signer set has duplicates or out-of-range indices".into(),
                ));
            }
            signers.clone()
        }
        None => {
            let mut healthy = Vec::new();
            for peer in 0..node.config.n {
                let ok = tokio::time::timeout(Duration::from_secs(2), node.net.peer_healthy(peer))
                    .await
                    .unwrap_or(false);
                healthy.push(ok);
            }
            select_quorum(&healthy, t, node.me()).ok_or((
                StatusCode::SERVICE_UNAVAILABLE,
                "quorum_unavailable".into(),
                format!("fewer than t={t} signer parties are healthy"),
            ))?
        }
    };

    let group = uuid::Uuid::new_v4().to_string();
    let mut start = serde_json::json!({
        "flow": flow,
        "group": group,
        "key_id": key_id,
        "signers": signers,
        "intent": body.intent,
        "approvals": body.approvals,
    });
    start
        .as_object_mut()
        .ok_or((
            StatusCode::INTERNAL_SERVER_ERROR,
            "internal".into(),
            "json error".into(),
        ))?
        .extend(extra.as_object().cloned().unwrap_or_default());
    for peer in &signers {
        if let Err(e) = node
            .net
            .post_json(*peer, "/internal/sessions/start", &start)
            .await
        {
            // Some peers may already have burned the intent; the
            // outcome is ambiguous and must not be retried with
            // the same intent.
            return Err((
                StatusCode::BAD_GATEWAY,
                "ambiguous_session".into(),
                format!("starting signing on peer {peer} failed: {e}"),
            ));
        }
    }
    let statuses = await_peers(node, &signers, &group, 600)
        .await
        .map_err(|e| (StatusCode::BAD_GATEWAY, "signing_failed".into(), e))?;
    let result = statuses[0].result.clone().ok_or((
        StatusCode::BAD_GATEWAY,
        "signing_failed".into(),
        "result node returned no signature".into(),
    ))?;
    if curve == "secp256k1" {
        for st in &statuses {
            if st.result != statuses[0].result {
                return Err((
                    StatusCode::BAD_GATEWAY,
                    "signature_disagreement".into(),
                    "signer nodes disagree on the signature".into(),
                ));
            }
        }
    }
    Ok(result)
}

/// Poll peers until all their sessions complete (or one fails).
async fn await_peers(
    node: &Arc<Node>,
    peers: &[u16],
    group: &str,
    timeout_secs: u64,
) -> SvcResult<Vec<SessionStatus>> {
    let deadline = tokio::time::Instant::now() + Duration::from_secs(timeout_secs);
    loop {
        let mut statuses = Vec::new();
        let mut all_done = true;
        for peer in peers {
            let value = node
                .net
                .get_json(*peer, &format!("/internal/sessions/{group}"))
                .await?;
            let st: SessionStatus = serde_json::from_value(value).map_err(crate::err)?;
            if st.state == "failed" {
                return Err(format!(
                    "peer {peer} session failed: {}",
                    st.error.clone().unwrap_or_default()
                ));
            }
            if st.state != "completed" {
                all_done = false;
            }
            statuses.push(st);
        }
        if all_done {
            return Ok(statuses);
        }
        if tokio::time::Instant::now() > deadline {
            return Err(format!("session {group} timed out after {timeout_secs}s"));
        }
        tokio::time::sleep(Duration::from_millis(500)).await;
    }
}

// ----------------------------------------------------------------
// Internal API (node-to-node, identity-signed)
// ----------------------------------------------------------------

fn verify_internal(
    node: &Arc<Node>,
    headers: &HeaderMap,
    method: &str,
    path: &str,
    body: &[u8],
) -> Result<u16, ApiError> {
    if !token_matches(headers, &node.config.cluster_token) {
        return Err(unauthorized("cluster"));
    }
    let get = |name: &str| {
        headers
            .get(name)
            .and_then(|v| v.to_str().ok())
            .map(|v| v.to_string())
    };
    let sender: u16 = get(HEADER_SENDER)
        .and_then(|v| v.parse().ok())
        .ok_or_else(|| {
            fail(
                StatusCode::UNAUTHORIZED,
                "peer_identity_missing",
                "missing peer sender",
            )
        })?;
    let timestamp: i64 = get(HEADER_TIMESTAMP)
        .and_then(|v| v.parse().ok())
        .ok_or_else(|| {
            fail(
                StatusCode::UNAUTHORIZED,
                "peer_identity_missing",
                "missing peer timestamp",
            )
        })?;
    let nonce = get(HEADER_NONCE).ok_or_else(|| {
        fail(
            StatusCode::UNAUTHORIZED,
            "peer_identity_missing",
            "missing peer nonce",
        )
    })?;
    let signature = get(HEADER_SIGNATURE).ok_or_else(|| {
        fail(
            StatusCode::UNAUTHORIZED,
            "peer_identity_missing",
            "missing peer signature",
        )
    })?;
    if (now_unix() - timestamp).abs() > MAX_PEER_CLOCK_SKEW_SECS {
        return Err(fail(
            StatusCode::UNAUTHORIZED,
            "peer_request_stale",
            "peer request timestamp outside the accepted window",
        ));
    }
    let keys = node
        .config
        .peer_public_keys
        .get(sender as usize)
        .cloned()
        .unwrap_or_default();
    verify_peer_request(
        &keys,
        &PeerRequest {
            sender,
            recipient: node.me(),
            method,
            path,
            timestamp,
            nonce: &nonce,
            body,
        },
        &signature,
    )
    .map_err(|e| fail(StatusCode::UNAUTHORIZED, "peer_identity_invalid", e))?;
    node.replay
        .check_and_record(sender, &nonce, now_unix())
        .map_err(|e| fail(StatusCode::UNAUTHORIZED, "peer_request_replay", e))?;
    Ok(sender)
}

async fn internal_health(
    State(node): State<Arc<Node>>,
    headers: HeaderMap,
    uri: Uri,
) -> ApiResult<Json<serde_json::Value>> {
    verify_internal(&node, &headers, "GET", uri.path(), &[])?;
    Ok(Json(
        serde_json::json!({"status": "ok", "party_index": node.me()}),
    ))
}

async fn inbox(
    State(node): State<Arc<Node>>,
    headers: HeaderMap,
    uri: Uri,
    body: axum::body::Bytes,
) -> ApiResult<Json<serde_json::Value>> {
    let sender = verify_internal(&node, &headers, "POST", uri.path(), &body)?;
    let env: InboxEnvelope = serde_json::from_slice(&body).map_err(|e| {
        fail(
            StatusCode::UNPROCESSABLE_ENTITY,
            "invalid_envelope",
            e.to_string(),
        )
    })?;
    if env.from != sender {
        return Err(fail(
            StatusCode::FORBIDDEN,
            "peer_sender_mismatch",
            "envelope sender does not match the signing peer identity",
        ));
    }
    let Some(tx) = node.inboxes.sender(&env.session) else {
        return Err(fail(
            StatusCode::GONE,
            "session_closed_or_full",
            "session inbox is closed or the registry bound is reached",
        ));
    };
    tx.try_send(crate::transport::RawIncoming {
        from: env.from,
        broadcast: env.broadcast,
        msg: env.msg,
    })
    .map_err(|e| match e {
        tokio::sync::mpsc::error::TrySendError::Full(_) => fail(
            StatusCode::TOO_MANY_REQUESTS,
            "inbox_queue_full",
            "session inbox queue bound exceeded",
        ),
        tokio::sync::mpsc::error::TrySendError::Closed(_) => fail(
            StatusCode::GONE,
            "session_closed_or_full",
            "session inbox is closed",
        ),
    })?;
    Ok(Json(serde_json::json!({"ok": true})))
}

async fn start_session(
    State(node): State<Arc<Node>>,
    headers: HeaderMap,
    uri: Uri,
    body: axum::body::Bytes,
) -> ApiResult<(StatusCode, Json<serde_json::Value>)> {
    verify_internal(&node, &headers, "POST", uri.path(), &body)?;
    let req: StartSession = serde_json::from_slice(&body).map_err(|e| {
        fail(
            StatusCode::UNPROCESSABLE_ENTITY,
            "invalid_session",
            e.to_string(),
        )
    })?;
    node.start_session(req).map_err(|e| {
        let status = if e.contains("too many") {
            StatusCode::TOO_MANY_REQUESTS
        } else {
            StatusCode::CONFLICT
        };
        fail(status, "session_conflict", e)
    })?;
    Ok((StatusCode::ACCEPTED, Json(serde_json::json!({"ok": true}))))
}

async fn session_status(
    State(node): State<Arc<Node>>,
    headers: HeaderMap,
    uri: Uri,
    Path(group): Path<String>,
) -> ApiResult<Json<SessionStatus>> {
    verify_internal(&node, &headers, "GET", uri.path(), &[])?;
    match node.session_status(&group) {
        Some(st) => Ok(Json(st)),
        None => Err(fail(
            StatusCode::NOT_FOUND,
            "unknown_session",
            "unknown session",
        )),
    }
}

async fn internal_set_key_state(
    State(node): State<Arc<Node>>,
    headers: HeaderMap,
    uri: Uri,
    Path(key_id): Path<String>,
    body: axum::body::Bytes,
) -> ApiResult<Json<serde_json::Value>> {
    verify_internal(&node, &headers, "POST", uri.path(), &body)?;
    let req: SetKeyState = serde_json::from_slice(&body).map_err(|e| {
        fail(
            StatusCode::UNPROCESSABLE_ENTITY,
            "invalid_key_state",
            e.to_string(),
        )
    })?;
    node.set_key_state(&key_id, &req.state)
        .map(Json)
        .map_err(|e| fail(StatusCode::CONFLICT, "key_state_conflict", e))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn quorum_selection_is_health_aware() {
        assert_eq!(select_quorum(&[true, true, true], 2, 0), Some(vec![0, 1]));
        assert_eq!(select_quorum(&[true, false, true], 2, 0), Some(vec![0, 2]));
        assert_eq!(select_quorum(&[false, true, true], 2, 0), Some(vec![1, 2]));
        assert_eq!(select_quorum(&[true, false, false], 2, 0), None);
    }
}
