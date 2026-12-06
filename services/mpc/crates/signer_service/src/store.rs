//! Encrypted share storage.
//!
//! Every secret artifact (ECDSA key share, FROST key package, ECDSA
//! aux info) is serialized, then encrypted with XChaCha20-Poly1305
//! under this node's own 32-byte store key before it touches disk.
//! Public metadata (curve, threshold, group public key) is stored
//! as plaintext JSON — public keys are not secrets. Files are
//! written atomically (temp file + rename). A wrong key or a
//! tampered file fails AEAD verification and is a hard error:
//! the node refuses to operate on that key (fail closed).

use std::fs;
use std::path::{Path, PathBuf};

use chacha20poly1305::aead::{Aead, KeyInit, Payload};
use chacha20poly1305::{XChaCha20Poly1305, XNonce};
use rand::RngCore;

use crate::{err, SvcResult};

const NONCE_LEN: usize = 24;

/// Validate an externally supplied key id before using it as a
/// file name component (no separators, no traversal).
pub fn validate_key_id(key_id: &str) -> SvcResult<()> {
    if key_id.is_empty()
        || key_id.len() > 128
        || !key_id
            .chars()
            .all(|c| c.is_ascii_alphanumeric() || matches!(c, '-' | '_' | '.'))
        || key_id.contains("..")
    {
        return Err(format!("invalid key_id: {key_id:?}"));
    }
    Ok(())
}

/// One node's encrypted store.
pub struct ShareStore {
    dir: PathBuf,
    cipher: XChaCha20Poly1305,
}

impl ShareStore {
    /// Open (creating if needed) the store directory and load the
    /// encryption key from `key_file` (64 hex chars or 32 raw bytes).
    pub fn open(dir: &Path, key_file: &Path) -> SvcResult<Self> {
        fs::create_dir_all(dir).map_err(err)?;
        let raw = fs::read(key_file)
            .map_err(|e| format!("cannot read store key file {}: {e}", key_file.display()))?;
        let key_bytes: Vec<u8> = if raw.len() == 32 {
            raw.clone()
        } else {
            let text = String::from_utf8_lossy(&raw);
            let text = text.trim();
            if text.len() == 64 {
                hex::decode(text).map_err(|_| "store key file is not valid hex")?
            } else {
                return Err("store key file must contain 32 raw bytes or 64 hex chars".into());
            }
        };
        let cipher = XChaCha20Poly1305::new(key_bytes.as_slice().into());
        Ok(Self {
            dir: dir.to_path_buf(),
            cipher,
        })
    }

    fn enc_path(&self, name: &str) -> PathBuf {
        self.dir.join(format!("{name}.enc"))
    }

    fn meta_path(&self, name: &str) -> PathBuf {
        self.dir.join(format!("{name}.json"))
    }

    /// Encrypt and persist a secret artifact.
    pub fn save_secret(&self, name: &str, plaintext: &[u8]) -> SvcResult<()> {
        let mut nonce = [0u8; NONCE_LEN];
        rand::rngs::OsRng.fill_bytes(&mut nonce);
        let ct = self
            .cipher
            .encrypt(
                XNonce::from_slice(&nonce),
                Payload {
                    msg: plaintext,
                    aad: name.as_bytes(),
                },
            )
            .map_err(|_| "share encryption failed")?;
        let mut blob = Vec::with_capacity(NONCE_LEN + ct.len());
        blob.extend_from_slice(&nonce);
        blob.extend_from_slice(&ct);
        write_atomic(&self.enc_path(name), &blob)
    }

    /// Load and decrypt a secret artifact; `Ok(None)` if absent.
    pub fn load_secret(&self, name: &str) -> SvcResult<Option<Vec<u8>>> {
        let path = self.enc_path(name);
        if !path.exists() {
            return Ok(None);
        }
        let blob = fs::read(&path).map_err(err)?;
        if blob.len() <= NONCE_LEN {
            return Err(format!("corrupt share file for {name}"));
        }
        let (nonce, ct) = blob.split_at(NONCE_LEN);
        let pt = self
            .cipher
            .decrypt(
                XNonce::from_slice(nonce),
                Payload {
                    msg: ct,
                    aad: name.as_bytes(),
                },
            )
            .map_err(|_| {
                format!("share decryption failed for {name} (wrong store key or tampered file)")
            })?;
        Ok(Some(pt))
    }

    /// Persist public metadata (JSON text).
    pub fn save_public(&self, name: &str, json: &str) -> SvcResult<()> {
        write_atomic(&self.meta_path(name), json.as_bytes())
    }

    /// Load public metadata; `Ok(None)` if absent.
    pub fn load_public(&self, name: &str) -> SvcResult<Option<String>> {
        let path = self.meta_path(name);
        if !path.exists() {
            return Ok(None);
        }
        Ok(Some(fs::read_to_string(&path).map_err(err)?))
    }

    /// Whether a secret artifact exists.
    pub fn has_secret(&self, name: &str) -> bool {
        self.enc_path(name).exists()
    }

