// SPDX-License-Identifier: Apache-2.0

//! Proof of possession of the sensor signing key at enrolment (§9).
//!
//! When a sensor enrols with a single-use token, it signs, with the Ed25519
//! key that will sign its checkpoints, the 104-byte message
//!
//! ```text
//! "undenia/v1/enroll-proof" || 0x00 || SHA-256(token) || sensor id (16 bytes)
//!     || SHA-256(SubjectPublicKeyInfo DER of the certificate request)
//! ```
//!
//! which binds the signing key to the token, to the sensor id and to the TLS
//! key of the client certificate requested. The service verifies it before
//! consuming the token.

use base64::engine::general_purpose::STANDARD;
use base64::Engine as _;
use sha2::{Digest, Sha256};

use crate::bytes::{PublicKey, SignatureBytes};
use crate::checkpoint::{verify_detached, CheckpointSigner};
use crate::error::{FormatError, Result};
use crate::ids::Uuid7;

/// Domain-separation prefix of the enrolment proof.
pub const ENROLL_PROOF_DOMAIN: &[u8] = b"undenia/v1/enroll-proof";

/// Length of the enrolment proof message.
pub const ENROLL_PROOF_MESSAGE_BYTES: usize = 23 + 1 + 32 + 16 + 32;

/// Largest certificate request accepted, PEM or DER.
pub const MAX_CSR_BYTES: usize = 16 * 1024;

/// The message signed as proof: see the module documentation.
pub fn enroll_proof_message(token: &str, sensor: &Uuid7, csr_spki_sha256: &[u8; 32]) -> Vec<u8> {
    let mut m = Vec::with_capacity(ENROLL_PROOF_MESSAGE_BYTES);
    m.extend_from_slice(ENROLL_PROOF_DOMAIN);
    m.push(0);
    m.extend_from_slice(&Sha256::digest(token.as_bytes()));
    m.extend_from_slice(sensor.as_bytes());
    m.extend_from_slice(csr_spki_sha256);
    m
}

/// Signs the proof with the sensor signing key, and checks the signature.
pub fn sign_enroll_proof<S: CheckpointSigner + ?Sized>(
    signer: &S,
    token: &str,
    sensor: &Uuid7,
    csr_spki_sha256: &[u8; 32],
) -> core::result::Result<SignatureBytes, S::Error> {
    let msg = enroll_proof_message(token, sensor, csr_spki_sha256);
    let sig = signer.sign_message(&msg)?;
    verify_detached(&signer.public_key()?, &msg, &sig)?;
    Ok(sig)
}

/// Verifies a proof (strict Ed25519).
pub fn verify_enroll_proof(
    key: &PublicKey,
    token: &str,
    sensor: &Uuid7,
    csr_spki_sha256: &[u8; 32],
    proof: &SignatureBytes,
) -> Result<()> {
    verify_detached(
        key,
        &enroll_proof_message(token, sensor, csr_spki_sha256),
        proof,
    )
}

/// The DER of the first `CERTIFICATE REQUEST` block of a PEM text.
pub fn csr_pem_to_der(pem: &str) -> Result<Vec<u8>> {
    if pem.len() > MAX_CSR_BYTES {
        return Err(FormatError::field("csr", "too large"));
    }
    const BEGIN: &str = "-----BEGIN CERTIFICATE REQUEST-----";
    const END: &str = "-----END CERTIFICATE REQUEST-----";
    let start = pem
        .find(BEGIN)
        .ok_or(FormatError::field("csr", "no CERTIFICATE REQUEST block"))?
        + BEGIN.len();
    let len = pem[start..]
        .find(END)
        .ok_or(FormatError::field("csr", "unterminated PEM block"))?;
    let b64: String = pem[start..start + len]
        .chars()
        .filter(|c| !c.is_ascii_whitespace())
        .collect();
    STANDARD
        .decode(b64)
        .map_err(|_| FormatError::field("csr", "invalid base64"))
}

