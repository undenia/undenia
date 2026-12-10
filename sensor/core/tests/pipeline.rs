// SPDX-License-Identifier: Apache-2.0

//! Pipeline tests with a simulated capture source: attribution, filtering,
//! masking, checkpoints, losses and crash recovery, each checked with the
//! reference verifier.

#![allow(clippy::unwrap_used, clippy::expect_used, clippy::panic, missing_docs)]

mod common;

use std::sync::atomic::AtomicU64;
use std::sync::{Arc, Mutex};
use std::time::Duration;

use common::*;
use ed25519_dalek::SigningKey;
use undenia_sensor_core::journal::{Journal, JournalKey, JournalLimits};
use undenia_sensor_core::keys::FileSigner;
use undenia_sensor_core::pipeline::{CaptureSender, Msg, Pipeline, PipelineConfig};
use undenia_sensor_core::rules::RuleSet;
use undenia_sensor_core::stats::Stats;
use undenia_sensor_core::tracker::ProcessTracker;
use undenia_sensor_core::undenia_format::{FindingCode, Status, Uuid7};

fn sid() -> String {
    undenia_sensor_core::ids::session_id()
}

struct Harness {
    _tmp: tempfile::TempDir,
    dir: std::path::PathBuf,
    journal: Arc<Mutex<Journal>>,
    stats: Arc<Stats>,
    lost: Arc<AtomicU64>,
    pipeline: Pipeline,
}

fn cfg() -> PipelineConfig {
    PipelineConfig {
        checkpoint_every_events: 5,
        checkpoint_every: Duration::from_secs(10),
        health_every: Duration::from_secs(30),
        host: "test-host".into(),
        exclude_path_prefixes: vec!["/proc/self/".into()],
        protected_paths: vec!["/etc/undenia/".into()],
        sensor_pid: 999_999,
        ..PipelineConfig::default()
    }
}

fn limits() -> JournalLimits {
    JournalLimits {
        max_bytes: 1 << 20,
        segment_bytes: 16 * 1024,
        reserve_bytes: 64 * 1024,
    }
}

fn sensor() -> Uuid7 {
    Uuid7::from_parts(1_765_000_000_000, [9; 10])
}

fn signer() -> Arc<FileSigner> {
    Arc::new(FileSigner::from_key(SigningKey::from_bytes(&[5; 32])))
}

fn open(tmp: tempfile::TempDir, dir: std::path::PathBuf, limits: JournalLimits) -> Harness {
    open_cfg(tmp, dir, limits, cfg())
}

fn open_cfg(
    tmp: tempfile::TempDir,
    dir: std::path::PathBuf,
    limits: JournalLimits,
    config: PipelineConfig,
) -> Harness {
    let (j, rec) = Journal::open(&dir, &JournalKey::from_bytes([1; 32]), limits).unwrap();
    let journal = Arc::new(Mutex::new(j));
    let stats = Arc::new(Stats::new());
    let lost = Arc::new(AtomicU64::new(0));
    let tracker = ProcessTracker::new(RuleSet::with_builtin(vec![], true).unwrap(), 1000, sid);
    let pipeline = Pipeline::start(
        config,
        sensor(),
        journal.clone(),
        &rec,
        signer(),
        tracker,
        stats.clone(),
        lost.clone(),
        ts(0),
        0,
    )
    .unwrap();
    Harness {
        _tmp: tmp,
        dir,
        journal,
        stats,
        lost,
        pipeline,
    }
}

fn harness() -> Harness {
    let tmp = tempfile::tempdir().unwrap();
    let dir = tmp.path().join("buffer");
    open(tmp, dir, limits())
}

