// SPDX-License-Identifier: Apache-2.0

//! The sensor's Ed25519 signing key.
//!
//! Checkpoints are signed through the [`CheckpointSigner`] trait so that the
//! key can live outside the process:
//!
//! - [`FileSigner`] (default): a 32-byte seed in a file created by the sensor
//!   with mode 0600, owned by root (or by the sensor user when it is handed
//!   over through systemd `LoadCredential=`). The seed is wiped from memory on
//!   drop.
//! - TPM 2.0 (planned): most TPMs do not implement Ed25519. The planned
//!   design seals the seed to the TPM (`TPM2_Create` with a policy bound to
//!   PCRs 0-7 and the sensor's measured binary) and unseals it only into the
//!   sensor's memory at start; a host with a different boot chain or binary
//!   cannot unseal it. A TPM that supports `TPM_ALG_EDDSA` can sign directly
//!   with a non-exportable key; both fit behind this trait.

use std::path::Path;

use ed25519_dalek::{Signer as _, SigningKey};
use undenia_format::{PublicKey, SignatureBytes};
use zeroize::Zeroizing;

use crate::error::{Result, SensorError};
use crate::secure_file;

/// Something that signs checkpoint messages with the sensor key.
pub trait CheckpointSigner: Send + Sync {
    /// The public key that verifies signatures.
    fn public_key(&self) -> PublicKey;
    /// Signs a message (pure Ed25519, no prehash).
    fn sign(&self, message: &[u8]) -> Result<[u8; 64]>;
}

/// A signer backed by a seed file.
pub struct FileSigner {
    key: SigningKey,
}

impl std::fmt::Debug for FileSigner {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("FileSigner")
            .field("public_key", &self.public_key().to_b64())
            .finish_non_exhaustive()
    }
}

impl FileSigner {
    /// Wraps an in-memory key (tests, or keys unsealed by another store).
    pub fn from_key(key: SigningKey) -> Self {
        Self { key }
    }

    /// Generates a fresh key from the operating system's random source.
    pub fn generate() -> Result<Self> {
        let mut seed = Zeroizing::new([0u8; 32]);
        getrandom::fill(seed.as_mut_slice()).map_err(|e| SensorError::Random(e.to_string()))?;
        Ok(Self {
            key: SigningKey::from_bytes(&seed),
        })
    }

    /// Loads the key from `path`.
    pub fn load(path: &Path) -> Result<Self> {
        let raw = secure_file::read_secret(path)?;
        let seed: Zeroizing<[u8; 32]> = Zeroizing::new(raw.as_slice().try_into().map_err(
            |_| SensorError::InsecureFile {
                path: path.to_owned(),
                reason: "expected a 32-byte Ed25519 seed".into(),
            },
        )?);
        Ok(Self {
            key: SigningKey::from_bytes(&seed),
        })
    }

    /// Creates a new key at `path` (mode 0600). Fails if the file exists.
    pub fn create(path: &Path) -> Result<Self> {
        let s = Self::generate()?;
        secure_file::create_secret(path, s.key.as_bytes())?;
        Ok(s)
    }

    /// Loads the key at `path`, creating it first if it does not exist.
    /// Returns whether it was created.
    pub fn load_or_create(path: &Path) -> Result<(Self, bool)> {
        match std::fs::symlink_metadata(path) {
            Ok(_) => Ok((Self::load(path)?, false)),
            Err(e) if e.kind() == std::io::ErrorKind::NotFound => Ok((Self::create(path)?, true)),
            Err(e) => Err(SensorError::io(format!("reading {}", path.display()), e)),
        }
    }
}

impl CheckpointSigner for FileSigner {
    fn public_key(&self) -> PublicKey {
        PublicKey::from(&self.key.verifying_key())
    }

    fn sign(&self, message: &[u8]) -> Result<[u8; 64]> {
        Ok(self.key.sign(message).to_bytes())
    }
}

// Checkpoints are signed with `undenia_format::Checkpoint::sign_with`, which
// accepts any `undenia_format::CheckpointSigner` and verifies the signature
// before returning the checkpoint. These impls bridge the sensor's signers
// (object-safe, `Send + Sync`, sensor errors) to it.

impl undenia_format::CheckpointSigner for dyn CheckpointSigner {
    type Error = SensorError;

    fn public_key(&self) -> Result<PublicKey> {
        Ok(CheckpointSigner::public_key(self))
    }

    fn sign_message(&self, message: &[u8]) -> Result<SignatureBytes> {
        CheckpointSigner::sign(self, message).map(SignatureBytes)
    }
}

impl undenia_format::CheckpointSigner for FileSigner {
    type Error = SensorError;

    fn public_key(&self) -> Result<PublicKey> {
        Ok(CheckpointSigner::public_key(self))
    }

    fn sign_message(&self, message: &[u8]) -> Result<SignatureBytes> {
        CheckpointSigner::sign(self, message).map(SignatureBytes)
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use undenia_format::{Checkpoint, Hash256, Timestamp, Uuid7};

    #[test]
    fn signer_checkpoint_matches_reference() {
        let key = SigningKey::from_bytes(&[7u8; 32]);
        let s = FileSigner::from_key(key.clone());
        let sensor = Uuid7::from_parts(1, [1; 10]);
        let t = Timestamp::from_unix_nanos(5).unwrap();
        let reference = Checkpoint::sign(sensor, 3, Hash256([9; 32]), t, &key).unwrap();
        let a = Checkpoint::sign_with(sensor, 3, Hash256([9; 32]), t, &s).unwrap();
        assert_eq!(a, reference);
        let d: &dyn CheckpointSigner = &s;
        let b = Checkpoint::sign_with(sensor, 3, Hash256([9; 32]), t, d).unwrap();
        assert_eq!(b, reference);
    }

    /// A signer whose output does not verify never yields a checkpoint.
    #[test]
    fn faulty_signer_is_refused() {
        struct Faulty(FileSigner);
        impl CheckpointSigner for Faulty {
            fn public_key(&self) -> PublicKey {
                CheckpointSigner::public_key(&self.0)
            }
            fn sign(&self, message: &[u8]) -> Result<[u8; 64]> {
                let mut sig = CheckpointSigner::sign(&self.0, message)?;
                sig[10] ^= 1;
                Ok(sig)
            }
        }
        let f = Faulty(FileSigner::from_key(SigningKey::from_bytes(&[7u8; 32])));
        let d: &dyn CheckpointSigner = &f;
        let sensor = Uuid7::from_parts(1, [1; 10]);
        let t = Timestamp::from_unix_nanos(5).unwrap();
        let r = Checkpoint::sign_with(sensor, 3, Hash256([9; 32]), t, d);
        assert!(matches!(r, Err(SensorError::Format(_))), "{r:?}");
    }

    #[test]
    fn create_load() {
        let d = tempfile::tempdir().unwrap();
        let p = d.path().join("sensor.key");
        let (a, created) = FileSigner::load_or_create(&p).unwrap();
        assert!(created);
        let (b, created) = FileSigner::load_or_create(&p).unwrap();
        assert!(!created);
        assert_eq!(a.public_key(), b.public_key());
        assert!(!format!("{a:?}").contains(&format!("{:?}", a.key.as_bytes())));
    }

    #[test]
    fn bad_length_refused() {
        let d = tempfile::tempdir().unwrap();
        let p = d.path().join("sensor.key");
        secure_file::create_secret(&p, b"short").unwrap();
        assert!(FileSigner::load(&p).is_err());
    }
}
