// SPDX-License-Identifier: Apache-2.0

//! Sends queued evidence to Undenia ingestion (gRPC, mutual TLS) or to a
//! community server (HTTPS), with retries and exponential backoff.

use std::sync::Arc;
use std::time::Duration;

use tokio_util::sync::CancellationToken;

use crate::config::{GrpcSinkConfig, HttpSinkConfig, SinkConfig};
use crate::recorder::{QueuedLine, Recorder};
use crate::secret::Secret;

/// Lines per batch.
pub const BATCH_LINES: usize = 500;
const SEND_TIMEOUT: Duration = Duration::from_secs(30);
const MAX_BACKOFF: Duration = Duration::from_secs(30);

/// Transport messages of `spec/proto/undenia/v1/event.proto`, written by hand
/// to avoid a `protoc` build dependency.
pub mod proto {
    /// One event, as canonical JSON.
    #[derive(Clone, PartialEq, prost::Message)]
    pub struct EventEnvelope {
        /// RFC 8785 canonical JSON of the event.
        #[prost(bytes = "vec", tag = "1")]
        pub event_jcs: Vec<u8>,
    }

    /// One checkpoint, as canonical JSON.
    #[derive(Clone, PartialEq, prost::Message)]
    pub struct CheckpointEnvelope {
        /// RFC 8785 canonical JSON of the checkpoint, including `sig`.
        #[prost(bytes = "vec", tag = "1")]
        pub checkpoint_jcs: Vec<u8>,
    }

    /// A batch from one sensor.
    #[derive(Clone, PartialEq, prost::Message)]
    pub struct Batch {
        /// Sensor identifier.
        #[prost(string, tag = "1")]
        pub sensor: String,
        /// Events.
        #[prost(message, repeated, tag = "2")]
        pub events: Vec<EventEnvelope>,
        /// Checkpoints.
        #[prost(message, repeated, tag = "3")]
        pub checkpoints: Vec<CheckpointEnvelope>,
    }

    /// Acknowledgement.
    #[derive(Clone, PartialEq, prost::Message)]
    pub struct BatchAck {
        /// Highest `seq` durably stored for this sensor.
        #[prost(uint64, tag = "1")]
        pub stored_seq: u64,
    }
}

/// Errors while sending; logged and retried.
#[derive(Debug, thiserror::Error)]
enum SendError {
    #[error("transport: {0}")]
    Transport(String),
    #[error("rejected with status {0}")]
    Status(String),
    #[error("timed out")]
    Timeout,
}

enum Client {
    Grpc(Box<GrpcClient>),
    Http(HttpClient),
}

struct HttpClient {
    url: String,
    token: Secret,
    client: reqwest::Client,
}

struct GrpcClient {
    cfg: GrpcSinkConfig,
    stream: Option<GrpcStream>,
}

struct GrpcStream {
    tx: tokio::sync::mpsc::Sender<proto::Batch>,
    acks: tonic::Streaming<proto::BatchAck>,
}