/// One DER element: (tag, header length, content length).
fn der_element(b: &[u8]) -> Result<(u8, usize, usize)> {
    let bad = || FormatError::field("csr", "invalid DER");
    let tag = *b.first().ok_or_else(bad)?;
    let first = *b.get(1).ok_or_else(bad)?;
    let (header, len) = if first < 0x80 {
        (2, usize::from(first))
    } else {
        let n = usize::from(first & 0x7f);
        if n == 0 || n > 3 {
            return Err(bad());
        }
        let bytes = b.get(2..2 + n).ok_or_else(bad)?;
        if bytes[0] == 0 {
            return Err(bad()); // not minimal
        }
        let len = bytes.iter().fold(0usize, |a, x| (a << 8) | usize::from(*x));
        if len < 0x80 {
            return Err(bad()); // not minimal
        }
        (2 + n, len)
    };
    if b.len() < header + len {
        return Err(bad());
    }
    Ok((tag, header, len))
}

/// SHA-256 of the `SubjectPublicKeyInfo` DER of a PKCS #10 certificate
/// request, exactly as encoded in the request.
pub fn csr_spki_sha256(csr_der: &[u8]) -> Result<[u8; 32]> {
    if csr_der.len() > MAX_CSR_BYTES {
        return Err(FormatError::field("csr", "too large"));
    }
    let bad = || FormatError::field("csr", "not a PKCS #10 certificate request");
    // CertificationRequest ::= SEQUENCE { certificationRequestInfo, ... }
    let (tag, h, len) = der_element(csr_der)?;
    if tag != 0x30 || h + len != csr_der.len() {
        return Err(bad());
    }
    let body = &csr_der[h..h + len];
    // CertificationRequestInfo ::= SEQUENCE { version INTEGER, subject Name,
    //   subjectPKInfo SubjectPublicKeyInfo, attributes [0] }
    let (tag, h, len) = der_element(body)?;
    if tag != 0x30 {
        return Err(bad());
    }
    let mut info = &body[h..h + len];
    let (tag, h, len) = der_element(info)?; // version
    if tag != 0x02 {
        return Err(bad());
    }
    info = &info[h + len..];
    let (tag, h, len) = der_element(info)?; // subject
    if tag != 0x30 {
        return Err(bad());
    }
    info = &info[h + len..];
    let (tag, h, len) = der_element(info)?; // subjectPKInfo
    if tag != 0x30 {
        return Err(bad());
    }
    Ok(Sha256::digest(&info[..h + len]).into())
}

#[cfg(test)]
mod tests {
    use super::*;
    use ed25519_dalek::SigningKey;

    #[test]
    fn message_layout_and_signature() {
        let sensor = Uuid7::from_parts(1_765_000_000_000, [7; 10]);
        let spki = [9u8; 32];
        let m = enroll_proof_message("und_enr_x", &sensor, &spki);
        assert_eq!(m.len(), ENROLL_PROOF_MESSAGE_BYTES);
        assert!(m.starts_with(b"undenia/v1/enroll-proof\0"));
        assert_eq!(&m[24..56], Sha256::digest(b"und_enr_x").as_slice());
        assert_eq!(&m[56..72], sensor.as_bytes());
        assert_eq!(&m[72..], &spki);
        let k = SigningKey::from_bytes(&[3; 32]);
        let sig = sign_enroll_proof(&k, "und_enr_x", &sensor, &spki).unwrap();
        let pk = PublicKey::from(&k.verifying_key());
        verify_enroll_proof(&pk, "und_enr_x", &sensor, &spki, &sig).unwrap();
        assert!(verify_enroll_proof(&pk, "und_enr_y", &sensor, &spki, &sig).is_err());
        assert!(verify_enroll_proof(&pk, "und_enr_x", &sensor, &[8; 32], &sig).is_err());
    }

