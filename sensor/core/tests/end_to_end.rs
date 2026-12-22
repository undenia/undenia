// SPDX-License-Identifier: Apache-2.0

//! End-to-end tests of the userspace sensor: simulated capture and SDK
//! client -> pipeline -> encrypted journal -> uploader -> export file or
//! gRPC ingestion -> reference verifier.

#![cfg(unix)]
#![allow(clippy::unwrap_used, clippy::expect_used, clippy::panic, missing_docs)]

mod common;

use std::path::Path;
use std::pin::Pin;
use std::sync::{Arc, Mutex};
use std::time::Duration;

use common::*;
use tokio::io::{AsyncBufReadExt, AsyncWriteExt, BufReader};
use tokio_stream::{Stream, StreamExt};
use undenia_sensor_core::config::Config;
use undenia_sensor_core::pipeline::PipelineConfig;
use undenia_sensor_core::runtime::{self, Running, StartArgs};
use undenia_sensor_core::stats::Stats;
use undenia_sensor_core::transport::proto::ingest_server::{Ingest, IngestServer};
use undenia_sensor_core::transport::proto::{Batch, BatchAck};
use undenia_sensor_core::undenia_format::{Event, Status};
use undenia_sensor_core::uploader::UploaderConfig;

fn config(base: &Path, upload: &str) -> Config {
    use std::os::unix::fs::MetadataExt;
    let gid = std::fs::metadata(base).unwrap().gid();
    let text = format!(
        r#"
[sensor]
state_dir = "{base}/state"
host = "e2e"

[upload]
{upload}

[sdk]
socket = "{base}/run/sdk.sock"
group = "{gid}"
"#,
        base = base.display()
    );
    Config::parse(&text).unwrap()
}

fn fast_uploader() -> UploaderConfig {
    UploaderConfig {
        batch_max_events: 7,
        max_in_flight: 50,
        backoff_min: Duration::from_millis(50),
        backoff_max: Duration::from_millis(200),
        timeout: Duration::from_secs(5),
        drain_timeout: Duration::from_secs(5),
    }
}

fn pipeline_cfg() -> PipelineConfig {
    PipelineConfig {
        checkpoint_every_events: 4,
        checkpoint_every: Duration::from_millis(200),
        host: "e2e".into(),
        ..PipelineConfig::default()
    }
}

fn start(cfg: &Config) -> Running {
    let sensor = runtime::load_identity(cfg, true).unwrap();
    let secrets = runtime::load_secrets(cfg, true).unwrap();
    let transport = runtime::build_transport(cfg, sensor).unwrap();
    let listeners = runtime::bind_listeners(cfg).unwrap();
    runtime::start(StartArgs {
        config: cfg.clone(),
        sensor,
        secrets,
        transport,
        listeners,
        os: "linux-test".into(),
        uploader: Some(fast_uploader()),
        pipeline: Some(pipeline_cfg()),
        capture_mode: None,
    })
    .unwrap()
}

async fn sdk_roundtrip(path: &Path, lines: &[&str]) -> Vec<String> {
    let s = tokio::net::UnixStream::connect(path).await.unwrap();
    let (r, mut w) = s.into_split();
    let mut r = BufReader::new(r).lines();
    let mut out = Vec::new();
    for l in lines {
        w.write_all(l.as_bytes()).await.unwrap();
        w.write_all(b"\n").await.unwrap();
        out.push(r.next_line().await.unwrap().unwrap());
    }
    out
}

async fn wait_acked(r: &Running) {
    for _ in 0..200 {
        let head = Stats::get(&r.stats.head_seq);
        if head != undenia_sensor_core::stats::NONE && Stats::get(&r.stats.acked_seq) == head {
            return;
        }
        tokio::time::sleep(Duration::from_millis(25)).await;
    }
    panic!("upload did not catch up");
}