/// Runs the sender until `stop` is cancelled, then makes a last attempt to
/// flush the queue.
pub async fn run(rec: Arc<Recorder>, sink: SinkConfig, stop: CancellationToken) {
    let mut client = match sink {
        SinkConfig::None => {
            // Nothing to send: drain the queue so it does not grow; the local
            // journal keeps every line.
            loop {
                let lines = rec.peek(usize::MAX);
                if let Some(last) = lines.last() {
                    rec.ack(last.qid);
                }
                tokio::select! {
                    _ = rec.wake.notified() => {}
                    _ = stop.cancelled() => return,
                }
            }
        }
        SinkConfig::Http(h) => match HttpClient::new(&h) {
            Ok(c) => Client::Http(c),
            Err(e) => {
                tracing::error!(error = %e, "cannot start the evidence sink");
                return;
            }
        },
        SinkConfig::Grpc(g) => Client::Grpc(Box::new(GrpcClient {
            cfg: g,
            stream: None,
        })),
    };
    let sensor = rec.sensor().to_string();
    let mut backoff = Duration::from_millis(500);
    loop {
        let lines = rec.peek(BATCH_LINES);
        if lines.is_empty() {
            tokio::select! {
                _ = rec.wake.notified() => continue,
                _ = tokio::time::sleep(Duration::from_secs(5)) => continue,
                _ = stop.cancelled() => return,
            }
        }
        let last = lines.last().map(|l| l.qid).unwrap_or(0);
        let res = tokio::time::timeout(SEND_TIMEOUT, client.send(&sensor, &lines)).await;
        match res {
            Ok(Ok(())) => {
                rec.ack(last);
                backoff = Duration::from_millis(500);
            }
            Ok(Err(e)) => {
                tracing::warn!(error = %e, queued = rec.queued(), "evidence sink unavailable, retrying");
                client.reset();
                if stop.is_cancelled() {
                    return;
                }
                tokio::select! {
                    _ = tokio::time::sleep(backoff) => {}
                    _ = stop.cancelled() => return,
                }
                backoff = (backoff * 2).min(MAX_BACKOFF);
            }
            Err(_) => {
                tracing::warn!(error = %SendError::Timeout, "evidence sink timed out");
                client.reset();
            }
        }
        if stop.is_cancelled() && rec.queued() == 0 {
            return;
        }
    }
}

impl Client {
    async fn send(&mut self, sensor: &str, lines: &[QueuedLine]) -> Result<(), SendError> {
        match self {
            Client::Http(h) => h.send(sensor, lines).await,
            Client::Grpc(g) => g.send(sensor, lines).await,
        }
    }

    fn reset(&mut self) {
        if let Client::Grpc(g) = self {
            g.stream = None;
        }
    }
}

impl HttpClient {
    fn new(cfg: &HttpSinkConfig) -> Result<Self, String> {
        let token = cfg.token.load().map_err(|e| e.to_string())?;
        let client = reqwest::Client::builder()
            .connect_timeout(Duration::from_secs(10))
            .timeout(SEND_TIMEOUT)
            .redirect(reqwest::redirect::Policy::none())
            .https_only(cfg.url.starts_with("https://"))
            .build()
            .map_err(|e| e.to_string())?;
        Ok(Self {
            url: cfg.url.clone(),
            token,
            client,
        })
    }

    async fn send(&mut self, sensor: &str, lines: &[QueuedLine]) -> Result<(), SendError> {
        let mut body = Vec::with_capacity(lines.iter().map(|l| l.jcs.len() + 1).sum());
        for l in lines {
            body.extend_from_slice(&l.jcs);
            body.push(b'\n');
        }
        let resp = self
            .client
            .post(&self.url)
            .bearer_auth(self.token.expose())
            .header(http::header::CONTENT_TYPE, "application/x-ndjson")
            .header("x-undenia-sensor", sensor)
            .body(body)
            .send()
            .await
            .map_err(|e| SendError::Transport(e.without_url().to_string()))?;
        if resp.status().is_success() {
            Ok(())
        } else {
            Err(SendError::Status(resp.status().as_u16().to_string()))
        }
    }
}

