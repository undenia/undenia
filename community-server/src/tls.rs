// SPDX-License-Identifier: Apache-2.0

//! TLS material: the server certificate (generated or from files) and the
//! private CA that issues sensor client certificates at enrolment.
//!
//! Only TLS 1.3 is offered, with the `aws-lc-rs` provider and hybrid
//! post-quantum key exchange (X25519MLKEM768) preferred. Generated private keys
//! are written with mode 0600 in `data_dir/tls` (mode 0700).

use std::fs;
use std::io::Write;
use std::path::{Path, PathBuf};
use std::sync::Arc;
use std::time::Duration;

use rcgen::{
    BasicConstraints, CertificateParams, CertificateSigningRequestParams, DnType,
    ExtendedKeyUsagePurpose, IsCa, Issuer, KeyPair, KeyUsagePurpose,
};
use rustls::pki_types::pem::PemObject;
use rustls::pki_types::{CertificateDer, PrivateKeyDer};
use rustls::server::WebPkiClientVerifier;
use rustls::{RootCertStore, ServerConfig};
use thiserror::Error;
use time::OffsetDateTime;

use crate::config::{ClientAuth, Config, TlsMode};
use crate::util::sha256_hex;

/// A TLS setup problem.
#[derive(Debug, Error)]
pub enum TlsError {
    /// File access.
    #[error("{path}: {source}")]
    Io {
        /// Path.
        path: PathBuf,
        /// Cause.
        source: std::io::Error,
    },
    /// Certificate generation or parsing.
    #[error("certificate error: {0}")]
    Cert(String),
    /// rustls configuration.
    #[error("TLS configuration error: {0}")]
    Rustls(#[from] rustls::Error),
}

fn io_err(path: &Path) -> impl FnOnce(std::io::Error) -> TlsError + '_ {
    move |source| TlsError::Io {
        path: path.to_path_buf(),
        source,
    }
}

fn cert_err(e: impl std::fmt::Display) -> TlsError {
    TlsError::Cert(e.to_string())
}

/// Creates `dir` (and parents) with mode 0700.
pub fn create_private_dir(dir: &Path) -> Result<(), TlsError> {
    let mut b = fs::DirBuilder::new();
    b.recursive(true);
    #[cfg(unix)]
    {
        use std::os::unix::fs::DirBuilderExt;
        b.mode(0o700);
    }
    b.create(dir).map_err(io_err(dir))
}

/// Writes a file readable only by its owner, failing if it exists.
pub fn write_private(path: &Path, contents: &[u8]) -> Result<(), TlsError> {
    let mut o = fs::OpenOptions::new();
    o.write(true).create_new(true);
    #[cfg(unix)]
    {
        use std::os::unix::fs::OpenOptionsExt;
        o.mode(0o600);
    }
    let mut f = o.open(path).map_err(io_err(path))?;
    f.write_all(contents).map_err(io_err(path))?;
    f.sync_all().map_err(io_err(path))
}

fn read(path: &Path) -> Result<Vec<u8>, TlsError> {
    fs::read(path).map_err(io_err(path))
}

/// A CA stored as two PEM files.
struct StoredCa {
    issuer: Issuer<'static, KeyPair>,
    pem: String,
}

fn load_or_create_ca(dir: &Path, name: &str, cn: &str) -> Result<StoredCa, TlsError> {
    let cert_path = dir.join(format!("{name}.pem"));
    let key_path = dir.join(format!("{name}.key"));
    if cert_path.exists() && key_path.exists() {
        let pem = String::from_utf8(read(&cert_path)?).map_err(cert_err)?;
        let key_pem = String::from_utf8(read(&key_path)?).map_err(cert_err)?;
        let key = KeyPair::from_pem(&key_pem).map_err(cert_err)?;
        let issuer = Issuer::from_ca_cert_pem(&pem, key).map_err(cert_err)?;
        return Ok(StoredCa { issuer, pem });
    }
    let key = KeyPair::generate().map_err(cert_err)?;
    let mut params = CertificateParams::new(Vec::<String>::new()).map_err(cert_err)?;
    params.distinguished_name.push(DnType::CommonName, cn);
    params
        .distinguished_name
        .push(DnType::OrganizationName, "Undenia Community server");
    params.is_ca = IsCa::Ca(BasicConstraints::Constrained(0));
    params.key_usages = vec![KeyUsagePurpose::KeyCertSign, KeyUsagePurpose::CrlSign];
    let now = OffsetDateTime::now_utc();
    params.not_before = now - Duration::from_secs(3600);
    params.not_after = now + Duration::from_secs(10 * 365 * 86_400);
    let cert = params.self_signed(&key).map_err(cert_err)?;
    let pem = cert.pem();
    write_private(&key_path, key.serialize_pem().as_bytes())?;
    write_private(&cert_path, pem.as_bytes())?;
    Ok(StoredCa {
        issuer: Issuer::new(params, key),
        pem,
    })
}

