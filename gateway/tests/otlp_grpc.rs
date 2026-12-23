// SPDX-License-Identifier: Apache-2.0

//! OTLP/gRPC listener through the real gateway (#112): the same requests
//! sent over gRPC and over HTTP give the same evidence; logs work over gRPC;
//! authentication, compression, limits and unknown methods behave as the
//! OTLP specification says.

#![allow(clippy::unwrap_used, clippy::expect_used, clippy::panic)]

mod common;

use std::path::{Path, PathBuf};

use common::{start_gateway, GatewayOptions, TestGateway};
use http::uri::PathAndQuery;
use prost::Message;
use serde_json::{Map, Value};
use tonic::codec::CompressionEncoding;
use tonic::metadata::MetadataValue;
use tonic::Code;
use undenia_format::{Event, Kind, Status};
use undenia_gateway::otlp::grpc::{RawCodec, LOGS_METHOD, METRICS_METHOD, TRACES_METHOD};
use undenia_gateway::otlp::proto::{
    ExportLogsServiceRequest, ExportLogsServiceResponse, ExportTraceServiceRequest,
    ExportTraceServiceResponse,
};

fn files(dir: &str) -> Vec<PathBuf> {
    let base = Path::new(env!("CARGO_MANIFEST_DIR"))
        .join("tests/fixtures")
        .join(dir);
    let mut v: Vec<_> = std::fs::read_dir(&base)
        .unwrap()
        .map(|e| e.unwrap().path())
        .filter(|p| p.extension().is_some_and(|x| x == "pb"))
        .collect();
    v.sort();
    v
}

fn merged(dir: &str) -> ExportTraceServiceRequest {
    let mut out = ExportTraceServiceRequest::default();
    for f in files(&format!("otlp/{dir}")) {
        let r = ExportTraceServiceRequest::decode(std::fs::read(f).unwrap().as_slice()).unwrap();
        out.resource_spans.extend(r.resource_spans);
    }
    out
}

async fn channel(gw: &TestGateway) -> tonic::transport::Channel {
    tonic::transport::Channel::from_shared(format!("http://{}", gw.grpc_addr.unwrap()))
        .unwrap()
        .connect()
        .await
        .unwrap()
}

fn with_token<T>(msg: T, token: &str) -> tonic::Request<T> {
    let mut r = tonic::Request::new(msg);
    r.metadata_mut().insert(
        "authorization",
        MetadataValue::try_from(format!("Bearer {token}")).unwrap(),
    );
    r
}

async fn export_traces(
    gw: &TestGateway,
    token: &str,
    req: ExportTraceServiceRequest,
    gzip: bool,
) -> Result<ExportTraceServiceResponse, tonic::Status> {
    let mut grpc = tonic::client::Grpc::new(channel(gw).await);
    if gzip {
        grpc = grpc.send_compressed(CompressionEncoding::Gzip);
    }
    grpc.ready().await.unwrap();
    let codec =
        tonic_prost::ProstCodec::<ExportTraceServiceRequest, ExportTraceServiceResponse>::default();
    grpc.unary(
        with_token(req, token),
        PathAndQuery::from_static(TRACES_METHOD),
        codec,
    )
    .await
    .map(tonic::Response::into_inner)
}

async fn export_logs(
    gw: &TestGateway,
    token: &str,
    req: ExportLogsServiceRequest,
) -> Result<ExportLogsServiceResponse, tonic::Status> {
    let mut grpc = tonic::client::Grpc::new(channel(gw).await);
    grpc.ready().await.unwrap();
    let codec =
        tonic_prost::ProstCodec::<ExportLogsServiceRequest, ExportLogsServiceResponse>::default();
    grpc.unary(
        with_token(req, token),
        PathAndQuery::from_static(LOGS_METHOD),
        codec,
    )
    .await
    .map(tonic::Response::into_inner)
}

async fn raw(
    gw: &TestGateway,
    token: &str,
    path: &'static str,
    body: Vec<u8>,
) -> Result<bytes::Bytes, tonic::Status> {
    let mut grpc = tonic::client::Grpc::new(channel(gw).await);
    grpc.ready().await.unwrap();
    grpc.unary(
        with_token(body, token),
        PathAndQuery::from_static(path),
        RawCodec,
    )
    .await
    .map(tonic::Response::into_inner)
}

/// Bytes of a metrics request, under the message size limit (never decoded).
fn big_metrics() -> Vec<u8> {
    vec![0x0a; 2048]
}

fn mine<'a>(events: &'a [Event], agent: &str) -> Vec<&'a Event> {
    events
        .iter()
        .filter(|e| e.agent.id == agent && e.data["source"] == "declared")
        .collect()
}

fn sorted_data(events: &[&Event]) -> Vec<(String, Map<String, Value>)> {
    let mut v: Vec<_> = events
        .iter()
        .map(|e| (e.kind.as_str().to_owned(), e.data.clone()))
        .collect();
    v.sort_by_key(|(k, d)| format!("{}{k}", d["span_id"]));
    v
}

