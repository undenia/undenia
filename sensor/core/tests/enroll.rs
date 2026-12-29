// SPDX-License-Identifier: Apache-2.0

//! Enrolment against a local fake service that checks the proof as the
//! platform does.

#![allow(clippy::unwrap_used, clippy::expect_used, clippy::panic, missing_docs)]

use std::sync::{Arc, Mutex};
use std::time::Duration;

use ed25519_dalek::SigningKey;
use serde_json::Value;
use tokio::io::{AsyncReadExt, AsyncWriteExt};
use undenia_sensor_core::enroll::{enroll, EnrollApi, EnrollRequest};
use undenia_sensor_core::keys::{CheckpointSigner, FileSigner};
use undenia_sensor_core::undenia_format::{
    csr_pem_to_der, csr_spki_sha256, verify_enroll_proof, PublicKey, SignatureBytes, Uuid7,
};

const CERT: &str = "-----BEGIN CERTIFICATE-----\nAAAA\n-----END CERTIFICATE-----\n";

/// Serves one request per connection; answers 201 when the proof verifies.
async fn fake_platform(seen: Arc<Mutex<Vec<Value>>>) -> String {
    let l = tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
    let addr = l.local_addr().unwrap();
    tokio::spawn(async move {
        loop {
            let (mut s, _) = l.accept().await.unwrap();
            let seen = seen.clone();
            tokio::spawn(async move {
                let mut buf = Vec::new();
                let mut chunk = [0u8; 4096];
                let body = loop {
                    let n = s.read(&mut chunk).await.unwrap();
                    buf.extend_from_slice(&chunk[..n]);
                    let text = String::from_utf8_lossy(&buf).to_string();
                    if let Some(i) = text.find("\r\n\r\n") {
                        let len: usize = text
                            .lines()
                            .find_map(|l| {
                                l.to_ascii_lowercase()
                                    .strip_prefix("content-length:")
                                    .map(|v| v.trim().parse().unwrap())
                            })
                            .unwrap_or(0);
                        if buf.len() >= i + 4 + len {
                            break buf[i + 4..i + 4 + len].to_vec();
                        }
                    }
                    if n == 0 {
                        return;
                    }
                };
                let req: Value = serde_json::from_slice(&body).unwrap();
                seen.lock().unwrap().push(req.clone());
                let spki =
                    csr_spki_sha256(&csr_pem_to_der(req["csr_pem"].as_str().unwrap()).unwrap())
                        .unwrap();
                let ok = verify_enroll_proof(
                    &PublicKey::from_b64(req["signing_key"].as_str().unwrap()).unwrap(),
                    req["token"].as_str().unwrap(),
                    &Uuid7::parse(req["sensor_id"].as_str().unwrap(), "sensor_id").unwrap(),
                    &spki,
                    &SignatureBytes::from_b64(req["proof"].as_str().unwrap()).unwrap(),
                )
                .is_ok()
                    && req["token"] == "und_enr_good";
                let (status, body) = if ok {
                    (
                        "201 Created",
                        serde_json::json!({"tenant_id": "t", "sensor_id": req["sensor_id"],
                            "certificate_pem": CERT, "ca_pem": CERT})
                        .to_string(),
                    )
                } else {
                    (
                        "401 Unauthorized",
                        r#"{"title":"unauthenticated"}"#.to_owned(),
                    )
                };
                let resp = format!(
                    "HTTP/1.1 {status}\r\ncontent-type: application/json\r\ncontent-length: {}\r\nconnection: close\r\n\r\n{body}",
                    body.len()
                );
                s.write_all(resp.as_bytes()).await.unwrap();
            });
        }
    });
    format!("http://127.0.0.1:{}", addr.port())
}

#[tokio::test]
async fn enrols_and_writes_tls_material() {
    let seen = Arc::new(Mutex::new(Vec::new()));
    let url = fake_platform(seen.clone()).await;
    let dir = tempfile::tempdir().unwrap();
    let tls_dir = dir.path().join("tls");
    let sensor = Uuid7::from_parts(1_765_000_000_000, [7; 10]);
    let signer: Arc<dyn CheckpointSigner> =
        Arc::new(FileSigner::from_key(SigningKey::from_bytes(&[3; 32])));
    let req = EnrollRequest {
        url,
        api: EnrollApi::Platform,
        ca_file: None,
        tls_dir: tls_dir.clone(),
        force: false,
        host: "node-1".into(),
        os: "kubernetes".into(),
        timeout: Duration::from_secs(10),
    };

    // A refused token writes nothing and does not echo the token.
    let err = enroll(&req, "und_enr_bad", &sensor, signer.as_ref())
        .await
        .unwrap_err()
        .to_string();
    assert!(err.contains("401"), "{err}");
    assert!(!err.contains("und_enr_bad"));
    assert!(!tls_dir.join("client.key").exists());

    let out = enroll(&req, "und_enr_good", &sensor, signer.as_ref())
        .await
        .unwrap();
    assert_eq!(std::fs::read_to_string(&out.cert_file).unwrap(), CERT);
    assert_eq!(
        std::fs::read_to_string(out.ca_file.as_ref().unwrap()).unwrap(),
        CERT
    );
    let key = std::fs::read_to_string(&out.key_file).unwrap();
    assert!(key.contains("PRIVATE KEY"));
    #[cfg(unix)]
    {
        use std::os::unix::fs::PermissionsExt;
        let mode = |p: &std::path::Path| std::fs::metadata(p).unwrap().permissions().mode() & 0o777;
        assert_eq!(mode(&out.key_file), 0o600);
        assert_eq!(mode(&tls_dir), 0o700);
    }
    // The CSR is for the key that was written.
    let last = seen.lock().unwrap().last().cloned().unwrap();
    let kp_spki = {
        use sha2::Digest as _;
        let k = rcgen_spki(&key);
        <[u8; 32]>::from(sha2::Sha256::digest(k))
    };
    assert_eq!(
        csr_spki_sha256(&csr_pem_to_der(last["csr_pem"].as_str().unwrap()).unwrap()).unwrap(),
        kp_spki
    );

    // Enrolling again needs --force; with it, the key is replaced.
    assert!(enroll(&req, "und_enr_good", &sensor, signer.as_ref())
        .await
        .unwrap_err()
        .to_string()
        .contains("--force"));
    let forced = EnrollRequest { force: true, ..req };
    enroll(&forced, "und_enr_good", &sensor, signer.as_ref())
        .await
        .unwrap();
    assert_ne!(std::fs::read_to_string(&out.key_file).unwrap(), key);
}

fn rcgen_spki(key_pem: &str) -> Vec<u8> {
    use rcgen::PublicKeyData as _;
    rcgen::KeyPair::from_pem(key_pem)
        .unwrap()
        .subject_public_key_info()
}
