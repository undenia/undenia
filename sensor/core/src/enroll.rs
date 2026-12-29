// SPDX-License-Identifier: Apache-2.0

//! Enrolment: obtains the sensor's mutual TLS client certificate with a
//! single-use token (SPEC §9).
//!
//! 1. A TLS key (ECDSA P-256) is generated on the host and a certificate
//!    request (CSR) is built for it.
//! 2. The sensor signs, with its checkpoint signing key, the proof that binds
//!    that key to the token, the sensor id and the CSR's public key
//!    ([`undenia_format::enroll_proof_message`]).
//! 3. `POST <url>/v1/enroll` over HTTPS (TLS 1.3) returns the client
//!    certificate and the CA to pin, which are written next to the new key in
//!    the TLS directory (key mode 0600).
//!
//! The token is never logged, never stored and never passed on a command
//! line; the TLS private key never leaves the host.

use std::path::{Path, PathBuf};
use std::time::Duration;

use serde_json::{json, Value};
use undenia_format::{csr_pem_to_der, csr_spki_sha256, sign_enroll_proof, Uuid7};
use zeroize::Zeroizing;

use crate::error::{Result, SensorError};
use crate::keys::CheckpointSigner;
use crate::secure_file;

/// Longest token accepted.
pub const MAX_TOKEN_BYTES: usize = 1024;
/// Longest response body read.
pub const MAX_RESPONSE_BYTES: usize = 256 * 1024;

/// Request format of the enrolment service.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum EnrollApi {
    /// The Undenia platform: `signing_key` and `proof`.
    Platform,
    /// The self-hosted community server: `public_key`, no proof.
    Community,
}

/// What to enrol and where.
#[derive(Clone, Debug)]
pub struct EnrollRequest {
    /// Service base URL (`https://…`), or the full `…/v1/enroll` URL.
    pub url: String,
    /// Request format.
    pub api: EnrollApi,
    /// CA bundle (PEM) to verify the service; system roots when absent.
    pub ca_file: Option<PathBuf>,
    /// Directory where `client.key`, `client.crt` and `ca.crt` are written.
    pub tls_dir: PathBuf,
    /// Replace an existing client key and certificate (re-enrolment).
    pub force: bool,
    /// Host name sent to the service.
    pub host: String,
    /// Operating system label (`linux`, `kubernetes`, `docker`, …).
    pub os: String,
    /// Request timeout.
    pub timeout: Duration,
}

/// Files written by a successful enrolment.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Enrolled {
    /// Client private key (PEM, mode 0600).
    pub key_file: PathBuf,
    /// Client certificate (PEM).
    pub cert_file: PathBuf,
    /// CA to pin for ingestion (PEM), when the platform returned it (the
    /// community server's server CA is configured separately).
    pub ca_file: Option<PathBuf>,
}

/// File names in the TLS directory (the Helm chart's defaults).
pub const KEY_FILE: &str = "client.key";
/// Client certificate file name.
pub const CERT_FILE: &str = "client.crt";
/// CA file name.
pub const CA_FILE: &str = "ca.crt";

/// Reads a token from a file, or standard input for `-`, bounded, trimmed.
pub fn read_token(path: &Path) -> Result<Zeroizing<String>> {
    use std::io::Read as _;
    let mut buf = Zeroizing::new(Vec::new());
    let limit = (MAX_TOKEN_BYTES + 2) as u64;
    if path.as_os_str() == "-" {
        std::io::stdin()
            .lock()
            .take(limit)
            .read_to_end(&mut buf)
            .map_err(|e| SensorError::io("reading the token from standard input", e))?;
    } else {
        std::fs::File::open(path)
            .and_then(|f| f.take(limit).read_to_end(&mut buf))
            .map_err(|e| SensorError::io(format!("reading {}", path.display()), e))?;
    }
    let text = std::str::from_utf8(&buf)
        .map_err(|_| SensorError::Config("the enrolment token is not UTF-8".into()))?
        .trim();
    if text.is_empty() || text.len() > MAX_TOKEN_BYTES || text.chars().any(char::is_control) {
        return Err(SensorError::Config(
            "the enrolment token is empty, too long or contains control characters".into(),
        ));
    }
    Ok(Zeroizing::new(text.to_owned()))
}

/// A TLS key and its certificate request.
pub struct Csr {
    /// PKCS #8 private key, PEM.
    pub key_pem: Zeroizing<String>,
    /// Certificate request, PEM.
    pub csr_pem: String,
    /// SHA-256 of the request's SubjectPublicKeyInfo DER.
    pub spki_sha256: [u8; 32],
}