#[test]
fn records_only_agents_and_verifies_intact() {
    let mut h = harness();
    for (i, o) in observed(scenario()).into_iter().enumerate() {
        h.pipeline.handle(o, i as u64).unwrap();
    }
    h.pipeline.shutdown("test", ts(1_000_000), 100).unwrap();
    let export = export_journal(&h.journal);
    let report = verify(&export);
    assert_eq!(report.status, Status::Intact, "{report:?}");

    let lines = records(&export);
    let execs = events_of_kind(&lines, "process.exec");
    let paths: Vec<&str> = execs
        .iter()
        .map(|e| e["data"]["path"].as_str().unwrap())
        .collect();
    assert_eq!(paths, ["/usr/local/bin/claude", "/usr/bin/git", "/bin/rm"]);
    // Everything belongs to one agent session.
    let agent = execs[0]["agent"]["id"].as_str().unwrap();
    assert!(agent.starts_with("claude-code:"));
    assert!(execs.iter().all(|e| e["agent"]["id"] == agent));
    assert_eq!(execs[0]["data"]["agent_root"], true);
    assert_eq!(execs[1]["data"]["agent_root"], false);
    // Secrets are masked.
    let text = String::from_utf8_lossy(&export);
    assert!(!text.contains("sk-ant-0123456789abcdef"));
    assert!(!text.contains("hunter2"));
    // Noise and excluded paths are absent.
    assert!(!text.contains("bash_history"));
    assert!(!text.contains("cron"));
    assert!(!text.contains("/proc/self/status"));
    assert_eq!(events_of_kind(&lines, "net.connect").len(), 1);
    assert_eq!(events_of_kind(&lines, "file.delete").len(), 1);
    let ren = events_of_kind(&lines, "file.rename");
    assert_eq!(ren[0]["data"]["new_path"], "/home/dev/project/b.rs");
    assert_eq!(events_of_kind(&lines, "process.exit").len(), 3);
    assert_eq!(events_of_kind(&lines, "sensor.started").len(), 1);
    assert_eq!(events_of_kind(&lines, "sensor.stopped").len(), 1);
    // A checkpoint at least every 5 events, and the last line is one.
    let checkpoints: Vec<_> = lines.iter().filter(|l| l["type"] == "checkpoint").collect();
    assert!(checkpoints.len() >= 3);
    assert_eq!(lines.last().unwrap()["type"], "checkpoint");
    let mut since = 0;
    for l in &lines {
        if l["type"] == "checkpoint" {
            since = 0;
        } else {
            since += 1;
            assert!(since <= 5);
        }
    }
    assert!(undenia_sensor_core::stats::Stats::get(&h.stats.filtered) >= 6);
}

#[test]
fn time_based_checkpoint() {
    let mut h = harness();
    h.pipeline
        .handle(
            observed(vec![exec(10, 1, "/usr/bin/codex", &["codex"])]).remove(0),
            1,
        )
        .unwrap();
    let before = Stats::get(&h.stats.checkpoints);
    h.pipeline.tick(ts(5), 5_000).unwrap();
    assert_eq!(Stats::get(&h.stats.checkpoints), before);
    h.pipeline.tick(ts(10), 10_001).unwrap();
    assert_eq!(Stats::get(&h.stats.checkpoints), before + 1);
    // No new event: no new checkpoint.
    h.pipeline.tick(ts(20), 20_002).unwrap();
    assert_eq!(Stats::get(&h.stats.checkpoints), before + 1);
    let report = verify(&export_journal(&h.journal));
    assert_eq!(report.status, Status::Intact);
}

#[test]
fn heartbeat_and_losses_are_recorded() {
    let mut h = harness();
    h.lost.fetch_add(7, std::sync::atomic::Ordering::Relaxed);
    h.pipeline.tick(ts(1), 31_000).unwrap();
    h.pipeline.shutdown("test", ts(2), 31_001).unwrap();
    let export = export_journal(&h.journal);
    let lines = records(&export);
    let gaps = events_of_kind(&lines, "sensor.gap");
    assert_eq!(gaps.len(), 1);
    assert_eq!(gaps[0]["data"]["lost"], 7);
    assert_eq!(gaps[0]["data"]["reason"], "buffer_overflow");
    assert_eq!(gaps[0]["data"]["from_seq"], gaps[0]["seq"]);
    let health = events_of_kind(&lines, "sensor.health");
    assert_eq!(health.len(), 1);
    for k in ["cpu_pct_x100", "rss_bytes", "buffer_bytes", "send_lag_ms"] {
        assert!(health[0]["data"][k].is_u64(), "{k}");
    }
    let report = verify(&export);
    assert_eq!(report.status, Status::Incomplete);
    assert!(report
        .findings
        .iter()
        .all(|f| f.code == FindingCode::DeclaredGap));
}

