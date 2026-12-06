//! Custodium signer node binary.
//!
//! Configuration is environment-only (see
//! `config::NodeConfig::from_env`): SIGNER_PARTY_INDEX,
//! SIGNER_PEERS, SIGNER_BIND, SIGNER_STORE_DIR,
//! SIGNER_STORE_KEY_FILE, SIGNER_API_TOKEN, SIGNER_CLUSTER_TOKEN,
//! SIGNER_ADMIN_TOKEN, SIGNER_PEER_IDENTITY_KEY_FILE,
//! SIGNER_PEER_PUBLIC_KEYS, optional
//! SIGNER_APPROVAL_POLICY_FILE (absent = signing disabled),
//! optional SIGNER_ALLOW_INSECURE_LOOPBACK_PEERS (tests only).
//!
//! Local operator subcommands (never HTTP-exposed):
//! `backup <bundle-file> <backup-key-file>`,
//! `restore <bundle-file> <backup-key-file>`,
//! `identity-public-key <identity-key-file>`.
//!
//! The service performs real threshold ceremonies, but it is NOT
//! activated in the Django wiring until the independent
//! cryptographic review passes (docs/mpc/review/); the backend
//! gate is off by default and production signing stays disabled.

use std::path::PathBuf;
use std::sync::Arc;

use custodium_signer_service::identity::PeerIdentity;
use custodium_signer_service::store::ShareStore;
use custodium_signer_service::{api, config::NodeConfig, node::Node};

fn store_from_env() -> Result<ShareStore, String> {
    let dir = std::env::var("SIGNER_STORE_DIR").map_err(|_| "missing env SIGNER_STORE_DIR")?;
    let key_file =
        std::env::var("SIGNER_STORE_KEY_FILE").map_err(|_| "missing env SIGNER_STORE_KEY_FILE")?;
    ShareStore::open(&PathBuf::from(dir), &PathBuf::from(key_file))
}

#[tokio::main]
async fn main() -> Result<(), String> {
    let args: Vec<String> = std::env::args().collect();
    match args.get(1).map(|s| s.as_str()) {
        Some("backup") => {
            let bundle_path = args
                .get(2)
                .ok_or("usage: backup <bundle> <backup-key-file>")?;
            let key_file = args
                .get(3)
                .ok_or("usage: backup <bundle> <backup-key-file>")?;
            let store = store_from_env()?;
            let bundle = store.export_backup(&PathBuf::from(key_file))?;
            std::fs::write(bundle_path, &bundle)
                .map_err(|e| format!("cannot write backup bundle: {e}"))?;
            println!("backup written: {} bytes", bundle.len());
            return Ok(());
        }
        Some("restore") => {
            let bundle_path = args
                .get(2)
                .ok_or("usage: restore <bundle> <backup-key-file>")?;
            let key_file = args
                .get(3)
                .ok_or("usage: restore <bundle> <backup-key-file>")?;
            let store = store_from_env()?;
            let bundle = std::fs::read(bundle_path)
                .map_err(|e| format!("cannot read backup bundle: {e}"))?;
            let count = store.restore_backup(&bundle, &PathBuf::from(key_file))?;
            println!("restored {count} artifacts");
            return Ok(());
        }
        Some("identity-public-key") => {
            let key_file = args.get(2).ok_or("usage: identity-public-key <key-file>")?;
            let identity = PeerIdentity::load(&PathBuf::from(key_file))?;
            println!("{}", identity.public_key_hex());
            return Ok(());
        }
        Some(other) => return Err(format!("unknown subcommand {other}")),
        None => {}
    }
    let config = NodeConfig::from_env()?;
    let bind = config.bind.clone();
    let node: Arc<Node> = Node::new(config)?;
    let listener = tokio::net::TcpListener::bind(&bind)
        .await
        .map_err(|e| format!("bind {bind}: {e}"))?;
    println!(
        "custodium-signer: party {} of {} listening on {}",
        node.config.party_index, node.config.n, bind
    );
    axum::serve(listener, api::router(node))
        .await
        .map_err(|e| format!("serve: {e}"))?;
    Ok(())
}