#[tokio::test]
async fn grpc_gives_the_same_evidence_as_http() {
    let gw = start_gateway(GatewayOptions {
        grpc: true,
        ..GatewayOptions::default()
    })
    .await;
    let over_grpc = gw.token("over-grpc", 600);
    let over_http = gw.token("over-http", 600);
    for (i, src) in [
        "python-openai-v2-latest",
        "pydantic-ai",
        "openinference-openai",
        "vercel-ai-genai",
        "strands",
        "agent-framework",
    ]
    .iter()
    .enumerate()
    {
        let req = merged(src);
        let resp = export_traces(&gw, &over_grpc, req.clone(), i % 2 == 0)
            .await
            .unwrap();
        assert!(resp.partial_success.is_none(), "{src}");
        let r = reqwest::Client::builder()
            .no_proxy()
            .build()
            .unwrap()
            .post(gw.url("/v1/otlp/traces"))
            .bearer_auth(&over_http)
            .header("content-type", "application/x-protobuf")
            .body(req.encode_to_vec())
            .send()
            .await
            .unwrap();
        assert_eq!(r.status(), 200);
    }
    let (report, events) = gw.stop_and_verify().await;
    assert_eq!(report.status, Status::Intact);
    let g = mine(&events, "over-grpc");
    let h = mine(&events, "over-http");
    assert!(g.len() > 20);
    assert_eq!(sorted_data(&g), sorted_data(&h));
}

#[tokio::test]
async fn grpc_logs_are_attached() {
    let gw = start_gateway(GatewayOptions {
        grpc: true,
        ..GatewayOptions::default()
    })
    .await;
    let token = gw.token("grpc-logs", 600);
    for f in files("otlp-logs/python-openai-v2-logs") {
        let req = ExportLogsServiceRequest::decode(std::fs::read(f).unwrap().as_slice()).unwrap();
        let resp = export_logs(&gw, &token, req).await.unwrap();
        assert!(resp.partial_success.is_none());
    }
    export_traces(&gw, &token, merged("python-openai-v2-logs"), true)
        .await
        .unwrap();
    let (report, events) = gw.stop_and_verify().await;
    assert_eq!(report.status, Status::Intact);
    let m = mine(&events, "grpc-logs");
    let llm: Vec<_> = m
        .iter()
        .filter(|e| matches!(e.kind, Kind::LlmRequest | Kind::LlmResponse))
        .collect();
    assert_eq!(llm.len(), 4);
    assert!(llm.iter().all(|e| e.data["body_log_records"] == 1));
}

#[tokio::test]
async fn grpc_refusals_follow_otlp() {
    let gw = start_gateway(GatewayOptions {
        grpc: true,
        extra: "otlp:\n  max_body_bytes: 1024\n  max_decompressed_bytes: 4096\n",
        ..GatewayOptions::default()
    })
    .await;
    let token = gw.token("refusals", 600);
    let req = merged("python-openai-v2-latest");
    // No token, a bad token.
    for t in ["", "not-a-token"] {
        let e = export_traces(&gw, t, ExportTraceServiceRequest::default(), false)
            .await
            .unwrap_err();
        assert_eq!(e.code(), Code::Unauthenticated, "{t:?}");
    }
    // Malformed message: not retried.
    let e = raw(&gw, &token, TRACES_METHOD, vec![0xff, 0xff])
        .await
        .unwrap_err();
    assert_eq!(e.code(), Code::InvalidArgument);
    let e = raw(&gw, &token, LOGS_METHOD, vec![0xff, 0xff])
        .await
        .unwrap_err();
    assert_eq!(e.code(), Code::InvalidArgument);
    // Larger than the decompressed limit.
    let big = req.encode_to_vec();
    assert!(big.len() > 4096);
    let e = raw(&gw, &token, TRACES_METHOD, big).await.unwrap_err();
    assert_eq!(e.code(), Code::InvalidArgument, "{e:?}");
    // Unknown method.
    let e = raw(
        &gw,
        &token,
        "/opentelemetry.proto.collector.profiles.v1development.ProfilesService/Export",
        vec![],
    )
    .await
    .unwrap_err();
    assert_eq!(e.code(), Code::Unimplemented);
    // Metrics: authenticated, then accepted and dropped undecoded (#151).
    let e = raw(&gw, "", METRICS_METHOD, vec![]).await.unwrap_err();
    assert_eq!(e.code(), Code::Unauthenticated);
    for body in [vec![], vec![0xff, 0xff], big_metrics()] {
        let ok = raw(&gw, &token, METRICS_METHOD, body).await.unwrap();
        assert!(ok.is_empty());
    }
    // An empty request is fine.
    let ok = raw(&gw, &token, TRACES_METHOD, vec![]).await.unwrap();
    assert!(ok.is_empty());
    let (report, _) = gw.stop_and_verify().await;
    assert_eq!(report.status, Status::Intact);
}