#[test]
fn capture_mode_is_omitted_when_not_reported() {
    let mut h = harness();
    h.pipeline.tick(ts(1), 31_000).unwrap();
    h.pipeline.shutdown("test", ts(2), 31_001).unwrap();
    let lines = records(&export_journal(&h.journal));
    for kind in ["sensor.started", "sensor.health", "sensor.stopped"] {
        let e = events_of_kind(&lines, kind);
        assert!(e[0]["data"].get("capture_mode").is_none(), "{kind}");
    }
    assert_eq!(h.stats.capture_mode(), None);
}

#[test]
fn capture_mode_is_recorded_and_changes_are_signed() {
    let tmp = tempfile::tempdir().unwrap();
    let dir = tmp.path().join("buffer");
    let mut h = open_cfg(
        tmp,
        dir,
        limits(),
        PipelineConfig {
            capture_mode: Some("etw+minifilter".into()),
            ..cfg()
        },
    );
    assert_eq!(h.stats.capture_mode().as_deref(), Some("etw+minifilter"));
    h.pipeline.tick(ts(1), 31_000).unwrap();
    // The driver goes away: one immediate health event describes the change.
    h.pipeline
        .handle_msg(
            Msg::CaptureMode {
                mode: "etw".into(),
                reason: "driver_disconnected\n".into(),
            },
            31_100,
        )
        .unwrap();
    assert_eq!(h.pipeline.capture_mode(), Some("etw"));
    assert_eq!(h.stats.capture_mode().as_deref(), Some("etw"));
    assert!(h
        .stats
        .render_prometheus()
        .contains("undenia_sensor_capture_mode{mode=\"etw\"} 1"));
    // Same mode again: nothing is written. Invalid mode: refused.
    h.pipeline
        .set_capture_mode("etw", "again", ts(3), 31_200)
        .unwrap();
    assert!(h
        .pipeline
        .set_capture_mode("ETW only", "x", ts(3), 31_200)
        .is_err());
    h.pipeline.tick(ts(4), 62_000).unwrap();
    h.pipeline.shutdown("test", ts(5), 62_001).unwrap();

    let export = export_journal(&h.journal);
    let lines = records(&export);
    assert_eq!(
        events_of_kind(&lines, "sensor.started")[0]["data"]["capture_mode"],
        "etw+minifilter"
    );
    let health = events_of_kind(&lines, "sensor.health");
    assert_eq!(health.len(), 3);
    assert_eq!(health[0]["data"]["capture_mode"], "etw+minifilter");
    assert!(health[0]["data"].get("previous_capture_mode").is_none());
    assert_eq!(health[1]["data"]["capture_mode"], "etw");
    assert_eq!(health[1]["data"]["previous_capture_mode"], "etw+minifilter");
    assert_eq!(
        health[1]["data"]["capture_mode_reason"],
        "driver_disconnected"
    );
    assert!(health[1]["data"]["rss_bytes"].is_u64());
    assert_eq!(health[2]["data"]["capture_mode"], "etw");
    assert!(health[2]["data"].get("capture_mode_reason").is_none());
    assert_eq!(
        events_of_kind(&lines, "sensor.stopped")[0]["data"]["capture_mode"],
        "etw"
    );
    assert_eq!(verify(&export).status, Status::Intact);
}