#[tokio::test(flavor = "multi_thread", worker_threads = 2)]
async fn file_export_verifies_across_restarts() {
    let tmp = tempfile::tempdir().unwrap();
    let base = tmp.path();
    let export_dir = base.join("export");
    let cfg = config(
        base,
        &format!("mode = \"file\"\ndir = \"{}\"", export_dir.display()),
    );

    let running = start(&cfg);
    let sender = running.sender();
    for o in observed(scenario()) {
        assert!(sender.send(o));
    }
    let socket = cfg.sdk.socket.clone();
    {
        use std::os::unix::fs::PermissionsExt;
        let mode = std::fs::metadata(&socket).unwrap().permissions().mode();
        assert_eq!(mode & 0o777, 0o660);
    }
    let replies = sdk_roundtrip(
        &socket,
        &[
            r#"{"kind":"llm.request","data":{"provider":"anthropic","model":"m","request_id":"r1","body_sha256":"x","tokens_in":10,"tokens_out":0}}"#,
            r#"{"kind":"process.exec","data":{}}"#,
            "garbage",
        ],
    )
    .await;
    assert_eq!(replies[0], r#"{"ok":true}"#);
    assert!(replies[1].contains("\"ok\":false"));
    assert!(replies[2].contains("\"ok\":false"));
    // SDK clients write their batch and close without reading answers.
    {
        use std::io::Write;
        let mut c = std::os::unix::net::UnixStream::connect(&socket).unwrap();
        for i in 0..3 {
            let line = format!(
                r#"{{"v":1,"type":"declared","id":"id-{i}","time":"2026-12-08T16:21:00.000000000Z","kind":"mcp.call","agent":{{"id":"a","name":"Bot"}},"data":{{"server":"fs","tool":"read","call_id":"{i}"}},"sdk":{{"name":"undenia-python","version":"0.1.0"}}}}"#
            );
            c.write_all(line.as_bytes()).unwrap();
            c.write_all(b"\n").unwrap();
        }
    }
    tokio::time::sleep(Duration::from_millis(400)).await;
    wait_acked(&running).await;
    let sensor = running.sensor;
    running.stop("test").await.unwrap();
    assert!(!socket.exists());

    let path = export_dir.join(format!("{sensor}.jsonl"));
    let export = std::fs::read(&path).unwrap();
    let report = verify(&export);
    assert_eq!(report.status, Status::Intact, "{report:?}");
    let lines = records(&export);
    let llm = events_of_kind(&lines, "llm.request");
    assert_eq!(llm.len(), 1);
    assert_eq!(llm[0]["data"]["peer_pid"], std::process::id());
    let mcp = events_of_kind(&lines, "mcp.call");
    assert_eq!(mcp.len(), 3);
    assert_eq!(mcp[2]["data"]["declared_id"], "id-2");
    assert_eq!(mcp[0]["agent"]["name"], "Bot");
    assert_eq!(events_of_kind(&lines, "process.exec").len(), 3);
    assert_eq!(lines.last().unwrap()["type"], "checkpoint");

    // Restart: the chain continues in the same export, no duplicates, no gap.
    let running = start(&cfg);
    assert_eq!(running.sensor, sensor);
    let sender = running.sender();
    for o in observed(vec![
        exec(500, 1, "/usr/bin/aider", &["aider"]),
        Capture::Exit {
            pid: 500,
            code: Some(1),
        },
    ]) {
        sender.send(o);
    }
    tokio::time::sleep(Duration::from_millis(400)).await;
    wait_acked(&running).await;
    running.stop("test").await.unwrap();
    let export = std::fs::read(&path).unwrap();
    let report = verify(&export);
    assert_eq!(report.status, Status::Intact, "{report:?}");
    let lines = records(&export);
    assert_eq!(events_of_kind(&lines, "sensor.started").len(), 2);
    assert_eq!(events_of_kind(&lines, "sensor.gap").len(), 0);
    let seqs: Vec<u64> = lines
        .iter()
        .filter(|l| l["seq"].is_u64() && l["type"].is_null())
        .map(|l| l["seq"].as_u64().unwrap())
        .collect();
    assert!(seqs.windows(2).all(|w| w[1] == w[0] + 1));
}

use undenia_sensor_core::model::Capture;

/// A minimal ingestion service: stores the chain in memory, answers the
/// hello with its position, and can pretend to be ahead of the sensor.
#[derive(Clone, Default)]
struct MockIngest {
    lines: Arc<Mutex<Vec<Vec<u8>>>>,
    stored: Arc<Mutex<Option<u64>>>,
    batches: Arc<Mutex<u64>>,
    /// Retransmitted events received.
    duplicates: Arc<Mutex<u64>>,
    /// Behave like a service that predates `BatchAck.has_stored`.
    legacy: bool,
    /// Store nothing and always answer `stored_seq = 0` without
    /// `has_stored` (a service that accepted nothing).
    black_hole: bool,
}

type AckStream = Pin<Box<dyn Stream<Item = Result<BatchAck, tonic::Status>> + Send>>;

#[tonic::async_trait]
impl Ingest for MockIngest {
    type SendStream = AckStream;

    async fn send(
        &self,
        req: tonic::Request<tonic::Streaming<Batch>>,
    ) -> Result<tonic::Response<AckStream>, tonic::Status> {
        let mut input = req.into_inner();
        let this = self.clone();
        let out = async_stream_from(move |tx| async move {
            while let Some(Ok(b)) = input.next().await {
                *this.batches.lock().unwrap() += 1;
                if this.black_hole {
                    if tx.send(Ok(BatchAck::default())).await.is_err() {
                        break;
                    }
                    continue;
                }
                {
                    let mut stored = this.stored.lock().unwrap();
                    let mut lines = this.lines.lock().unwrap();
                    for e in &b.events {
                        let ev = Event::parse(&e.event_jcs).unwrap();
                        if stored.is_some_and(|s| ev.seq <= s) {
                            *this.duplicates.lock().unwrap() += 1;
                            continue; // duplicate
                        }
                        assert_eq!(
                            ev.seq,
                            stored.map_or(0, |s| s + 1),
                            "events must arrive in order"
                        );
                        lines.push(e.event_jcs.clone());
                        *stored = Some(ev.seq);
                    }
                    for c in &b.checkpoints {
                        lines.push(c.checkpoint_jcs.clone());
                    }
                }
                let stored = *this.stored.lock().unwrap();
                let ack = BatchAck {
                    stored_seq: stored.unwrap_or(0),
                    has_stored: stored.is_some() && !this.legacy,
                };
                if tx.send(Ok(ack)).await.is_err() {
                    break;
                }
            }
        });
        Ok(tonic::Response::new(out))
    }
}

fn async_stream_from<F, Fut>(f: F) -> AckStream
where
    F: FnOnce(tokio::sync::mpsc::Sender<Result<BatchAck, tonic::Status>>) -> Fut,
    Fut: std::future::Future<Output = ()> + Send + 'static,
{
    let (tx, rx) = tokio::sync::mpsc::channel(16);
    tokio::spawn(f(tx));
    Box::pin(tokio_stream::wrappers::ReceiverStream::new(rx))
}

async fn serve(mock: MockIngest) -> (String, tokio::sync::oneshot::Sender<()>) {
    let l = tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
    let addr = l.local_addr().unwrap();
    let (tx, rx) = tokio::sync::oneshot::channel::<()>();
    tokio::spawn(async move {
        tonic::transport::Server::builder()
            .add_service(IngestServer::new(mock))
            .serve_with_incoming_shutdown(
                tokio_stream::wrappers::TcpListenerStream::new(l),
                async {
                    let _ = rx.await;
                },
            )
            .await
            .unwrap();
    });
    (format!("http://{addr}"), tx)
}

#[tokio::test(flavor = "multi_thread", worker_threads = 2)]
async fn grpc_upload_resumes_from_stored_seq() {
    let tmp = tempfile::tempdir().unwrap();
    let base = tmp.path();
    let mock = MockIngest::default();
    let (url, stop_server) = serve(mock.clone()).await;
    let cfg = config(base, &format!("mode = \"community\"\nendpoint = \"{url}\""));

    let running = start(&cfg);
    let sender = running.sender();
    for o in observed(scenario()) {
        sender.send(o);
    }
    tokio::time::sleep(Duration::from_millis(400)).await;
    wait_acked(&running).await;
    running.stop("test").await.unwrap();
    let first_len = mock.lines.lock().unwrap().len();
    let export: Vec<u8> = mock
        .lines
        .lock()
        .unwrap()
        .iter()
        .flat_map(|l| l.iter().copied().chain(*b"\n"))
        .collect();
    assert_eq!(verify(&export).status, Status::Intact);
    assert!(*mock.batches.lock().unwrap() >= 3, "small batches expected");

    // Server down: events stay in the buffer; then the server returns and
    // the sensor resumes exactly after the stored position.
    let _ = stop_server.send(());
    tokio::time::sleep(Duration::from_millis(100)).await;
    let running = start(&cfg);
    let sender = running.sender();
    for o in observed(vec![
        exec(700, 1, "/usr/bin/gemini", &["gemini"]),
        connect(700, 443),
    ]) {
        sender.send(o);
    }
    tokio::time::sleep(Duration::from_millis(500)).await;
    assert!(Stats::get(&running.stats.upload_errors) > 0);
    let sensor = running.sensor;
    running.stop("test").await.unwrap();

    // New server instance with the same stored state, on a new port.
    let (url2, stop2) = serve(mock.clone()).await;
    let cfg2 = config(
        base,
        &format!("mode = \"community\"\nendpoint = \"{url2}\""),
    );
    let running = start(&cfg2);
    assert_eq!(running.sensor, sensor);
    tokio::time::sleep(Duration::from_millis(300)).await;
    wait_acked(&running).await;
    running.stop("test").await.unwrap();
    let _ = stop2.send(());
    let lines = mock.lines.lock().unwrap().clone();
    assert!(lines.len() > first_len);
    let export: Vec<u8> = lines
        .iter()
        .flat_map(|l| l.iter().copied().chain(*b"\n"))
        .collect();
    let report = verify(&export);
    assert_eq!(report.status, Status::Intact, "{report:?}");
    let recs = records(&export);
    assert_eq!(events_of_kind(&recs, "sensor.started").len(), 3);
}

#[tokio::test(flavor = "multi_thread", worker_threads = 2)]
async fn grpc_server_ahead_of_sensor_is_refused() {
    let tmp = tempfile::tempdir().unwrap();
    let base = tmp.path();
    let mock = MockIngest::default();
    *mock.stored.lock().unwrap() = Some(1_000_000);
    let (url, stop) = serve(mock.clone()).await;
    let cfg = config(base, &format!("mode = \"community\"\nendpoint = \"{url}\""));
    let running = start(&cfg);
    tokio::time::sleep(Duration::from_millis(500)).await;
    assert!(Stats::get(&running.stats.upload_errors) > 0);
    assert_eq!(
        Stats::get(&running.stats.acked_seq),
        undenia_sensor_core::stats::NONE
    );
    let journal = running.journal.clone();
    running.stop("test").await.unwrap();
    let _ = stop.send(());
    // Nothing was sent past the hello, nothing was trimmed locally.
    assert!(mock.lines.lock().unwrap().is_empty());
    let export = export_journal(&journal);
    assert_eq!(verify(&export).status, Status::Intact);
}

/// With `has_stored`, a service holding only event 0 is not sent it again;
/// a service that predates it gets event 0 again and deduplicates it.
#[tokio::test(flavor = "multi_thread", worker_threads = 2)]
async fn grpc_has_stored_disambiguates_position_zero() {
    for legacy in [false, true] {
        let tmp = tempfile::tempdir().unwrap();
        let base = tmp.path();
        let mock = MockIngest {
            legacy,
            ..MockIngest::default()
        };
        *mock.stored.lock().unwrap() = Some(0);
        let (url, stop) = serve(mock.clone()).await;
        let cfg = config(base, &format!("mode = \"community\"\nendpoint = \"{url}\""));
        let running = start(&cfg);
        // More events than event 0: with a legacy service, event 0 alone
        // is never acknowledged (its answer is ambiguous).
        let sender = running.sender();
        for o in observed(scenario()) {
            sender.send(o);
        }
        tokio::time::sleep(Duration::from_millis(300)).await;
        wait_acked(&running).await;
        assert_eq!(Stats::get(&running.stats.upload_errors), 0);
        running.stop("test").await.unwrap();
        let _ = stop.send(());
        let dups = *mock.duplicates.lock().unwrap();
        assert_eq!(dups, u64::from(legacy), "legacy = {legacy}");
    }
}

/// An ambiguous `stored_seq = 0` (no `has_stored`) never trims the journal:
/// the service may have stored nothing.
#[tokio::test(flavor = "multi_thread", worker_threads = 2)]
async fn grpc_ambiguous_zero_never_acknowledges() {
    let tmp = tempfile::tempdir().unwrap();
    let base = tmp.path();
    let mock = MockIngest {
        black_hole: true,
        ..MockIngest::default()
    };
    let (url, stop) = serve(mock.clone()).await;
    let cfg = config(base, &format!("mode = \"community\"\nendpoint = \"{url}\""));
    let running = start(&cfg);
    let sender = running.sender();
    for o in observed(scenario()) {
        sender.send(o);
    }
    tokio::time::sleep(Duration::from_millis(800)).await;
    assert!(*mock.batches.lock().unwrap() >= 2, "events were sent");
    assert_eq!(
        Stats::get(&running.stats.acked_seq),
        undenia_sensor_core::stats::NONE
    );
    let journal = running.journal.clone();
    running.stop("test").await.unwrap();
    let _ = stop.send(());
    assert_eq!(journal.lock().unwrap().acked(), None);
    // Everything is still in the local buffer.
    let export = export_journal(&journal);
    assert_eq!(verify(&export).status, Status::Intact);
}
