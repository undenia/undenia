// SPDX-License-Identifier: Apache-2.0

//! OTLP/gRPC listener (`otlp.grpc_listen`, off by default): the
//! `TraceService/Export` and `LogsService/Export` unary methods of
//! `opentelemetry-proto`, served over HTTP/2 cleartext like the HTTP
//! listener is served over HTTP/1.1 and HTTP/2 (TLS is terminated in front
//! of the gateway, for both).
//!
//! A request goes through exactly the code of the HTTP routes: the gateway
//! token from the `authorization` metadata (`Bearer <token>`), the per-agent
//! request rate limit, the global concurrency limit, then
//! [`super::export`] with the protobuf message, decoded, mapped and recorded
//! in a blocking task. tonic handles the gRPC framing, `grpc-encoding: gzip`
//! and the message size limit (`otlp.max_decompressed_bytes`); messages are
//! passed through as bytes, so the receiver's own decoding and limits apply.
//!
//! Status codes follow the OTLP specification: `UNAUTHENTICATED` for a
//! missing or invalid token, `INVALID_ARGUMENT` for a malformed or too large
//! request (not retried; tonic's `OUT_OF_RANGE` for an oversized message is
//! rewritten), `UNAVAILABLE` when the span budget or the
//! recorder refuses (retried by exporters), `UNIMPLEMENTED` for any other
//! method. `MetricsService/Export` is authenticated like the others, then
//! answered with an empty success: metrics are dropped undecoded.

use std::convert::Infallible;
use std::future::Future;
use std::pin::Pin;
use std::sync::Arc;
use std::task::{Context, Poll};

use axum::Router;
use bytes::{Buf, BufMut, Bytes};
use tonic::codec::{Codec, CompressionEncoding, DecodeBuf, Decoder, EncodeBuf, Encoder};
use tonic::{Request, Response, Status};

use super::{export, Encoding, Refusal, Signal};
use crate::server::AppState;
use crate::token::{extract_token, TokenError};

/// Path of `TraceService/Export`.
pub const TRACES_METHOD: &str = "/opentelemetry.proto.collector.trace.v1.TraceService/Export";
/// Path of `LogsService/Export`.
pub const LOGS_METHOD: &str = "/opentelemetry.proto.collector.logs.v1.LogsService/Export";
/// Path of `MetricsService/Export` (authenticated, then accepted and
/// dropped: clients that export every signal get no `UNIMPLEMENTED`).
pub const METRICS_METHOD: &str = "/opentelemetry.proto.collector.metrics.v1.MetricsService/Export";

/// A codec that passes protobuf messages through as bytes.
#[derive(Clone, Copy, Debug, Default)]
pub struct RawCodec;

/// Encoder of [`RawCodec`].
#[derive(Clone, Copy, Debug, Default)]
pub struct RawEncoder;

/// Decoder of [`RawCodec`].
#[derive(Clone, Copy, Debug, Default)]
pub struct RawDecoder;

impl Encoder for RawEncoder {
    type Item = Vec<u8>;
    type Error = Status;

    fn encode(&mut self, item: Vec<u8>, dst: &mut EncodeBuf<'_>) -> Result<(), Status> {
        dst.put_slice(&item);
        Ok(())
    }
}

impl Decoder for RawDecoder {
    type Item = Bytes;
    type Error = Status;

    fn decode(&mut self, src: &mut DecodeBuf<'_>) -> Result<Option<Bytes>, Status> {
        Ok(Some(src.copy_to_bytes(src.remaining())))
    }
}

impl Codec for RawCodec {
    type Encode = Vec<u8>;
    type Decode = Bytes;
    type Encoder = RawEncoder;
    type Decoder = RawDecoder;

    fn encoder(&mut self) -> RawEncoder {
        RawEncoder
    }

    fn decoder(&mut self) -> RawDecoder {
        RawDecoder
    }
}