#[test]
fn best_effort_mode_marks_observed_events() {
    let tmp = tempfile::tempdir().unwrap();
    let dir = tmp.path().join("buffer");
    let mut h = open_cfg(
        tmp,
        dir,
        limits(),
        PipelineConfig {
            capture_mode: Some("userspace".into()),
            best_effort_modes: vec!["userspace".into()],
            ..cfg()
        },
    );
    assert!(h.pipeline.best_effort());
    assert!(h
        .stats
        .render_prometheus()
        .contains("undenia_sensor_capture_best_effort 1\n"));
    for (i, o) in observed(scenario()).into_iter().enumerate() {
        h.pipeline.handle(o, i as u64).unwrap();
    }
    h.pipeline
        .handle_msg(
            Msg::Observed(undenia_sensor_core::model::Observed {
                time: ts(500),
                capture: undenia_sensor_core::model::Capture::App(
                    undenia_sensor_core::model::AppEvent {
                        peer: undenia_sensor_core::model::PeerCred {
                            pid: None,
                            uid: 501,
                            gid: 20,
                        },
                        kind: undenia_sensor_core::undenia_format::Kind::LlmRequest,
                        data: serde_json::Map::new(),
                        agent_name: None,
                    },
                ),
            }),
            600,
        )
        .unwrap();
    h.pipeline.tick(ts(600), 31_000).unwrap();
    // The mode changes to one that is not best effort: marking stops.
    h.pipeline
        .set_capture_mode("endpoint-security", "test", ts(700), 31_100)
        .unwrap();
    assert!(!h.pipeline.best_effort());
    assert!(h
        .stats
        .render_prometheus()
        .contains("undenia_sensor_capture_best_effort 0\n"));
    h.pipeline.shutdown("test", ts(800), 31_200).unwrap();

    let export = export_journal(&h.journal);
    let report = verify(&export);
    assert_eq!(report.status, Status::Intact, "{report:?}");
    assert!(report.sensors[0].best_effort_events > 5);
    assert!(report
        .findings
        .iter()
        .any(|f| f.code == FindingCode::BestEffortCapture));
    let lines = records(&export);
    for kind in [
        "process.exec",
        "process.exit",
        "file.write",
        "file.delete",
        "net.connect",
    ] {
        for e in events_of_kind(&lines, kind) {
            assert_eq!(e["data"]["completeness"], "best_effort", "{kind}");
        }
    }
    assert_eq!(
        events_of_kind(&lines, "sensor.started")[0]["data"]["completeness"],
        "best_effort"
    );
    let health = events_of_kind(&lines, "sensor.health");
    assert_eq!(health[0]["data"]["completeness"], "best_effort");
    assert_eq!(health[0]["data"]["capture_mode"], "userspace");
    assert!(health[1]["data"].get("completeness").is_none());
    assert!(events_of_kind(&lines, "llm.request")[0]["data"]
        .get("completeness")
        .is_none());
    assert!(events_of_kind(&lines, "sensor.stopped")[0]["data"]
        .get("completeness")
        .is_none());
}

#[test]
fn modes_not_listed_are_not_marked() {
    let tmp = tempfile::tempdir().unwrap();
    let dir = tmp.path().join("buffer");
    let mut h = open_cfg(
        tmp,
        dir,
        limits(),
        PipelineConfig {
            capture_mode: Some("etw".into()),
            ..cfg()
        },
    );
    for (i, o) in observed(scenario()).into_iter().enumerate() {
        h.pipeline.handle(o, i as u64).unwrap();
    }
    h.pipeline.shutdown("test", ts(800), 100).unwrap();
    let export = export_journal(&h.journal);
    assert!(!String::from_utf8_lossy(&export).contains("completeness"));
    assert_eq!(verify(&export).sensors[0].best_effort_events, 0);
}

#[test]
fn capture_mode_message_through_the_queue() {
    let (sender, rx, _lost) = CaptureSender::channel(4);
    assert!(sender.capture_mode_changed("etw", "driver_disconnected"));
    assert!(!sender.capture_mode_changed("not valid", "x"));
    match rx.try_recv().unwrap() {
        Msg::CaptureMode { mode, reason } => {
            assert_eq!(mode, "etw");
            assert_eq!(reason, "driver_disconnected");
        }
        m => panic!("unexpected {m:?}"),
    }
    assert!(rx.try_recv().is_err());
    drop(rx);
    assert!(!sender.capture_mode_changed("etw", "x"));
}

