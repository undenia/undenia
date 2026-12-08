// SPDX-License-Identifier: Apache-2.0

//! Protection of the sensor's secrets at rest.
//!
//! The sensor has two 32-byte secrets: the Ed25519 seed that signs
//! checkpoints and the key that encrypts the local buffer. SPEC §5 asks for a
//! hardware-backed store. TPMs do not implement Ed25519, so the seed cannot
//! live inside the TPM; instead it is *wrapped* by a key that never leaves
//! the machine, through the [`Protector`] abstraction:
//!
//! - **TPM 2.0** (`windows::keyprov::TpmProtector`): a non-exportable
//!   RSA-2048 machine key created in the Microsoft Platform Crypto Provider
//!   wraps the seed with RSA-OAEP (SHA-256). The blob is useless on another
//!   machine or after a TPM clear.
//! - **DPAPI, machine scope** (`windows::keyprov::DpapiProtector`): fallback
//!   for machines without a TPM. The blob is bound to the machine's DPAPI
//!   secret; any process running on this machine as a user that can read the
//!   file could unprotect it, so the file ACL (SYSTEM only) carries the
//!   protection.
//!
//! In both cases the seed is unwrapped into the service's memory at start
//! (zeroized on drop) and never written in clear. A per-purpose label is
//! bound to the blob (DPAPI entropy, OAEP label) so that the signing key and
//! the buffer key cannot be swapped.
//!
//! The file format is: magic `UNDKEY1\0`, method (1 byte), purpose (1 byte),
//! two reserved zero bytes, blob length (u32 little-endian), blob.

use std::path::Path;

use zeroize::Zeroizing;

use crate::error::{Result, WinError};

/// Magic bytes of a protected key file.
pub const MAGIC: &[u8; 8] = b"UNDKEY1\0";
/// Maximum size of a protected blob.
pub const MAX_BLOB: usize = 16 * 1024;

/// Protection method recorded in the file.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
#[repr(u8)]
pub enum Method {
    /// DPAPI, machine scope.
    Dpapi = 1,
    /// TPM 2.0 through the Platform Crypto Provider.
    Tpm = 2,
    /// In-memory test protector (never used by the service).
    Test = 0xff,
}

impl Method {
    fn from_u8(v: u8) -> Option<Self> {
        match v {
            1 => Some(Self::Dpapi),
            2 => Some(Self::Tpm),
            0xff => Some(Self::Test),
            _ => None,
        }
    }
}

/// What a secret is for.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
#[repr(u8)]
pub enum Purpose {
    /// Checkpoint signing seed.
    Signing = 1,
    /// Local buffer encryption key.
    Journal = 2,
}

impl Purpose {
    /// Label bound to the protected blob.
    pub fn label(self) -> &'static [u8] {
        match self {
            Purpose::Signing => b"undenia/v1/sensor-signing-seed",
            Purpose::Journal => b"undenia/v1/sensor-buffer-key",
        }
    }
}

/// Wraps and unwraps secrets with a key bound to this machine.
pub trait Protector {
    /// Method recorded in the file.
    fn method(&self) -> Method;
    /// Wraps `secret`, binding `label`.
    fn protect(&self, secret: &[u8], label: &[u8]) -> Result<Vec<u8>>;
    /// Unwraps a blob made by [`Protector::protect`] with the same label.
    fn unprotect(&self, blob: &[u8], label: &[u8]) -> Result<Zeroizing<Vec<u8>>>;
}

/// Encodes a protected key file.
pub fn encode(method: Method, purpose: Purpose, blob: &[u8]) -> Result<Vec<u8>> {
    if blob.is_empty() || blob.len() > MAX_BLOB {
        return Err(WinError::KeyStore(
            "protected blob has an invalid size".into(),
        ));
    }
    let mut out = Vec::with_capacity(16 + blob.len());
    out.extend_from_slice(MAGIC);
    out.push(method as u8);
    out.push(purpose as u8);
    out.extend_from_slice(&[0, 0]);
    out.extend_from_slice(&(blob.len() as u32).to_le_bytes());
    out.extend_from_slice(blob);
    Ok(out)
}