/// gRPC status of a refusal.
pub fn status_of(refusal: &Refusal) -> Status {
    match refusal {
        Refusal::Bad(m) => Status::invalid_argument(m.clone()),
        Refusal::TooLarge => Status::invalid_argument("request too large"),
        Refusal::Unsupported(m) => Status::invalid_argument(*m),
        // OTLP: UNAVAILABLE is retried (RESOURCE_EXHAUSTED only with
        // RetryInfo, which tonic does not build without extra crates).
        Refusal::RateLimited => Status::unavailable("span rate limit exceeded"),
        Refusal::Unavailable => Status::unavailable("recording unavailable"),
    }
}

/// The unary handler of one signal.
#[derive(Clone)]
struct ExportMethod {
    st: Arc<AppState>,
    signal: Signal,
}

impl tonic::server::UnaryService<Bytes> for ExportMethod {
    type Response = Vec<u8>;
    type Future = Pin<Box<dyn Future<Output = Result<Response<Vec<u8>>, Status>> + Send>>;

    fn call(&mut self, request: Request<Bytes>) -> Self::Future {
        let st = self.st.clone();
        let signal = self.signal;
        Box::pin(async move {
            let rx = st.otlp.clone();
            if !rx.config().enabled {
                return Err(Status::unimplemented("OTLP receiver disabled"));
            }
            let headers = request.metadata().clone().into_headers();
            let token = extract_token(&headers).unwrap_or("");
            let agent = st
                .tokens
                .verify(token, crate::util::now_secs())
                .map_err(|e| {
                    Status::unauthenticated(match e {
                        TokenError::Missing => "missing gateway token",
                        TokenError::Expired => "expired gateway token",
                        _ => "invalid gateway token",
                    })
                })?;
            if !st.rate.check(&agent.id) {
                return Err(Status::unavailable("rate limit exceeded"));
            }
            let body = request.into_inner();
            match export(&st, signal, agent, body, Encoding::Protobuf, None).await {
                Ok((rejected, message)) => Ok(Response::new(super::success_protobuf(
                    signal, rejected, &message,
                ))),
                Err(r) => Err(status_of(&r)),
            }
        })
    }
}

/// The tower service of one gRPC method.
#[derive(Clone)]
struct MethodService(ExportMethod, usize);

impl tower::Service<http::Request<axum::body::Body>> for MethodService {
    type Response = http::Response<tonic::body::Body>;
    type Error = Infallible;
    type Future = Pin<Box<dyn Future<Output = Result<Self::Response, Infallible>> + Send>>;

    fn poll_ready(&mut self, _: &mut Context<'_>) -> Poll<Result<(), Infallible>> {
        Poll::Ready(Ok(()))
    }

    fn call(&mut self, req: http::Request<axum::body::Body>) -> Self::Future {
        let method = self.0.clone();
        let max = self.1;
        Box::pin(async move {
            let mut grpc = tonic::server::Grpc::new(RawCodec)
                .accept_compressed(CompressionEncoding::Gzip)
                .max_decoding_message_size(max)
                .max_encoding_message_size(64 << 10);
            let mut resp = grpc.unary(method, req).await;
            // tonic answers OUT_OF_RANGE to a message over the size limit,
            // which OTLP exporters retry: make it INVALID_ARGUMENT, which
            // they do not (the error is in the headers of a trailers-only
            // response).
            let h = resp.headers_mut();
            if h.get("grpc-status").is_some_and(|v| v.as_bytes() == b"11") {
                h.insert("grpc-status", http::HeaderValue::from_static("3"));
            }
            Ok(resp)
        })
    }
}

async fn unimplemented() -> http::Response<tonic::body::Body> {
    Status::unimplemented("unknown method").into_http()
}

/// The router of the gRPC listener.
pub fn router(st: Arc<AppState>) -> Router {
    let max = st.otlp.config().max_decompressed_bytes;
    let method = |signal| {
        MethodService(
            ExportMethod {
                st: st.clone(),
                signal,
            },
            max,
        )
    };
    Router::new()
        .route_service(TRACES_METHOD, method(Signal::Traces))
        .route_service(LOGS_METHOD, method(Signal::Logs))
        .route_service(METRICS_METHOD, method(Signal::Metrics))
        .fallback(unimplemented)
}