    /// Delete a public metadata artifact if present.
    pub fn delete_public(&self, name: &str) -> SvcResult<()> {
        let path = self.meta_path(name);
        if path.exists() {
            fs::remove_file(path).map_err(err)?;
        }
        Ok(())
    }

    /// Names of public artifacts with the given prefix.
    pub fn list_public(&self, prefix: &str) -> SvcResult<Vec<String>> {
        let mut out = Vec::new();
        for entry in fs::read_dir(&self.dir).map_err(err)? {
            let entry = entry.map_err(err)?;
            let name = entry.file_name().to_string_lossy().to_string();
            if let Some(stem) = name.strip_suffix(".json") {
                if stem.starts_with(prefix) {
                    out.push(stem.to_string());
                }
            }
        }
        out.sort();
        Ok(out)
    }

    fn artifact_names(&self) -> SvcResult<Vec<String>> {
        let mut out = Vec::new();
        for entry in fs::read_dir(&self.dir).map_err(err)? {
            let entry = entry.map_err(err)?;
            let name = entry.file_name().to_string_lossy().to_string();
            if name.ends_with(".enc") || name.ends_with(".json") {
                out.push(name);
            }
        }
        out.sort();
        Ok(out)
    }

    /// Export an authenticated, encrypted backup bundle of this
    /// node's store (Phase 14 recovery). Artifacts are already
    /// encrypted at rest; the whole bundle is additionally
    /// AEAD-encrypted under a distinct backup key and carries a
    /// SHA-256 manifest. The bundle is still share material in
    /// custody terms: it is produced only by local operator
    /// action (CLI), never through the HTTP API.
    pub fn export_backup(&self, backup_key_file: &Path) -> SvcResult<Vec<u8>> {
        let cipher = backup_cipher(backup_key_file)?;
        let mut artifacts = Vec::new();
        for name in self.artifact_names()? {
            let bytes = fs::read(self.dir.join(&name)).map_err(err)?;
            artifacts.push(serde_json::json!({
                "name": name,
                "sha256": hex::encode(<sha2::Sha256 as sha2::Digest>::digest(&bytes)),
                "size": bytes.len(),
                "data_b64": base64::Engine::encode(
                    &base64::engine::general_purpose::STANDARD, &bytes),
            }));
        }
        let bundle = serde_json::json!({
            "version": 1,
            "created_at": crate::authorization::now_unix(),
            "artifacts": artifacts,
        });
        let plaintext = serde_json::to_vec(&bundle).map_err(err)?;
        let mut nonce = [0u8; NONCE_LEN];
        rand::rngs::OsRng.fill_bytes(&mut nonce);
        let ct = cipher
            .encrypt(
                XNonce::from_slice(&nonce),
                Payload {
                    msg: &plaintext,
                    aad: b"custodium-signer-backup-v1",
                },
            )
            .map_err(|_| "backup encryption failed")?;
        let mut out = nonce.to_vec();
        out.extend_from_slice(&ct);
        Ok(out)
    }

    /// Restore a backup bundle into an EMPTY store, verifying
    /// AEAD and every manifest hash before writing anything.
    /// Refuses a non-empty store so recovery can never silently
    /// overwrite live shares.
    pub fn restore_backup(&self, bundle: &[u8], backup_key_file: &Path) -> SvcResult<usize> {
        if !self.artifact_names()?.is_empty() {
            return Err("restore target store is not empty".into());
        }
        let cipher = backup_cipher(backup_key_file)?;
        if bundle.len() <= NONCE_LEN {
            return Err("backup bundle is corrupt".into());
        }
        let (nonce, ct) = bundle.split_at(NONCE_LEN);
        let plaintext = cipher
            .decrypt(
                XNonce::from_slice(nonce),
                Payload {
                    msg: ct,
                    aad: b"custodium-signer-backup-v1",
                },
            )
            .map_err(|_| "backup decryption failed (wrong backup key or tampered bundle)")?;
        let bundle: serde_json::Value = serde_json::from_slice(&plaintext).map_err(err)?;
        if bundle.get("version").and_then(|v| v.as_u64()) != Some(1) {
            return Err("unsupported backup bundle version".into());
        }
        let artifacts = bundle
            .get("artifacts")
            .and_then(|v| v.as_array())
            .ok_or("backup manifest missing artifacts")?;
        // Verify everything before writing anything.
        let mut verified: Vec<(String, Vec<u8>)> = Vec::new();
        for artifact in artifacts {
            let name = artifact
                .get("name")
                .and_then(|v| v.as_str())
                .ok_or("backup artifact missing name")?;
            if name.contains('/')
                || name.contains("..")
                || !(name.ends_with(".enc") || name.ends_with(".json"))
            {
                return Err(format!("backup artifact name {name} is not allowed"));
            }
            let data = base64::Engine::decode(
                &base64::engine::general_purpose::STANDARD,
                artifact
                    .get("data_b64")
                    .and_then(|v| v.as_str())
                    .ok_or("backup artifact missing data")?,
            )
            .map_err(err)?;
            let digest = hex::encode(<sha2::Sha256 as sha2::Digest>::digest(&data));
            if artifact.get("sha256").and_then(|v| v.as_str()) != Some(digest.as_str())
                || artifact.get("size").and_then(|v| v.as_u64()) != Some(data.len() as u64)
            {
                return Err(format!(
                    "backup artifact {name} fails manifest verification"
                ));
            }
            verified.push((name.to_string(), data));
        }
        let count = verified.len();
        for (name, data) in verified {
            write_atomic(&self.dir.join(name), &data)?;
        }
        Ok(count)
    }
}