impl GrpcClient {
    async fn connect(&self) -> Result<GrpcStream, SendError> {
        use tonic::transport::{Certificate, Channel, ClientTlsConfig, Identity};
        let t = |e: std::io::Error| SendError::Transport(e.to_string());
        let ca = tokio::fs::read(&self.cfg.ca_file).await.map_err(t)?;
        let cert = tokio::fs::read(&self.cfg.cert_file).await.map_err(t)?;
        let key = zeroize::Zeroizing::new(tokio::fs::read(&self.cfg.key_file).await.map_err(t)?);
        let mut tls = ClientTlsConfig::new()
            .ca_certificate(Certificate::from_pem(ca))
            .identity(Identity::from_pem(cert, key.as_slice()));
        if let Some(d) = &self.cfg.domain {
            tls = tls.domain_name(d.clone());
        }
        let channel = Channel::from_shared(self.cfg.endpoint.clone())
            .map_err(|e| SendError::Transport(e.to_string()))?
            .tls_config(tls)
            .map_err(|e| SendError::Transport(e.to_string()))?
            .connect_timeout(Duration::from_secs(10))
            .connect()
            .await
            .map_err(|e| SendError::Transport(e.to_string()))?;
        let mut grpc = tonic::client::Grpc::new(channel);
        grpc.ready()
            .await
            .map_err(|e| SendError::Transport(e.to_string()))?;
        let (tx, rx) = tokio::sync::mpsc::channel::<proto::Batch>(4);
        let path = http::uri::PathAndQuery::from_static("/undenia.v1.Ingest/Send");
        let codec = tonic_prost::ProstCodec::<proto::Batch, proto::BatchAck>::default();
        let resp = grpc
            .streaming(
                tonic::Request::new(tokio_stream::wrappers::ReceiverStream::new(rx)),
                path,
                codec,
            )
            .await
            .map_err(|s| SendError::Status(s.code().to_string()))?;
        Ok(GrpcStream {
            tx,
            acks: resp.into_inner(),
        })
    }

    async fn send(&mut self, sensor: &str, lines: &[QueuedLine]) -> Result<(), SendError> {
        if self.stream.is_none() {
            self.stream = Some(self.connect().await?);
        }
        let stream = self
            .stream
            .as_mut()
            .ok_or_else(|| SendError::Transport("not connected".into()))?;
        let mut batch = proto::Batch {
            sensor: sensor.to_owned(),
            ..Default::default()
        };
        let mut max_event_seq = None;
        for l in lines {
            if l.checkpoint {
                batch.checkpoints.push(proto::CheckpointEnvelope {
                    checkpoint_jcs: l.jcs.clone(),
                });
            } else {
                max_event_seq = Some(l.seq);
                batch.events.push(proto::EventEnvelope {
                    event_jcs: l.jcs.clone(),
                });
            }
        }
        stream
            .tx
            .send(batch)
            .await
            .map_err(|_| SendError::Transport("stream closed".into()))?;
        let ack = stream
            .acks
            .message()
            .await
            .map_err(|s| SendError::Status(s.code().to_string()))?
            .ok_or_else(|| SendError::Transport("stream ended".into()))?;
        match max_event_seq {
            Some(seq) if ack.stored_seq < seq => Err(SendError::Status(format!(
                "ingestion stored up to {} of {}",
                ack.stored_seq, seq
            ))),
            _ => Ok(()),
        }
    }
}

/// Signs a checkpoint at the configured interval.
pub async fn run_ticker(rec: Arc<Recorder>, every: Duration, stop: CancellationToken) {
    let mut iv = tokio::time::interval(every);
    iv.set_missed_tick_behavior(tokio::time::MissedTickBehavior::Delay);
    loop {
        tokio::select! {
            _ = iv.tick() => {
                if let Err(e) = rec.tick() {
                    tracing::error!(error = %e, "checkpoint failed");
                }
            }
            _ = stop.cancelled() => return,
        }
    }
}

#[cfg(test)]
mod tests {
    use super::proto::*;
    use prost::Message;

    #[test]
    fn proto_round_trip_matches_field_numbers() {
        let b = Batch {
            sensor: "s".into(),
            events: vec![EventEnvelope {
                event_jcs: b"{}".to_vec(),
            }],
            checkpoints: vec![],
        };
        let bytes = b.encode_to_vec();
        // field 1 (string) tag 0x0a, field 2 (message) tag 0x12
        assert_eq!(bytes[0], 0x0a);
        assert!(bytes.contains(&0x12));
        assert_eq!(Batch::decode(bytes.as_slice()).unwrap(), b);
    }
}