/// Server certificate and key, in PEM and DER.
pub struct ServerIdentity {
    /// Certificate chain (DER).
    pub chain: Vec<CertificateDer<'static>>,
    /// Private key (DER).
    pub key: PrivateKeyDer<'static>,
    /// SHA-256 of the end-entity certificate, hex.
    pub fingerprint: String,
    /// PEM of the CA to trust (mode `auto`), for clients.
    pub ca_pem: Option<String>,
}

/// Loads or generates the server identity, or `None` when TLS is off.
pub fn server_identity(cfg: &Config) -> Result<Option<ServerIdentity>, TlsError> {
    match cfg.tls.mode {
        TlsMode::Off => Ok(None),
        TlsMode::Files => {
            let (Some(cert), Some(key)) = (&cfg.tls.cert_file, &cfg.tls.key_file) else {
                return Err(TlsError::Cert("cert_file and key_file are required".into()));
            };
            identity_from_pem(&read(cert)?, &read(key)?, None).map(Some)
        }
        TlsMode::Auto => {
            let dir = cfg.tls_dir();
            create_private_dir(&dir)?;
            let ca = load_or_create_ca(&dir, "server-ca", "Undenia local server CA")?;
            let cert_path = dir.join("server.pem");
            let key_path = dir.join("server.key");
            if !(cert_path.exists() && key_path.exists()) {
                let key = KeyPair::generate().map_err(cert_err)?;
                let mut params =
                    CertificateParams::new(cfg.tls.hostnames.clone()).map_err(cert_err)?;
                params
                    .distinguished_name
                    .push(DnType::CommonName, cfg.tls.hostnames[0].as_str());
                params.extended_key_usages = vec![ExtendedKeyUsagePurpose::ServerAuth];
                params.key_usages = vec![KeyUsagePurpose::DigitalSignature];
                let now = OffsetDateTime::now_utc();
                params.not_before = now - Duration::from_secs(3600);
                params.not_after = now + Duration::from_secs(397 * 86_400);
                let cert = params.signed_by(&key, &ca.issuer).map_err(cert_err)?;
                write_private(&key_path, key.serialize_pem().as_bytes())?;
                write_private(&cert_path, format!("{}{}", cert.pem(), ca.pem).as_bytes())?;
            }
            identity_from_pem(&read(&cert_path)?, &read(&key_path)?, Some(ca.pem)).map(Some)
        }
    }
}

fn identity_from_pem(
    cert_pem: &[u8],
    key_pem: &[u8],
    ca_pem: Option<String>,
) -> Result<ServerIdentity, TlsError> {
    let chain: Vec<CertificateDer<'static>> = CertificateDer::pem_slice_iter(cert_pem)
        .collect::<Result<_, _>>()
        .map_err(cert_err)?;
    let first = chain
        .first()
        .ok_or_else(|| TlsError::Cert("no certificate in PEM file".into()))?;
    let fingerprint = sha256_hex(first.as_ref());
    let key = PrivateKeyDer::from_pem_slice(key_pem).map_err(cert_err)?;
    Ok(ServerIdentity {
        chain,
        key,
        fingerprint,
        ca_pem,
    })
}

fn provider() -> Arc<rustls::crypto::CryptoProvider> {
    Arc::new(rustls::crypto::aws_lc_rs::default_provider())
}

/// rustls configuration for a listener: TLS 1.3 only, HTTP/2 and HTTP/1.1,
/// and optionally client certificates issued by `client_ca`.
pub fn server_config(
    id: &ServerIdentity,
    client_ca: Option<(&SensorCa, ClientAuth)>,
) -> Result<Arc<ServerConfig>, TlsError> {
    let builder = ServerConfig::builder_with_provider(provider())
        .with_protocol_versions(&[&rustls::version::TLS13])?;
    let builder = match client_ca {
        Some((ca, mode)) if mode != ClientAuth::Off => {
            let mut roots = RootCertStore::empty();
            roots.add(ca.cert_der.clone())?;
            let v = WebPkiClientVerifier::builder_with_provider(Arc::new(roots), provider());
            let v = if mode == ClientAuth::Optional {
                v.allow_unauthenticated()
            } else {
                v
            };
            builder.with_client_cert_verifier(v.build().map_err(cert_err)?)
        }
        _ => builder.with_no_client_auth(),
    };
    let mut config = builder.with_single_cert(id.chain.clone(), id.key.clone_key())?;
    config.alpn_protocols = vec![b"h2".to_vec(), b"http/1.1".to_vec()];
    Ok(Arc::new(config))
}

/// The CA issuing sensor client certificates.
pub struct SensorCa {
    issuer: Issuer<'static, KeyPair>,
    /// CA certificate, PEM (returned to sensors at enrolment).
    pub pem: String,
    cert_der: CertificateDer<'static>,
}

/// Validity of a sensor client certificate.
pub const SENSOR_CERT_DAYS: u64 = 365;

