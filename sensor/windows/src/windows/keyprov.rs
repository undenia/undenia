// SPDX-License-Identifier: Apache-2.0

//! Key protectors: DPAPI (machine scope) and TPM 2.0 (Platform Crypto
//! Provider). See [`crate::keystore`] for the design.

use std::ptr::{null, null_mut};

use windows_sys::Win32::Security::Cryptography::{
    CryptProtectData, CryptUnprotectData, NCryptCreatePersistedKey, NCryptDecrypt, NCryptEncrypt,
    NCryptFinalizeKey, NCryptFreeObject, NCryptOpenKey, NCryptOpenStorageProvider,
    NCryptSetProperty, BCRYPT_OAEP_PADDING_INFO, BCRYPT_SHA256_ALGORITHM,
    CRYPTPROTECT_LOCAL_MACHINE, CRYPTPROTECT_UI_FORBIDDEN, CRYPT_INTEGER_BLOB,
    MS_PLATFORM_CRYPTO_PROVIDER, NCRYPT_LENGTH_PROPERTY, NCRYPT_MACHINE_KEY_FLAG,
    NCRYPT_PAD_OAEP_FLAG, NCRYPT_RSA_ALGORITHM, NCRYPT_SILENT_FLAG,
};
use zeroize::Zeroizing;

use super::util::{last_error, status, wide, LocalMem};
use crate::config::KeyProtection;
use crate::error::{Result, WinError};
use crate::keystore::{Method, Protector};

/// Name of the persisted TPM wrapping key.
pub const TPM_KEY_NAME: &str = "Undenia Sensor Key Wrapping";
/// `NTE_BAD_KEYSET`: the key does not exist yet.
const NTE_BAD_KEYSET: i32 = 0x8009_0016_u32 as i32;
/// `NTE_EXISTS`: created concurrently.
const NTE_EXISTS: i32 = 0x8009_000F_u32 as i32;

/// DPAPI with the machine scope.
#[derive(Debug, Default)]
pub struct DpapiProtector;

fn blob(data: &[u8]) -> CRYPT_INTEGER_BLOB {
    CRYPT_INTEGER_BLOB {
        cbData: data.len() as u32,
        pbData: data.as_ptr().cast_mut(),
    }
}

impl Protector for DpapiProtector {
    fn method(&self) -> Method {
        Method::Dpapi
    }

    fn protect(&self, secret: &[u8], label: &[u8]) -> Result<Vec<u8>> {
        let input = blob(secret);
        let entropy = blob(label);
        let mut out = CRYPT_INTEGER_BLOB {
            cbData: 0,
            pbData: null_mut(),
        };
        // SAFETY: the input blobs point to live slices that DPAPI only reads;
        // `out` receives a LocalAlloc'd buffer freed below.
        let ok = unsafe {
            CryptProtectData(
                &input,
                null(),
                &entropy,
                null(),
                null(),
                CRYPTPROTECT_LOCAL_MACHINE | CRYPTPROTECT_UI_FORBIDDEN,
                &mut out,
            )
        };
        if ok == 0 {
            return Err(last_error("CryptProtectData"));
        }
        let mem = LocalMem(out.pbData.cast());
        // SAFETY: DPAPI returned `cbData` bytes at `pbData`.
        let v = unsafe { std::slice::from_raw_parts(out.pbData, out.cbData as usize) }.to_vec();
        drop(mem);
        Ok(v)
    }

    fn unprotect(&self, data: &[u8], label: &[u8]) -> Result<Zeroizing<Vec<u8>>> {
        let input = blob(data);
        let entropy = blob(label);
        let mut out = CRYPT_INTEGER_BLOB {
            cbData: 0,
            pbData: null_mut(),
        };
        // SAFETY: as in `protect`.
        let ok = unsafe {
            CryptUnprotectData(
                &input,
                null_mut(),
                &entropy,
                null(),
                null(),
                CRYPTPROTECT_UI_FORBIDDEN,
                &mut out,
            )
        };
        if ok == 0 {
            return Err(last_error("CryptUnprotectData"));
        }
        // SAFETY: DPAPI returned `cbData` bytes at `pbData`; they are copied,
        // then wiped before the buffer is freed.
        let v = unsafe {
            let s = std::slice::from_raw_parts_mut(out.pbData, out.cbData as usize);
            let v = Zeroizing::new(s.to_vec());
            zeroize::Zeroize::zeroize(s);
            v
        };
        drop(LocalMem(out.pbData.cast()));
        Ok(v)
    }
}

/// An NCrypt handle freed on drop.
struct NHandle(usize);

impl Drop for NHandle {
    fn drop(&mut self) {
        if self.0 != 0 {
            // SAFETY: the handle was returned by NCrypt and is freed once.
            unsafe {
                NCryptFreeObject(self.0);
            }
        }
    }
}

/// A non-exportable RSA-2048 machine key in the TPM.
pub struct TpmProtector {
    key: NHandle,
}

impl std::fmt::Debug for TpmProtector {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.write_str("TpmProtector")
    }
}