/// Generates an ECDSA P-256 key and a CSR whose subject is the sensor id.
pub fn new_csr(sensor: &Uuid7) -> Result<Csr> {
    let crypto = |e: rcgen::Error| SensorError::Crypto(format!("certificate request: {e}"));
    let key = rcgen::KeyPair::generate_for(&rcgen::PKCS_ECDSA_P256_SHA256).map_err(crypto)?;
    let mut params = rcgen::CertificateParams::new(Vec::<String>::new()).map_err(crypto)?;
    params
        .distinguished_name
        .push(rcgen::DnType::CommonName, sensor.to_string());
    let csr_pem = params
        .serialize_request(&key)
        .map_err(crypto)?
        .pem()
        .map_err(crypto)?;
    let spki_sha256 = csr_spki_sha256(&csr_pem_to_der(&csr_pem)?)?;
    Ok(Csr {
        key_pem: Zeroizing::new(key.serialize_pem()),
        csr_pem,
        spki_sha256,
    })
}

/// The request body.
pub fn request_body(
    api: EnrollApi,
    token: &str,
    sensor: &Uuid7,
    signer: &(dyn CheckpointSigner + 'static),
    csr: &Csr,
    host: &str,
    os: &str,
) -> Result<Value> {
    let signing_key = signer.public_key().to_b64();
    Ok(match api {
        EnrollApi::Platform => {
            let proof = sign_enroll_proof(signer, token, sensor, &csr.spki_sha256)?;
            json!({
                "token": token,
                "csr_pem": csr.csr_pem,
                "signing_key": signing_key,
                "sensor_id": sensor.to_string(),
                "proof": proof.to_b64(),
                "host": host,
                "os": os,
                "key_storage": "software",
            })
        }
        EnrollApi::Community => json!({
            "token": token,
            "sensor_id": sensor.to_string(),
            "name": host,
            "public_key": signing_key,
            "csr_pem": csr.csr_pem,
        }),
    })
}

fn enroll_url(base: &str) -> Result<reqwest::Url> {
    let url = reqwest::Url::parse(base.trim_end_matches('/'))
        .map_err(|e| SensorError::Config(format!("enrolment URL: {e}")))?;
    let loopback = matches!(
        url.host_str(),
        Some("127.0.0.1" | "[::1]" | "::1" | "localhost")
    );
    if url.scheme() != "https" && !(url.scheme() == "http" && loopback) {
        return Err(SensorError::Config(
            "the enrolment URL must use https:// (http:// only on loopback)".into(),
        ));
    }
    if !url.username().is_empty() || url.password().is_some() || url.query().is_some() {
        return Err(SensorError::Config(
            "the enrolment URL must not carry credentials or a query".into(),
        ));
    }
    if url.path().ends_with("/v1/enroll") {
        return Ok(url);
    }
    let mut url = url;
    let path = format!("{}/v1/enroll", url.path().trim_end_matches('/'));
    url.set_path(&path);
    Ok(url)
}

fn pem_certificates(field: &str, v: Option<&Value>) -> Result<Option<String>> {
    match v {
        None | Some(Value::Null) => Ok(None),
        Some(Value::String(s))
            if s.len() <= 64 * 1024
                && s.trim_start().starts_with("-----BEGIN CERTIFICATE-----")
                && !s.contains("PRIVATE KEY") =>
        {
            Ok(Some(s.clone()))
        }
        Some(_) => Err(SensorError::Transport(format!(
            "the enrolment response has an invalid {field}"
        ))),
    }
}

/// Reads `(certificate, ca)` from a response body.
pub fn parse_response(api: EnrollApi, body: &[u8]) -> Result<(String, Option<String>)> {
    let v: Value = serde_json::from_slice(body)
        .map_err(|_| SensorError::Transport("the enrolment response is not JSON".into()))?;
    let (cert, ca) = match api {
        EnrollApi::Platform => ("certificate_pem", "ca_pem"),
        EnrollApi::Community => ("client_cert_pem", "client_ca_pem"),
    };
    let cert = pem_certificates(cert, v.get(cert))?.ok_or_else(|| {
        SensorError::Transport(
            "the service returned no client certificate (is mutual TLS enabled on it?)".into(),
        )
    })?;
    let ca = pem_certificates(ca, v.get(ca))?;
    // The community server returns the CA that issues client certificates,
    // not the one of its server certificate: never offer it for pinning.
    Ok((cert, ca.filter(|_| api == EnrollApi::Platform)))
}

/// Enrols the sensor and writes its TLS material. See the module docs.
pub async fn enroll(
    req: &EnrollRequest,
    token: &str,
    sensor: &Uuid7,
    signer: &(dyn CheckpointSigner + 'static),
) -> Result<Enrolled> {
    let url = enroll_url(&req.url)?;
    let files = Enrolled {
        key_file: req.tls_dir.join(KEY_FILE),
        cert_file: req.tls_dir.join(CERT_FILE),
        ca_file: Some(req.tls_dir.join(CA_FILE)),
    };
    if !req.force && (files.key_file.exists() || files.cert_file.exists()) {
        return Err(SensorError::Config(format!(
            "{} already holds a client key or certificate; use --force to re-enrol",
            req.tls_dir.display()
        )));
    }
    let csr = new_csr(sensor)?;
    let body = request_body(req.api, token, sensor, signer, &csr, &req.host, &req.os)?;

    let mut client = reqwest::Client::builder()
        .min_tls_version(reqwest::tls::Version::TLS_1_3)
        .https_only(url.scheme() == "https")
        .redirect(reqwest::redirect::Policy::none())
        .timeout(req.timeout)
        .user_agent(concat!("undenia-sensor/", env!("CARGO_PKG_VERSION")));
    if let Some(ca) = &req.ca_file {
        let pem = std::fs::read(ca)
            .map_err(|e| SensorError::io(format!("reading {}", ca.display()), e))?;
        let certs = reqwest::Certificate::from_pem_bundle(&pem)
            .map_err(|e| SensorError::Config(format!("{}: {e}", ca.display())))?;
        client = client.tls_built_in_root_certs(false);
        for c in certs {
            client = client.add_root_certificate(c);
        }
    }
    let client = client
        .build()
        .map_err(|e| SensorError::Transport(format!("HTTP client: {e}")))?;
    let mut resp = client
        .post(url)
        .header("content-type", "application/json")
        .body(body.to_string())
        .send()
        .await
        .map_err(|e| SensorError::Transport(format!("enrolment request: {}", e.without_url())))?;
    let status = resp.status();
    let mut buf = Vec::new();
    while let Some(chunk) = resp
        .chunk()
        .await
        .map_err(|e| SensorError::Transport(format!("enrolment response: {}", e.without_url())))?
    {
        if buf.len() + chunk.len() > MAX_RESPONSE_BYTES {
            return Err(SensorError::Transport(
                "the enrolment response is too large".into(),
            ));
        }
        buf.extend_from_slice(&chunk);
    }
    if !status.is_success() {
        // Problem details are short; never echo the request.
        let detail: String = String::from_utf8_lossy(&buf)
            .chars()
            .filter(|c| !c.is_control())
            .take(300)
            .collect();
        return Err(SensorError::Transport(format!(
            "enrolment refused ({status}): {detail}"
        )));
    }
    let (cert, ca) = parse_response(req.api, &buf)?;

    secure_file::ensure_private_dir(&req.tls_dir)?;
    secure_file::write_atomic(&files.key_file, csr.key_pem.as_bytes(), 0o600)?;
    secure_file::write_atomic(&files.cert_file, cert.as_bytes(), 0o644)?;
    let ca_file = match ca {
        Some(ca) => {
            let p = req.tls_dir.join(CA_FILE);
            secure_file::write_atomic(&p, ca.as_bytes(), 0o644)?;
            Some(p)
        }
        None => None,
    };
    Ok(Enrolled { ca_file, ..files })
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::keys::FileSigner;
    use ed25519_dalek::SigningKey;
    use undenia_format::{verify_enroll_proof, PublicKey, SignatureBytes};

    fn sensor() -> Uuid7 {
        Uuid7::from_parts(1_765_000_000_000, [7; 10])
    }

    #[test]
    fn csr_spki_matches_the_generated_key() {
        let csr = new_csr(&sensor()).unwrap();
        assert!(csr
            .csr_pem
            .starts_with("-----BEGIN CERTIFICATE REQUEST-----"));
        assert!(csr.key_pem.contains("PRIVATE KEY"));
        // The public key that rcgen puts in the CSR is the one we hash.
        let key = rcgen::KeyPair::from_pem(&csr.key_pem).unwrap();
        use rcgen::PublicKeyData as _;
        use sha2::Digest as _;
        let spki: [u8; 32] = sha2::Sha256::digest(key.subject_public_key_info()).into();
        assert_eq!(spki, csr.spki_sha256);
    }

    #[test]
    fn platform_body_carries_a_valid_proof() {
        let signer = FileSigner::from_key(SigningKey::from_bytes(&[3; 32]));
        let csr = new_csr(&sensor()).unwrap();
        let body = request_body(
            EnrollApi::Platform,
            "und_enr_abc",
            &sensor(),
            &signer,
            &csr,
            "node-1",
            "kubernetes",
        )
        .unwrap();
        let pk = PublicKey::from_b64(body["signing_key"].as_str().unwrap()).unwrap();
        let proof = SignatureBytes::from_b64(body["proof"].as_str().unwrap()).unwrap();
        verify_enroll_proof(&pk, "und_enr_abc", &sensor(), &csr.spki_sha256, &proof).unwrap();
        assert!(
            verify_enroll_proof(&pk, "und_enr_abd", &sensor(), &csr.spki_sha256, &proof).is_err()
        );
        assert_eq!(body["sensor_id"], sensor().to_string());
        assert_eq!(body["os"], "kubernetes");
        let c = request_body(
            EnrollApi::Community,
            "ude_x",
            &sensor(),
            &signer,
            &csr,
            "n",
            "linux",
        )
        .unwrap();
        assert!(c.get("proof").is_none());
        assert_eq!(c["public_key"], body["signing_key"]);
    }

    /// Recomputes the common vector `spec/vectors/enroll-proof.json` with the
    /// sensor's own signer.
    #[test]
    fn enroll_proof_vector() {
        use sha2::Digest as _;
        let path = concat!(
            env!("CARGO_MANIFEST_DIR"),
            "/../../spec/vectors/enroll-proof.json"
        );
        let v: Value = serde_json::from_slice(&std::fs::read(path).unwrap()).unwrap();
        let s = |k: &str| v[k].as_str().unwrap().to_owned();
        // Key s1 of the vectors: SHA-256(seed || 0x00 || "key/s1").
        let mut h = sha2::Sha256::new();
        h.update(b"undenia/v1/test-vectors/NOT-SECRET-DO-NOT-USE");
        h.update([0u8]);
        h.update(b"key/s1");
        let signer = FileSigner::from_key(SigningKey::from_bytes(&h.finalize().into()));
        assert_eq!(signer.public_key().to_b64(), s("signing_key"));
        let spki = csr_spki_sha256(&csr_pem_to_der(&s("csr_pem")).unwrap()).unwrap();
        let sensor = Uuid7::parse(&s("sensor_id"), "sensor_id").unwrap();
        let dyn_signer: &(dyn CheckpointSigner + 'static) = &signer;
        let proof = sign_enroll_proof(dyn_signer, &s("token"), &sensor, &spki).unwrap();
        assert_eq!(proof.to_b64(), s("proof"));
    }

    #[test]
    fn urls_and_responses() {
        assert_eq!(
            enroll_url("https://api.undenia.com").unwrap().as_str(),
            "https://api.undenia.com/v1/enroll"
        );
        assert_eq!(
            enroll_url("https://h.example/base/").unwrap().as_str(),
            "https://h.example/base/v1/enroll"
        );
        assert_eq!(
            enroll_url("https://h.example/v1/enroll").unwrap().as_str(),
            "https://h.example/v1/enroll"
        );
        assert!(enroll_url("http://h.example").is_err());
        assert!(enroll_url("https://u:p@h.example").is_err());
        assert!(enroll_url("https://h.example/?token=x").is_err());
        assert!(enroll_url("http://127.0.0.1:8443").is_ok());

        let cert = "-----BEGIN CERTIFICATE-----\nAA==\n-----END CERTIFICATE-----\n";
        let body = json!({"certificate_pem": cert, "ca_pem": cert}).to_string();
        let (c, ca) = parse_response(EnrollApi::Platform, body.as_bytes()).unwrap();
        assert_eq!(c, cert);
        assert_eq!(ca.as_deref(), Some(cert));
        let cbody = json!({"client_cert_pem": cert, "client_ca_pem": cert}).to_string();
        let (_, ca) = parse_response(EnrollApi::Community, cbody.as_bytes()).unwrap();
        assert_eq!(ca, None, "a client CA is not the server CA");
        let body = json!({"client_cert_pem": null}).to_string();
        assert!(parse_response(EnrollApi::Community, body.as_bytes()).is_err());
        let bad =
            json!({"certificate_pem": "-----BEGIN CERTIFICATE-----\n-----BEGIN PRIVATE KEY-----"});
        assert!(parse_response(EnrollApi::Platform, bad.to_string().as_bytes()).is_err());
        assert!(parse_response(EnrollApi::Platform, b"nope").is_err());
    }

    #[test]
    fn tokens_are_read_bounded_and_trimmed() {
        let d = tempfile::tempdir().unwrap();
        let p = d.path().join("t");
        std::fs::write(&p, "und_enr_abc\n").unwrap();
        assert_eq!(read_token(&p).unwrap().as_str(), "und_enr_abc");
        std::fs::write(&p, "").unwrap();
        assert!(read_token(&p).is_err());
        std::fs::write(&p, "a\u{7}b").unwrap();
        assert!(read_token(&p).is_err());
        std::fs::write(&p, "x".repeat(MAX_TOKEN_BYTES + 1)).unwrap();
        assert!(read_token(&p).is_err());
    }
}
