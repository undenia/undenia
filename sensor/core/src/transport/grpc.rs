// SPDX-License-Identifier: Apache-2.0

//! gRPC transport (tonic over rustls).

use std::path::PathBuf;
use std::time::Duration;

use tokio::sync::mpsc;
use tokio_stream::wrappers::ReceiverStream;
use tokio_stream::StreamExt;
use tonic::transport::{Certificate, Channel, ClientTlsConfig, Endpoint, Identity};

use super::proto::ingest_client::IngestClient;
use super::{Ack, BoxFuture, Session, Transport};
use crate::error::{Result, SensorError};
use crate::secure_file;

/// Maximum decoded message size accepted from the service.
const MAX_DECODE: usize = 64 * 1024;
/// Maximum encoded batch size.
const MAX_ENCODE: usize = 64 * 1024 * 1024;

/// TLS material.
#[derive(Clone, Debug, Default)]
pub struct TlsFiles {
    /// CA bundle (PEM) that signs the service certificate. When absent the
    /// operating system's roots are not used: a CA must be configured for
    /// TLS.
    pub ca_file: Option<PathBuf>,
    /// Client certificate chain (PEM).
    pub cert_file: Option<PathBuf>,
    /// Client private key (PEM), checked like every secret file.
    pub key_file: Option<PathBuf>,
    /// TLS server name override.
    pub server_name: Option<String>,
}

/// gRPC transport settings.
#[derive(Clone, Debug)]
pub struct GrpcSettings {
    /// `https://host:port` (or `http://` on loopback for community mode).
    pub endpoint: String,
    /// TLS material.
    pub tls: TlsFiles,
    /// Require a client certificate (platform mode).
    pub require_mtls: bool,
    /// Connect timeout.
    pub timeout: Duration,
}

/// gRPC transport.
#[derive(Debug, Clone)]
pub struct GrpcTransport {
    endpoint: Endpoint,
    describe: String,
}

impl GrpcTransport {
    /// Builds the transport and loads the TLS material.
    pub fn new(s: &GrpcSettings) -> Result<Self> {
        let mut ep = Endpoint::from_shared(s.endpoint.clone())
            .map_err(|e| SensorError::Config(format!("upload.endpoint: {e}")))?
            .connect_timeout(s.timeout)
            .timeout(Duration::from_secs(3600))
            .tcp_keepalive(Some(Duration::from_secs(30)))
            .http2_keep_alive_interval(Duration::from_secs(30))
            .keep_alive_timeout(s.timeout)
            .keep_alive_while_idle(true);
        if s.endpoint.starts_with("https://") {
            let ca = s
                .tls
                .ca_file
                .as_ref()
                .ok_or_else(|| SensorError::Config("TLS requires upload.ca_file".into()))?;
            let ca_pem = std::fs::read(ca)
                .map_err(|e| SensorError::io(format!("reading {}", ca.display()), e))?;
            let mut tls = ClientTlsConfig::new().ca_certificate(Certificate::from_pem(ca_pem));
            if let Some(name) = &s.tls.server_name {
                tls = tls.domain_name(name.clone());
            }
            match (&s.tls.cert_file, &s.tls.key_file) {
                (Some(c), Some(k)) => {
                    let cert = std::fs::read(c)
                        .map_err(|e| SensorError::io(format!("reading {}", c.display()), e))?;
                    let key = secure_file::read_secret(k)?;
                    tls = tls.identity(Identity::from_pem(cert, key.as_slice()));
                }
                _ if s.require_mtls => {
                    return Err(SensorError::Config(
                        "mutual TLS requires a client certificate and key".into(),
                    ));
                }
                _ => {}
            }
            ep = ep
                .tls_config(tls)
                .map_err(|e| SensorError::Config(format!("TLS: {e}")))?;
        } else if s.require_mtls {
            return Err(SensorError::Config(
                "mutual TLS requires an https:// endpoint".into(),
            ));
        }
        Ok(Self {
            describe: s.endpoint.clone(),
            endpoint: ep,
        })
    }

    async fn open(&self) -> Result<Session> {
        let channel: Channel = self
            .endpoint
            .connect()
            .await
            .map_err(|e| SensorError::Transport(format!("connect: {e}")))?;
        let mut client = IngestClient::new(channel)
            .max_decoding_message_size(MAX_DECODE)
            .max_encoding_message_size(MAX_ENCODE);
        let (tx, rx) = mpsc::channel(16);
        let resp = client
            .send(ReceiverStream::new(rx))
            .await
            .map_err(|e| SensorError::Transport(format!("open stream: {}", e.code())))?;
        let acks = resp.into_inner().map(|r| {
            r.map(|a| Ack::from_proto(&a))
                .map_err(|e| SensorError::Transport(format!("ack stream: {}", e.code())))
        });
        Ok(Session {
            tx,
            acks: Box::pin(acks),
            resume: None,
        })
    }
}

impl Transport for GrpcTransport {
    fn connect(&self) -> BoxFuture<'_, Result<Session>> {
        Box::pin(self.open())
    }

    fn describe(&self) -> String {
        format!("gRPC {}", self.describe)
    }
}