    #[test]
    fn der_errors() {
        for bad in [
            &[][..],
            &[0x30],
            &[0x30, 0x81, 0x05, 0, 0, 0, 0, 0],
            &[0x30, 0x02, 0x02, 0x00],
            &[0x31, 0x00],
            &[0x30, 0x84, 1, 0, 0, 0],
        ] {
            assert!(csr_spki_sha256(bad).is_err(), "{bad:?}");
        }
        assert!(csr_pem_to_der("nothing").is_err());
        assert!(csr_pem_to_der(
            "-----BEGIN CERTIFICATE REQUEST-----\n!!\n-----END CERTIFICATE REQUEST-----"
        )
        .is_err());
    }

    /// DER element with a minimal length encoding.
    fn der(tag: u8, content: &[u8]) -> Vec<u8> {
        let mut out = vec![tag];
        let n = content.len();
        if n < 0x80 {
            out.push(n as u8);
        } else if n < 0x100 {
            out.extend([0x81, n as u8]);
        } else {
            out.extend([0x82, (n >> 8) as u8, n as u8]);
        }
        out.extend_from_slice(content);
        out
    }

    /// CertificationRequestInfo with a subject of `subject` content bytes.
    fn cri(subject: usize) -> (Vec<u8>, Vec<u8>) {
        let spki = der(0x30, &[0x5a; 42]);
        let mut content = der(0x02, &[0]);
        content.extend(der(0x30, &vec![0x31; subject]));
        content.extend(&spki);
        (der(0x30, &content), spki)
    }

    /// A certificate request of exactly `total` bytes (long-form lengths),
    /// and its SubjectPublicKeyInfo element.
    fn csr_of_len(total: usize) -> (Vec<u8>, Vec<u8>) {
        // outer header 4 + info header 4 + version 3 + subject header 4 + spki 44.
        let (info, spki) = cri(total - 4 - 4 - 3 - 4 - 44);
        let csr = der(0x30, &info);
        assert_eq!(csr.len(), total);
        (csr, spki)
    }

    fn sha(b: &[u8]) -> [u8; 32] {
        Sha256::digest(b).into()
    }

    #[test]
    fn der_lengths() {
        // Short form, one-byte long form (128 is the smallest), two bytes.
        for subject in [10, 0x80, 0x1234] {
            let (info, spki) = cri(subject);
            let csr = der(0x30, &info);
            assert_eq!(csr_spki_sha256(&csr).unwrap(), sha(&spki), "{subject}");
        }
        // Indefinite length (0x80) is not DER, even when 128 bytes follow.
        let (info, _) = cri(77);
        assert_eq!(info.len(), 0x80);
        let mut csr = vec![0x30, 0x80];
        csr.extend(&info);
        assert!(csr_spki_sha256(&csr).is_err());
        assert!(csr_spki_sha256(&[0x30, 0x80]).is_err());
        // Trailing bytes after the request.
        let (info, _) = cri(10);
        let mut csr = der(0x30, &info);
        csr.push(0);
        assert!(csr_spki_sha256(&csr).is_err());
    }

    #[test]
    fn csr_size_limit() {
        let (csr, spki) = csr_of_len(MAX_CSR_BYTES);
        assert_eq!(csr_spki_sha256(&csr).unwrap(), sha(&spki));
        let (csr, _) = csr_of_len(MAX_CSR_BYTES + 1);
        assert!(csr_spki_sha256(&csr).is_err());

        let (csr, _) = cri(10);
        let csr = der(0x30, &csr);
        let body = STANDARD.encode(&csr);
        let pem = |pad: usize| {
            format!(
                "-----BEGIN CERTIFICATE REQUEST-----\n{body}{}\n-----END CERTIFICATE REQUEST-----",
                " ".repeat(pad)
            )
        };
        let base = pem(0).len();
        assert_eq!(csr_pem_to_der(&pem(MAX_CSR_BYTES - base)).unwrap(), csr);
        assert!(csr_pem_to_der(&pem(MAX_CSR_BYTES - base + 1)).is_err());
    }
}