fn backup_cipher(key_file: &Path) -> SvcResult<XChaCha20Poly1305> {
    let raw = fs::read(key_file)
        .map_err(|e| format!("cannot read backup key file {}: {e}", key_file.display()))?;
    let key_bytes: Vec<u8> = if raw.len() == 32 {
        raw
    } else {
        let text = String::from_utf8_lossy(&raw);
        let text = text.trim();
        if text.len() == 64 {
            hex::decode(text).map_err(|_| "backup key file is not valid hex")?
        } else {
            return Err("backup key file must contain 32 raw bytes or 64 hex chars".into());
        }
    };
    Ok(XChaCha20Poly1305::new(key_bytes.as_slice().into()))
}

fn write_atomic(path: &Path, bytes: &[u8]) -> SvcResult<()> {
    let tmp = path.with_extension("tmp");
    fs::write(&tmp, bytes).map_err(err)?;
    fs::rename(&tmp, path).map_err(err)?;
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    fn store_in(dir: &Path, key_hex: &str) -> ShareStore {
        let key_file = dir.join("store.key");
        fs::write(&key_file, key_hex).expect("write key");
        ShareStore::open(&dir.join("store"), &key_file).expect("open store")
    }

    fn tempdir() -> PathBuf {
        let d = std::env::temp_dir().join(format!("signer-store-{}", uuid::Uuid::new_v4()));
        fs::create_dir_all(&d).expect("mkdir");
        d
    }

    #[test]
    fn secret_round_trip_and_wrong_key_fails() {
        let dir = tempdir();
        let key_a = "11".repeat(32);
        let store = store_in(&dir, &key_a);
        store
            .save_secret("ecdsa-wallet-1", b"share-bytes")
            .expect("save");
        assert_eq!(
            store.load_secret("ecdsa-wallet-1").expect("load"),
            Some(b"share-bytes".to_vec())
        );
        // A different store key must NOT decrypt the share.
        let other = store_in(&dir, &"22".repeat(32));
        // (different store dir) — reopen the SAME dir with key B:
        let key_file_b = dir.join("store.key");
        let same_dir_wrong_key = ShareStore::open(&dir.join("store"), &key_file_b).expect("open");
        drop(other);
        assert!(same_dir_wrong_key.load_secret("ecdsa-wallet-1").is_err());
        // Tampering with the ciphertext must fail AEAD verification.
        let path = dir.join("store").join("ecdsa-wallet-1.enc");
        let mut blob = fs::read(&path).expect("read");
        let last = blob.len() - 1;
        blob[last] ^= 0x01;
        fs::write(&path, blob).expect("tamper");
        assert!(store.load_secret("ecdsa-wallet-1").is_err());
    }

    #[test]
    fn backup_round_trip_tamper_and_nonempty_refusal() {
        let dir = tempdir();
        let store = store_in(&dir, &"11".repeat(32));
        store
            .save_secret("ecdsa-wallet-1", b"share-bytes")
            .expect("save");
        store
            .save_public("meta-wallet-1", "{\"state\":\"active\"}")
            .expect("meta");
        let backup_key = dir.join("backup.key");
        fs::write(&backup_key, "33".repeat(32)).expect("backup key");
        let bundle = store.export_backup(&backup_key).expect("export");

        let restore_dir = tempdir();
        let restored = store_in(&restore_dir, &"11".repeat(32));
        let count = restored
            .restore_backup(&bundle, &backup_key)
            .expect("restore");
        assert_eq!(count, 2);
        assert_eq!(
            restored.load_secret("ecdsa-wallet-1").expect("load"),
            Some(b"share-bytes".to_vec())
        );
        // Non-empty target refuses; tampered bundle fails AEAD.
        assert!(restored.restore_backup(&bundle, &backup_key).is_err());
        let empty_dir = tempdir();
        let empty = store_in(&empty_dir, &"11".repeat(32));
        let mut tampered = bundle.clone();
        let last = tampered.len() - 1;
        tampered[last] ^= 0x01;
        assert!(empty.restore_backup(&tampered, &backup_key).is_err());
        assert!(empty.artifact_names().expect("names").is_empty());
    }

    #[test]
    fn key_id_validation() {
        assert!(validate_key_id("wallet-abc_1.2").is_ok());
        assert!(validate_key_id("../etc/passwd").is_err());
        assert!(validate_key_id("a/b").is_err());
        assert!(validate_key_id("").is_err());
    }
}