/// Decodes a protected key file, checking its purpose.
pub fn decode(file: &[u8], purpose: Purpose) -> Result<(Method, &[u8])> {
    let bad = |m: &str| Err(WinError::KeyStore(m.into()));
    if file.len() < 16 || &file[..8] != MAGIC {
        return bad("not a protected key file");
    }
    let Some(method) = Method::from_u8(file[8]) else {
        return bad("unknown protection method");
    };
    if file[9] != purpose as u8 {
        return bad("key file made for another purpose");
    }
    if file[10] != 0 || file[11] != 0 {
        return bad("reserved bytes are not zero");
    }
    let len = u32::from_le_bytes([file[12], file[13], file[14], file[15]]) as usize;
    if len == 0 || len > MAX_BLOB || file.len() != 16 + len {
        return bad("invalid blob length");
    }
    Ok((method, &file[16..]))
}

/// Generates a fresh 32-byte secret.
pub fn generate() -> Result<Zeroizing<[u8; 32]>> {
    let mut s = Zeroizing::new([0u8; 32]);
    getrandom::fill(s.as_mut_slice())
        .map_err(|e| WinError::KeyStore(format!("random source unavailable: {e}")))?;
    Ok(s)
}

/// Unwraps the secret stored in `file` with one of `protectors` (the one
/// whose method matches the file).
pub fn unwrap(
    file: &[u8],
    purpose: Purpose,
    protectors: &[&dyn Protector],
) -> Result<Zeroizing<[u8; 32]>> {
    let (method, blob) = decode(file, purpose)?;
    let p = protectors
        .iter()
        .find(|p| p.method() == method)
        .ok_or_else(|| {
            WinError::KeyStore(format!(
                "key protected with {method:?}, which is not available on this machine"
            ))
        })?;
    let plain = p.unprotect(blob, purpose.label())?;
    let arr: [u8; 32] = plain
        .as_slice()
        .try_into()
        .map_err(|_| WinError::KeyStore("unwrapped secret is not 32 bytes".into()))?;
    Ok(Zeroizing::new(arr))
}

/// Loads the secret at `path`, or creates it with `create_with` when the
/// file does not exist. `write_new` must create the file exclusively with a
/// restrictive ACL. Returns the secret and whether it was created.
pub fn load_or_create(
    path: &Path,
    purpose: Purpose,
    protectors: &[&dyn Protector],
    create_with: Option<&dyn Protector>,
    write_new: impl FnOnce(&Path, &[u8]) -> Result<()>,
) -> Result<(Zeroizing<[u8; 32]>, bool)> {
    match std::fs::symlink_metadata(path) {
        Ok(m) => {
            if !m.file_type().is_file() || m.len() > (16 + MAX_BLOB) as u64 {
                return Err(WinError::KeyStore(format!(
                    "{} is not a regular key file",
                    path.display()
                )));
            }
            let raw = Zeroizing::new(
                std::fs::read(path)
                    .map_err(|e| WinError::io(format!("reading {}", path.display()), e))?,
            );
            Ok((unwrap(&raw, purpose, protectors)?, false))
        }
        Err(e) if e.kind() == std::io::ErrorKind::NotFound => {
            let p = create_with
                .ok_or_else(|| WinError::KeyStore(format!("{} does not exist", path.display())))?;
            let secret = generate()?;
            let blob = p.protect(secret.as_slice(), purpose.label())?;
            // Check the round trip before relying on the file.
            let back = p.unprotect(&blob, purpose.label())?;
            if back.as_slice() != secret.as_slice() {
                return Err(WinError::KeyStore("protector round trip failed".into()));
            }
            write_new(path, &encode(p.method(), purpose, &blob)?)?;
            Ok((secret, true))
        }
        Err(e) => Err(WinError::io(format!("reading {}", path.display()), e)),
    }
}

/// A reversible protector for tests: XOR with a key derived from the label.
/// Never use it outside tests.
#[cfg(test)]
pub(crate) struct TestProtector(pub u8);