impl TpmProtector {
    /// Opens the wrapping key, creating it on first use. Fails when the
    /// machine has no usable TPM 2.0.
    pub fn open_or_create() -> Result<Self> {
        let mut prov = NHandle(0);
        // SAFETY: valid out pointer and constant provider name.
        let hr = unsafe { NCryptOpenStorageProvider(&mut prov.0, MS_PLATFORM_CRYPTO_PROVIDER, 0) };
        if hr != 0 {
            return Err(status("NCryptOpenStorageProvider", hr));
        }
        let name = wide(TPM_KEY_NAME);
        let mut key = NHandle(0);
        // SAFETY: valid provider handle, NUL-terminated name, out pointer.
        let hr = unsafe {
            NCryptOpenKey(
                prov.0,
                &mut key.0,
                name.as_ptr(),
                0,
                NCRYPT_MACHINE_KEY_FLAG | NCRYPT_SILENT_FLAG,
            )
        };
        if hr == 0 {
            return Ok(Self { key });
        }
        if hr != NTE_BAD_KEYSET {
            return Err(status("NCryptOpenKey", hr));
        }
        let mut key = NHandle(0);
        // SAFETY: as above. The key is persisted under the machine key store;
        // the export policy is left at its default (not exportable).
        let hr = unsafe {
            NCryptCreatePersistedKey(
                prov.0,
                &mut key.0,
                NCRYPT_RSA_ALGORITHM,
                name.as_ptr(),
                0,
                NCRYPT_MACHINE_KEY_FLAG | NCRYPT_SILENT_FLAG,
            )
        };
        if hr == NTE_EXISTS {
            return Self::open_or_create();
        }
        if hr != 0 {
            return Err(status("NCryptCreatePersistedKey", hr));
        }
        let bits: u32 = 2048;
        // SAFETY: the property value is a live u32 of the stated size.
        let hr = unsafe {
            NCryptSetProperty(
                key.0,
                NCRYPT_LENGTH_PROPERTY,
                (&bits as *const u32).cast(),
                4,
                NCRYPT_SILENT_FLAG,
            )
        };
        if hr != 0 {
            return Err(status("NCryptSetProperty", hr));
        }
        // SAFETY: valid key handle.
        let hr = unsafe { NCryptFinalizeKey(key.0, NCRYPT_SILENT_FLAG) };
        if hr != 0 {
            return Err(status("NCryptFinalizeKey", hr));
        }
        Ok(Self { key })
    }

    fn crypt(&self, encrypt: bool, input: &[u8], label: &[u8]) -> Result<Zeroizing<Vec<u8>>> {
        let mut label = label.to_vec();
        let pad = BCRYPT_OAEP_PADDING_INFO {
            pszAlgId: BCRYPT_SHA256_ALGORITHM,
            pbLabel: label.as_mut_ptr(),
            cbLabel: label.len() as u32,
        };
        let f = if encrypt {
            NCryptEncrypt
        } else {
            NCryptDecrypt
        };
        let mut out = Zeroizing::new(vec![0u8; 512]);
        let mut n = 0u32;
        // SAFETY: input, padding info (and its label) and output buffer are
        // live for the duration of the call; the output size is passed.
        let hr = unsafe {
            f(
                self.key.0,
                input.as_ptr(),
                input.len() as u32,
                (&pad as *const BCRYPT_OAEP_PADDING_INFO).cast(),
                out.as_mut_ptr(),
                out.len() as u32,
                &mut n,
                NCRYPT_PAD_OAEP_FLAG | NCRYPT_SILENT_FLAG,
            )
        };
        if hr != 0 {
            return Err(status(
                if encrypt {
                    "NCryptEncrypt"
                } else {
                    "NCryptDecrypt"
                },
                hr,
            ));
        }
        out.truncate(n as usize);
        Ok(out)
    }
}

impl Protector for TpmProtector {
    fn method(&self) -> Method {
        Method::Tpm
    }

    fn protect(&self, secret: &[u8], label: &[u8]) -> Result<Vec<u8>> {
        Ok(self.crypt(true, secret, label)?.to_vec())
    }

    fn unprotect(&self, blob: &[u8], label: &[u8]) -> Result<Zeroizing<Vec<u8>>> {
        self.crypt(false, blob, label)
    }
}

/// The available protectors and the one used to create new keys.
pub struct Protectors {
    /// TPM, when available.
    pub tpm: Option<TpmProtector>,
    /// DPAPI (always available).
    pub dpapi: DpapiProtector,
    /// Method for new keys.
    pub create: Method,
}

impl std::fmt::Debug for Protectors {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("Protectors")
            .field("tpm", &self.tpm.is_some())
            .field("create", &self.create)
            .finish()
    }
}

impl Protectors {
    /// Selects protectors according to the configuration.
    pub fn select(mode: KeyProtection) -> Result<Self> {
        let tpm = match TpmProtector::open_or_create() {
            Ok(t) => Some(t),
            Err(e) => {
                if mode == KeyProtection::Tpm {
                    return Err(WinError::KeyStore(format!(
                        "TPM 2.0 required but unavailable: {e}"
                    )));
                }
                tracing::warn!(error = %e, "no usable TPM: keys are protected with DPAPI");
                None
            }
        };
        let create = match (mode, &tpm) {
            (KeyProtection::Dpapi, _) => Method::Dpapi,
            (_, Some(_)) => Method::Tpm,
            (_, None) => Method::Dpapi,
        };
        Ok(Self {
            tpm,
            dpapi: DpapiProtector,
            create,
        })
    }

    /// Protectors able to read existing files.
    pub fn all(&self) -> Vec<&dyn Protector> {
        let mut v: Vec<&dyn Protector> = vec![&self.dpapi];
        if let Some(t) = &self.tpm {
            v.push(t);
        }
        v
    }

    /// Protector for new files.
    pub fn creator(&self) -> &dyn Protector {
        match (&self.tpm, self.create) {
            (Some(t), Method::Tpm) => t,
            _ => &self.dpapi,
        }
    }
}