impl SensorCa {
    /// Loads or creates the CA in `data_dir/tls`.
    pub fn load_or_create(cfg: &Config) -> Result<Self, TlsError> {
        let dir = cfg.tls_dir();
        create_private_dir(&dir)?;
        let ca = load_or_create_ca(&dir, "sensor-ca", "Undenia local sensor CA")?;
        let cert_der = CertificateDer::from_pem_slice(ca.pem.as_bytes()).map_err(cert_err)?;
        Ok(Self {
            issuer: ca.issuer,
            pem: ca.pem,
            cert_der,
        })
    }

    /// Issues a client certificate for `sensor` from a PEM certificate
    /// request. The request proves possession of the key; its subject and
    /// extensions are ignored and replaced. Returns (PEM, SHA-256 hex of DER).
    pub fn issue(&self, csr_pem: &str, sensor: &str) -> Result<(String, String), TlsError> {
        if csr_pem.len() > 16 << 10 {
            return Err(TlsError::Cert("certificate request too large".into()));
        }
        let mut csr = CertificateSigningRequestParams::from_pem(csr_pem).map_err(cert_err)?;
        let mut params = CertificateParams::new(Vec::<String>::new()).map_err(cert_err)?;
        params.distinguished_name.push(DnType::CommonName, sensor);
        params.is_ca = IsCa::ExplicitNoCa;
        params.key_usages = vec![KeyUsagePurpose::DigitalSignature];
        params.extended_key_usages = vec![ExtendedKeyUsagePurpose::ClientAuth];
        let now = OffsetDateTime::now_utc();
        params.not_before = now - Duration::from_secs(300);
        params.not_after = now + Duration::from_secs(SENSOR_CERT_DAYS * 86_400);
        csr.params = params;
        let cert = csr.signed_by(&self.issuer).map_err(cert_err)?;
        Ok((cert.pem(), sha256_hex(cert.der())))
    }

    /// SHA-256 of the CA certificate, hex.
    pub fn fingerprint(&self) -> String {
        sha256_hex(self.cert_der.as_ref())
    }
}

#[cfg(test)]
mod tests {
    #![allow(clippy::unwrap_used)]
    use super::*;

    fn cfg(dir: &Path) -> Config {
        Config {
            data_dir: dir.to_path_buf(),
            ..Config::default()
        }
    }

    #[test]
    fn auto_identity_is_generated_once() {
        let d = tempfile::tempdir().unwrap();
        let c = cfg(d.path());
        let a = server_identity(&c).unwrap().unwrap();
        let b = server_identity(&c).unwrap().unwrap();
        assert_eq!(a.fingerprint, b.fingerprint);
        assert_eq!(a.chain.len(), 2);
        server_config(&a, None).unwrap();
        #[cfg(unix)]
        {
            use std::os::unix::fs::PermissionsExt;
            let m = fs::metadata(c.tls_dir().join("server.key")).unwrap();
            assert_eq!(m.permissions().mode() & 0o777, 0o600);
        }
    }

    /// Certificates issued before and after a restart (CA generated, then
    /// loaded from its files) both verify against the same CA certificate.
    #[test]
    fn reloaded_ca_issues_certs_that_verify() {
        let d = tempfile::tempdir().unwrap();
        let c = cfg(d.path());
        let created = SensorCa::load_or_create(&c).unwrap();
        let reloaded = SensorCa::load_or_create(&c).unwrap();
        let mut roots = RootCertStore::empty();
        roots.add(created.cert_der.clone()).unwrap();
        let verifier = WebPkiClientVerifier::builder_with_provider(Arc::new(roots), provider())
            .build()
            .unwrap();
        for ca in [&created, &reloaded] {
            let key = KeyPair::generate().unwrap();
            let csr = CertificateParams::new(Vec::<String>::new())
                .unwrap()
                .serialize_request(&key)
                .unwrap()
                .pem()
                .unwrap();
            let (pem, _) = ca.issue(&csr, "sensor").unwrap();
            let der = CertificateDer::from_pem_slice(pem.as_bytes()).unwrap();
            verifier
                .verify_client_cert(&der, &[], rustls::pki_types::UnixTime::now())
                .unwrap();
        }
    }

    #[test]
    fn sensor_ca_issues_client_certs() {
        let d = tempfile::tempdir().unwrap();
        let c = cfg(d.path());
        let ca = SensorCa::load_or_create(&c).unwrap();
        let again = SensorCa::load_or_create(&c).unwrap();
        assert_eq!(ca.fingerprint(), again.fingerprint());
        let key = KeyPair::generate().unwrap();
        let csr = CertificateParams::new(vec!["ignored".to_string()])
            .unwrap()
            .serialize_request(&key)
            .unwrap()
            .pem()
            .unwrap();
        let (pem, fp) = ca
            .issue(&csr, "0193a1b2-c3d4-7e5f-8a9b-0c1d2e3f4a5b")
            .unwrap();
        assert!(pem.contains("BEGIN CERTIFICATE"));
        assert_eq!(fp.len(), 64);
        assert!(ca.issue("not a csr", "x").is_err());
        let id = server_identity(&c).unwrap().unwrap();
        server_config(&id, Some((&ca, ClientAuth::Required))).unwrap();
    }
}