#[test]
fn tampering_is_recorded() {
    let mut h = harness();
    let obs = observed(vec![
        exec(10, 1, "/usr/local/bin/claude", &["claude"]),
        file(
            10,
            undenia_sensor_core::model::FileAction::Write,
            "/etc/undenia/sensor.toml",
        ),
        undenia_sensor_core::model::Capture::Signal(undenia_sensor_core::model::SignalSent {
            sender_pid: 10,
            target_pid: 999_999,
            signal: 15,
        }),
        undenia_sensor_core::model::Capture::Signal(undenia_sensor_core::model::SignalSent {
            sender_pid: 10,
            target_pid: 4242,
            signal: 15,
        }),
    ]);
    for o in obs {
        h.pipeline.handle(o, 0).unwrap();
    }
    h.pipeline.shutdown("test", ts(9), 1).unwrap();
    let export = export_journal(&h.journal);
    let lines = records(&export);
    let t = events_of_kind(&lines, "sensor.tamper");
    assert_eq!(t.len(), 2);
    assert_eq!(t[0]["data"]["action"], "file");
    assert_eq!(t[1]["data"]["action"], "signal");
    assert!(t[1]["agent"]["id"]
        .as_str()
        .unwrap()
        .starts_with("claude-code:"));
    assert_eq!(verify(&export).status, Status::Intact);
}

#[test]
fn crash_recovery_declares_gap_and_continues_chain() {
    let mut h = harness();
    let obs = observed(scenario());
    for o in obs.iter().take(8).cloned() {
        h.pipeline.handle(o, 0).unwrap();
    }
    h.pipeline.tick(ts(1), 1).unwrap();
    // Crash: drop everything without shutdown.
    let Harness {
        _tmp,
        dir,
        pipeline,
        journal,
        ..
    } = h;
    drop(pipeline);
    drop(journal);
    let mut h = open(_tmp, dir, limits());
    for o in obs.iter().skip(8).cloned() {
        h.pipeline.handle(o, 0).unwrap();
    }
    h.pipeline.shutdown("test", ts(2), 2).unwrap();
    let export = export_journal(&h.journal);
    let lines = records(&export);
    let gaps = events_of_kind(&lines, "sensor.gap");
    assert_eq!(gaps.len(), 1);
    assert_eq!(gaps[0]["data"]["reason"], "crash");
    assert_eq!(events_of_kind(&lines, "sensor.started").len(), 2);
    let report = verify(&export);
    assert_eq!(report.status, Status::Incomplete, "{report:?}");
    assert!(report
        .findings
        .iter()
        .all(|f| f.code == FindingCode::DeclaredGap));
}

#[test]
fn full_buffer_drops_then_declares() {
    let tmp = tempfile::tempdir().unwrap();
    let dir = tmp.path().join("buffer");
    let small = JournalLimits {
        max_bytes: 64 * 1024,
        segment_bytes: 8 * 1024,
        reserve_bytes: 16 * 1024,
    };
    let mut h = open(tmp, dir, small);
    h.pipeline
        .handle(
            observed(vec![exec(10, 1, "/usr/local/bin/claude", &["claude"])]).remove(0),
            0,
        )
        .unwrap();
    for i in 0..2000u32 {
        let o = observed(vec![file(
            10,
            undenia_sensor_core::model::FileAction::Open,
            &format!("/src/file{i}.rs"),
        )])
        .remove(0);
        h.pipeline.handle(o, 0).unwrap();
    }
    let lost = Stats::get(&h.stats.lost);
    assert!(lost > 0);
    h.pipeline.tick(ts(3), 1).unwrap();
    h.pipeline.shutdown("test", ts(4), 2).unwrap();
    let export = export_journal(&h.journal);
    let lines = records(&export);
    let declared: u64 = events_of_kind(&lines, "sensor.gap")
        .iter()
        .map(|g| g["data"]["lost"].as_u64().unwrap())
        .sum();
    assert_eq!(declared, lost);
    assert_eq!(events_of_kind(&lines, "sensor.stopped").len(), 1);
    let report = verify(&export);
    assert_eq!(report.status, Status::Incomplete);
    assert!(report
        .findings
        .iter()
        .all(|f| f.code == FindingCode::DeclaredGap));
}