#[cfg(test)]
impl Protector for TestProtector {
    fn method(&self) -> Method {
        Method::Test
    }
    fn protect(&self, secret: &[u8], label: &[u8]) -> Result<Vec<u8>> {
        let mut v: Vec<u8> = label.iter().take(4).copied().collect();
        v.extend(secret.iter().map(|b| b ^ self.0));
        Ok(v)
    }
    fn unprotect(&self, blob: &[u8], label: &[u8]) -> Result<Zeroizing<Vec<u8>>> {
        if blob.len() < 4 || blob[..4] != label[..4.min(label.len())] {
            return Err(WinError::KeyStore("label mismatch".into()));
        }
        Ok(Zeroizing::new(
            blob[4..].iter().map(|b| b ^ self.0).collect(),
        ))
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use proptest::prelude::*;

    fn write(p: &Path, b: &[u8]) -> Result<()> {
        std::fs::write(p, b).map_err(|e| WinError::io("w", e))
    }

    #[test]
    fn create_then_load() {
        let d = std::env::temp_dir().join(format!("undenia-ks-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&d);
        std::fs::create_dir_all(&d).unwrap();
        let p = d.join("sensor.key");
        let t = TestProtector(0x5a);
        let (a, created) = load_or_create(&p, Purpose::Signing, &[&t], Some(&t), write).unwrap();
        assert!(created);
        let (b, created) = load_or_create(&p, Purpose::Signing, &[&t], None, write).unwrap();
        assert!(!created);
        assert_eq!(*a, *b);
        // The clear secret is not in the file.
        let raw = std::fs::read(&p).unwrap();
        assert!(!raw.windows(32).any(|w| w == a.as_slice()));
        // Wrong purpose.
        assert!(load_or_create(&p, Purpose::Journal, &[&t], None, write).is_err());
        // No protector for the method.
        assert!(load_or_create(&p, Purpose::Signing, &[], None, write).is_err());
        // Missing file without creation.
        assert!(load_or_create(&d.join("none"), Purpose::Signing, &[&t], None, write).is_err());
        // A directory is refused.
        assert!(load_or_create(&d, Purpose::Signing, &[&t], None, write).is_err());
        std::fs::remove_dir_all(&d).unwrap();
    }

    #[test]
    fn decode_checks() {
        let f = encode(Method::Dpapi, Purpose::Journal, &[1, 2, 3]).unwrap();
        assert_eq!(
            decode(&f, Purpose::Journal).unwrap(),
            (Method::Dpapi, &[1u8, 2, 3][..])
        );
        assert!(decode(&f, Purpose::Signing).is_err());
        let mut g = f.clone();
        g[0] = b'X';
        assert!(decode(&g, Purpose::Journal).is_err());
        let mut g = f.clone();
        g[8] = 7;
        assert!(decode(&g, Purpose::Journal).is_err());
        let mut g = f.clone();
        g[10] = 1;
        assert!(decode(&g, Purpose::Journal).is_err());
        let mut g = f.clone();
        g.push(0);
        assert!(decode(&g, Purpose::Journal).is_err());
        assert!(encode(Method::Tpm, Purpose::Signing, &[]).is_err());
        assert!(encode(Method::Tpm, Purpose::Signing, &vec![0; MAX_BLOB + 1]).is_err());
        // Wrong secret length after unwrap.
        let t = TestProtector(1);
        let blob = t.protect(&[0; 31], Purpose::Signing.label()).unwrap();
        let f = encode(Method::Test, Purpose::Signing, &blob).unwrap();
        assert!(unwrap(&f, Purpose::Signing, &[&t]).is_err());
    }

    #[test]
    fn secrets_are_random() {
        assert_ne!(*generate().unwrap(), *generate().unwrap());
        assert_ne!(Purpose::Signing.label(), Purpose::Journal.label());
    }

    proptest! {
        #[test]
        fn decode_never_panics(b in proptest::collection::vec(any::<u8>(), 0..64)) {
            let _ = decode(&b, Purpose::Signing);
        }
    }
}
