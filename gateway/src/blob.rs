// SPDX-License-Identifier: Apache-2.0

//! Encrypted body store. Bodies are never placed inline in events: events
//! carry their SHA-256 and the body is stored here, encrypted with
//! AES-256-GCM and addressed by that hash. Deleting a blob (GDPR erasure)
//! leaves the chain intact.
//!
//! File layout: `<dir>/<hh>/<hash-hex>`, content `UGB1 || nonce(12) ||
//! ciphertext`, with the hash as associated data.

use std::io::Write;
use std::path::{Path, PathBuf};

use aes_gcm::aead::{Aead, KeyInit, Payload};
use aes_gcm::{Aes256Gcm, Nonce};
use sha2::{Digest, Sha256};
use zeroize::Zeroizing;

use crate::error::RecordError;

const MAGIC: &[u8; 4] = b"UGB1";
const AAD_PREFIX: &[u8] = b"undenia/gateway/blob/v1\0";

/// Encrypted, content-addressed body store.
pub struct BlobStore {
    dir: PathBuf,
    cipher: Aes256Gcm,
}

impl std::fmt::Debug for BlobStore {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("BlobStore").field("dir", &self.dir).finish()
    }
}

impl BlobStore {
    /// Opens (and creates) a store in `dir`.
    pub fn open(dir: &Path, key: &Zeroizing<[u8; 32]>) -> Result<Self, RecordError> {
        create_private_dir(dir)?;
        let cipher = Aes256Gcm::new_from_slice(&key[..]).map_err(|_| RecordError::Crypto)?;
        Ok(Self {
            dir: dir.to_path_buf(),
            cipher,
        })
    }

    fn path_for(&self, hash: &[u8; 32]) -> PathBuf {
        let hex = hex(hash);
        self.dir.join(&hex[..2]).join(hex)
    }

    /// Stores `body` and returns its SHA-256. Idempotent.
    pub fn put(&self, body: &[u8]) -> Result<[u8; 32], RecordError> {
        let hash: [u8; 32] = Sha256::digest(body).into();
        let path = self.path_for(&hash);
        if path.exists() {
            return Ok(hash);
        }
        let nonce_bytes = crate::secret::random_bytes::<12>()?;
        let aad = [AAD_PREFIX, &hash[..]].concat();
        let ct = self
            .cipher
            .encrypt(
                &Nonce::from(nonce_bytes),
                Payload {
                    msg: body,
                    aad: &aad,
                },
            )
            .map_err(|_| RecordError::Crypto)?;
        if let Some(parent) = path.parent() {
            create_private_dir(parent)?;
        }
        let tmp = path.with_extension(format!("tmp{}", hex(&crate::secret::random_bytes::<4>()?)));
        {
            let mut f = private_file(&tmp)?;
            f.write_all(MAGIC)?;
            f.write_all(&nonce_bytes)?;
            f.write_all(&ct)?;
            f.sync_all()?;
        }
        std::fs::rename(&tmp, &path)?;
        Ok(hash)
    }

    /// Reads and decrypts a body; checks its hash.
    pub fn get(&self, hash: &[u8; 32]) -> Result<Option<Vec<u8>>, RecordError> {
        let path = self.path_for(hash);
        let data = match std::fs::read(&path) {
            Ok(d) => d,
            Err(e) if e.kind() == std::io::ErrorKind::NotFound => return Ok(None),
            Err(e) => return Err(e.into()),
        };
        if data.len() < 16 || &data[..4] != MAGIC {
            return Err(RecordError::Crypto);
        }
        let aad = [AAD_PREFIX, &hash[..]].concat();
        let nonce = Nonce::try_from(&data[4..16]).map_err(|_| RecordError::Crypto)?;
        let pt = self
            .cipher
            .decrypt(
                &nonce,
                Payload {
                    msg: &data[16..],
                    aad: &aad,
                },
            )
            .map_err(|_| RecordError::Crypto)?;
        let check: [u8; 32] = Sha256::digest(&pt).into();
        if &check != hash {
            return Err(RecordError::Crypto);
        }
        Ok(Some(pt))
    }
}

/// Lowercase hex.
pub fn hex(b: &[u8]) -> String {
    const H: &[u8; 16] = b"0123456789abcdef";
    let mut s = String::with_capacity(b.len() * 2);
    for x in b {
        s.push(char::from(H[usize::from(x >> 4)]));
        s.push(char::from(H[usize::from(x & 15)]));
    }
    s
}

/// Creates a directory readable only by the owner.
pub fn create_private_dir(dir: &Path) -> std::io::Result<()> {
    let mut b = std::fs::DirBuilder::new();
    b.recursive(true);
    #[cfg(unix)]
    {
        use std::os::unix::fs::DirBuilderExt;
        b.mode(0o700);
    }
    b.create(dir)
}

/// Creates a new file readable only by the owner.
pub fn private_file(path: &Path) -> std::io::Result<std::fs::File> {
    let mut o = std::fs::OpenOptions::new();
    o.write(true).create_new(true);
    #[cfg(unix)]
    {
        use std::os::unix::fs::OpenOptionsExt;
        o.mode(0o600);
    }
    o.open(path)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn round_trip_and_tamper() {
        let dir = tempfile::tempdir().unwrap();
        let store = BlobStore::open(dir.path(), &Zeroizing::new([9u8; 32])).unwrap();
        let h = store.put(b"hello prompt").unwrap();
        assert_eq!(store.put(b"hello prompt").unwrap(), h);
        assert_eq!(store.get(&h).unwrap().unwrap(), b"hello prompt");
        assert!(store.get(&[0u8; 32]).unwrap().is_none());

        // Ciphertext does not contain the plaintext.
        let path = store.path_for(&h);
        let raw = std::fs::read(&path).unwrap();
        assert!(!raw.windows(5).any(|w| w == b"hello"));

        // A wrong key cannot read it.
        let other = BlobStore::open(dir.path(), &Zeroizing::new([8u8; 32])).unwrap();
        assert!(other.get(&h).is_err());

        // Tampering is detected.
        let mut raw = raw;
        let last = raw.len() - 1;
        raw[last] ^= 1;
        std::fs::write(&path, raw).unwrap();
        assert!(store.get(&h).is_err());
    }
}
