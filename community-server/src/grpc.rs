// SPDX-License-Identifier: Apache-2.0

//! gRPC ingestion (`undenia.v1.Ingest/Send`, `spec/proto`).
//!
//! A sensor authenticates with the client certificate issued at enrolment
//! (mTLS) or, unless `grpc.client_auth = "required"`, with its bearer token
//! in the `authorization` metadata. Each batch, including an empty "hello"
//! batch, is acknowledged with the highest seq durably stored (`has_stored`
//! tells "event 0 stored" from "nothing stored"); a rejected batch ends the
//! stream with an error status.

use std::pin::Pin;

use tokio::sync::mpsc;
use tokio_stream::wrappers::ReceiverStream;
use tokio_stream::Stream;
use tonic::{Request, Response, Status, Streaming};
use undenia_format::Uuid7;

use crate::config::ClientAuth;
use crate::ingest::IngestError;
use crate::net::PeerInfo;
use crate::state::AppState;

/// Generated Protobuf and gRPC code.
#[allow(
    missing_docs,
    clippy::all,
    clippy::pedantic,
    clippy::unwrap_used,
    clippy::expect_used,
    clippy::panic
)]
pub mod pb {
    tonic::include_proto!("undenia.v1");
}

use pb::ingest_server::{Ingest, IngestServer};
use pb::{Batch, BatchAck};

/// The gRPC ingestion service.
pub struct IngestService {
    state: AppState,
}

/// Builds the tower service, with message size limits.
pub fn service(state: AppState) -> IngestServer<IngestService> {
    let max = state.cfg.ingest.max_message_bytes;
    IngestServer::new(IngestService { state })
        .max_decoding_message_size(max)
        .max_encoding_message_size(64 << 10)
}

fn status(e: &IngestError) -> Status {
    match e {
        IngestError::Unauthorized => {
            Status::unauthenticated("sensor is not enrolled or not active")
        }
        IngestError::Malformed(m) => Status::invalid_argument(format!("malformed batch: {m}")),
        IngestError::Gap { expected, found } => Status::failed_precondition(format!(
            "sequence_gap: batch starts at seq {found}, expected {expected}"
        )),
        IngestError::Tampered { code, message } => {
            Status::invalid_argument(format!("rejected: {code}: {message}"))
        }
        IngestError::TooLarge => Status::resource_exhausted("batch too large"),
        IngestError::Db(_) => Status::unavailable("storage unavailable, retry later"),
    }
}

async fn authenticate<T>(state: &AppState, req: &Request<T>) -> Result<Uuid7, Status> {
    let peer = req.extensions().get::<PeerInfo>().cloned();
    if let Some(fp) = peer.as_ref().and_then(|p| p.client_cert_sha256.clone()) {
        let row: Option<(String,)> = sqlx::query_as(
            "SELECT id FROM sensors WHERE cert_fingerprint = ? AND status <> 'revoked'",
        )
        .bind(fp)
        .fetch_optional(&state.pool)
        .await
        .map_err(|_| Status::unavailable("storage unavailable"))?;
        let (id,) = row.ok_or_else(|| Status::unauthenticated("unknown client certificate"))?;
        return Uuid7::parse(&id, "sensor").map_err(|_| Status::internal("corrupt sensor id"));
    }
    if state.cfg.grpc.client_auth == ClientAuth::Required {
        return Err(Status::unauthenticated("a client certificate is required"));
    }
    let token = req
        .metadata()
        .get("authorization")
        .and_then(|v| v.to_str().ok())
        .and_then(|v| {
            v.strip_prefix("Bearer ")
                .or_else(|| v.strip_prefix("bearer "))
        })
        .ok_or_else(|| Status::unauthenticated("missing credentials"))?;
    crate::auth::sensor_from_token(state, token.trim())
        .await
        .map_err(|_| Status::unauthenticated("invalid credentials"))
}

type AckStream = Pin<Box<dyn Stream<Item = Result<BatchAck, Status>> + Send + 'static>>;

#[tonic::async_trait]
impl Ingest for IngestService {
    type SendStream = AckStream;

    async fn send(
        &self,
        request: Request<Streaming<Batch>>,
    ) -> Result<Response<Self::SendStream>, Status> {
        let sensor = authenticate(&self.state, &request).await?;
        let mut inbound = request.into_inner();
        let ingestor = self.state.ingestor.clone();
        let (tx, rx) = mpsc::channel::<Result<BatchAck, Status>>(16);
        tokio::spawn(async move {
            loop {
                let batch = match inbound.message().await {
                    Ok(Some(b)) => b,
                    Ok(None) => break,
                    Err(s) => {
                        tracing::debug!(sensor = %sensor, status = %s, "gRPC stream ended");
                        break;
                    }
                };
                if batch.sensor != sensor.to_string() {
                    let _ = tx
                        .send(Err(Status::permission_denied(
                            "batch is for another sensor",
                        )))
                        .await;
                    break;
                }
                let events: Vec<Vec<u8>> = batch.events.into_iter().map(|e| e.event_jcs).collect();
                let cps: Vec<Vec<u8>> = batch
                    .checkpoints
                    .into_iter()
                    .map(|c| c.checkpoint_jcs)
                    .collect();
                match ingestor.ingest(sensor, &events, &cps).await {
                    Ok(o) => {
                        let ack = BatchAck {
                            stored_seq: o.stored_seq.unwrap_or(0),
                            has_stored: o.stored_seq.is_some(),
                        };
                        if tx.send(Ok(ack)).await.is_err() {
                            break;
                        }
                    }
                    Err(e) => {
                        let _ = tx.send(Err(status(&e))).await;
                        break;
                    }
                }
            }
        });
        Ok(Response::new(Box::pin(ReceiverStream::new(rx))))
    }
}
