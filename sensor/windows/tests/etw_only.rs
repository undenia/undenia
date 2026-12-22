// SPDX-License-Identifier: Apache-2.0

//! Integration tests of the ETW-only capture mode, on every platform: the
//! driver detection and supervision logic (`capture_mode`) drives the real
//! pipeline of the core (chain, signatures, encrypted journal), with a
//! simulated minifilter, and the result is checked with the reference
//! verifier.
//!
//! Scenarios: driver absent from the start; driver present then removed
//! (single reconnection attempt that fails); driver removed then back within
//! the reconnection delay.

#![allow(clippy::unwrap_used, clippy::expect_used, clippy::panic, missing_docs)]

use std::net::{IpAddr, Ipv4Addr};
use std::sync::mpsc::Receiver;
use std::sync::{Arc, Mutex};
use std::time::Duration;

use ed25519_dalek::SigningKey;
use serde_json::Value;
use undenia_sensor_core::journal::{Journal, JournalKey, JournalLimits};
use undenia_sensor_core::keys::FileSigner;
use undenia_sensor_core::model::{Capture, ExecInfo, NetConnect, NetProto, Observed};
use undenia_sensor_core::pipeline::{CaptureSender, Msg, Pipeline, PipelineConfig};
use undenia_sensor_core::rules::RuleSet;
use undenia_sensor_core::stats::Stats;
use undenia_sensor_core::tracker::ProcessTracker;
use undenia_sensor_core::undenia_format::{verify_export, Status, Timestamp, Uuid7, VerifyOptions};
use undenia_sensor_windows::capture_mode::{
    probe_at_start, CaptureMode, DriverPolicy, DriverProbe, DriverSupervisor, Retry, Startup,
    REASON_DISCONNECTED, REASON_RECONNECTED, RECONNECT_DELAY,
};

/// Simulated minifilter: loaded or not; counts connection attempts.
#[derive(Clone, Default)]
struct SimDriver {
    loaded: Arc<Mutex<bool>>,
    attempts: Arc<Mutex<u32>>,
}

impl SimDriver {
    fn set_loaded(&self, v: bool) {
        *self.loaded.lock().unwrap() = v;
    }
    fn attempts(&self) -> u32 {
        *self.attempts.lock().unwrap()
    }
}

impl DriverProbe for SimDriver {
    type Port = ();
    type Error = String;
    fn connect(&mut self) -> Result<Option<()>, String> {
        *self.attempts.lock().unwrap() += 1;
        Ok(self.loaded.lock().unwrap().then_some(()))
    }
}

const POLICY: DriverPolicy = DriverPolicy {
    enabled: true,
    required: false,
};

fn ts(n: u64) -> Timestamp {
    Timestamp::from_unix_nanos(1_765_000_000_000_000_000 + n).unwrap()
}

struct Sensor {
    _tmp: tempfile::TempDir,
    journal: Arc<Mutex<Journal>>,
    stats: Arc<Stats>,
    pipeline: Pipeline,
    sender: CaptureSender,
    rx: Receiver<Msg>,
}

impl Sensor {
    /// Starts the pipeline the way the service does: the capture mode comes
    /// from the detection at start.
    fn start(mode: CaptureMode) -> Self {
        let tmp = tempfile::tempdir().unwrap();
        let dir = tmp.path().join("buffer");
        let (j, rec) = Journal::open(
            &dir,
            &JournalKey::from_bytes([1; 32]),
            JournalLimits {
                max_bytes: 1 << 20,
                segment_bytes: 64 * 1024,
                reserve_bytes: 64 * 1024,
            },
        )
        .unwrap();
        let journal = Arc::new(Mutex::new(j));
        let stats = Arc::new(Stats::new());
        let (sender, rx, lost) = CaptureSender::channel(64);
        let pipeline = Pipeline::start(
            PipelineConfig {
                checkpoint_every_events: 5,
                checkpoint_every: Duration::from_secs(10),
                health_every: Duration::from_secs(30),
                host: "win-test".into(),
                os: "windows x86_64".into(),
                sensor_pid: 999_999,
                capture_mode: Some(mode.as_str().into()),
                ..PipelineConfig::default()
            },
            Uuid7::from_parts(1_765_000_000_000, [7; 10]),
            journal.clone(),
            &rec,
            Arc::new(FileSigner::from_key(SigningKey::from_bytes(&[3; 32]))),
            ProcessTracker::new(RuleSet::with_builtin(vec![], true).unwrap(), 1000, || {
                undenia_sensor_core::ids::session_id()
            }),
            stats.clone(),
            lost,
            ts(0),
            0,
        )
        .unwrap();
        Self {
            _tmp: tmp,
            journal,
            stats,
            pipeline,
            sender,
            rx,
        }
    }

    /// What ETW reports for an agent: an exec and a connection.
    fn capture_agent_activity(&self, pid: u32, n: u64) {
        assert!(self.sender.send(Observed {
            time: ts(n),
            capture: Capture::Exec(ExecInfo {
                pid,
                ppid: Some(4),
                uid: 1001,
                path: r"C:\Users\dev\AppData\Roaming\npm\claude.exe".into(),
                argv: vec!["claude".into(), "-p".into(), "fix".into()],
                argv_truncated: false,
                cwd: None,
                cgroup: None,
                preexisting: false,
            }),
        }));
        assert!(self.sender.send(Observed {
            time: ts(n + 1),
            capture: Capture::Net(NetConnect {
                pid,
                proto: NetProto::Tcp,
                dst_ip: IpAddr::V4(Ipv4Addr::new(192, 0, 2, 10)),
                dst_port: 443,
                dst_host: None,
            }),
        }));
    }

    /// Runs the pipeline over everything queued.
    fn drain(&mut self, mono_ms: u64) {
        while let Ok(m) = self.rx.try_recv() {
            self.pipeline.handle_msg(m, mono_ms).unwrap();
        }
    }

    fn finish(mut self, mono_ms: u64) -> (Vec<Value>, Status, Arc<Stats>) {
        self.drain(mono_ms);
        self.pipeline.tick(ts(mono_ms), mono_ms).unwrap();
        self.pipeline
            .shutdown("service_stop", ts(mono_ms + 1), mono_ms + 1)
            .unwrap();
        let mut j = self.journal.lock().unwrap();
        j.sync().unwrap();
        let mut c = j.start();
        let mut export = Vec::new();
        loop {
            let recs = j.read(&mut c, 1000, 1 << 24).unwrap();
            if recs.is_empty() {
                break;
            }
            for r in recs {
                export.extend_from_slice(r.jcs());
                export.push(b'\n');
            }
        }
        let status = verify_export(&export, VerifyOptions::default())
            .unwrap()
            .status;
        let lines = export
            .split(|&b| b == b'\n')
            .filter(|l| !l.is_empty())
            .map(|l| serde_json::from_slice(l).unwrap())
            .collect();
        (lines, status, self.stats.clone())
    }
}

fn of_kind<'a>(lines: &'a [Value], kind: &str) -> Vec<&'a Value> {
    lines.iter().filter(|v| v["kind"] == kind).collect()
}

/// Simulates the service main loop: a driver loss notification is turned
/// into a mode change in the chain.
fn on_lost(sup: &mut DriverSupervisor, sensor: &Sensor, now_ms: u64) {
    if let Some(c) = sup.on_driver_lost(now_ms) {
        assert!(sensor.sender.capture_mode_changed(c.to.as_str(), c.reason));
    }
}

#[test]
fn driver_absent_runs_etw_only_without_error() {
    let driver = SimDriver::default();
    let startup = probe_at_start(POLICY, &mut driver.clone()).unwrap();
    assert!(matches!(startup, Startup::EtwOnly(_)));
    let mode = startup.mode();
    assert_eq!(mode, CaptureMode::Etw);

    let mut sensor = Sensor::start(mode);
    let mut sup = DriverSupervisor::new(mode);
    sensor.capture_agent_activity(4242, 10);
    // An hour of service life: no reconnection attempt is ever made.
    for t in (0..3_600_000).step_by(60_000) {
        assert!(matches!(sup.poll(&mut driver.clone(), t), Retry::NotDue));
    }
    assert_eq!(driver.attempts(), 1, "only the detection at start");
    sensor.drain(1_000);
    assert_eq!(sensor.stats.capture_mode().as_deref(), Some("etw"));

    let (lines, status, stats) = sensor.finish(31_000);
    assert_eq!(status, Status::Intact);
    assert_eq!(
        of_kind(&lines, "sensor.started")[0]["data"]["capture_mode"],
        "etw"
    );
    let health = of_kind(&lines, "sensor.health");
    assert_eq!(health.len(), 1);
    assert_eq!(health[0]["data"]["capture_mode"], "etw");
    assert!(health[0]["data"].get("previous_capture_mode").is_none());
    assert_eq!(
        of_kind(&lines, "sensor.stopped")[0]["data"]["capture_mode"],
        "etw"
    );
    // Capture through ETW is unaffected.
    assert_eq!(of_kind(&lines, "process.exec").len(), 1);
    assert_eq!(of_kind(&lines, "net.connect").len(), 1);
    assert!(stats
        .render_prometheus()
        .contains("undenia_sensor_capture_mode{mode=\"etw\"} 1"));
    assert!(stats.status_json(0).contains("\"capture_mode\":\"etw\""));
}

#[test]
fn driver_present_then_removed_switches_to_etw_once() {
    let driver = SimDriver::default();
    driver.set_loaded(true);
    let startup = probe_at_start(POLICY, &mut driver.clone()).unwrap();
    let mode = startup.mode();
    assert_eq!(mode, CaptureMode::EtwMinifilter);

    let mut sensor = Sensor::start(mode);
    let mut sup = DriverSupervisor::new(mode);
    sensor.capture_agent_activity(100, 10);
    sensor.drain(1_000);
    assert_eq!(
        sensor.stats.capture_mode().as_deref(),
        Some("etw+minifilter")
    );

    // The driver is unloaded: the reader thread reports the closed port,
    // possibly more than once.
    driver.set_loaded(false);
    on_lost(&mut sup, &sensor, 5_000);
    on_lost(&mut sup, &sensor, 5_001);
    sensor.drain(5_002);
    assert_eq!(sensor.stats.capture_mode().as_deref(), Some("etw"));
    // ETW capture continues.
    sensor.capture_agent_activity(200, 20);
    // The single, bounded reconnection attempt.
    let due = 5_000 + RECONNECT_DELAY.as_millis() as u64;
    assert!(matches!(
        sup.poll(&mut driver.clone(), due - 1),
        Retry::NotDue
    ));
    assert!(matches!(
        sup.poll(&mut driver.clone(), due),
        Retry::GaveUp(_)
    ));
    for t in (due..due + 3_600_000).step_by(1_000) {
        assert!(matches!(sup.poll(&mut driver.clone(), t), Retry::NotDue));
    }
    assert_eq!(driver.attempts(), 2, "detection at start + one retry");
    assert_eq!(sup.mode(), CaptureMode::Etw);

    let (lines, status, _) = sensor.finish(40_000);
    assert_eq!(status, Status::Intact);
    assert_eq!(
        of_kind(&lines, "sensor.started")[0]["data"]["capture_mode"],
        "etw+minifilter"
    );
    let changes: Vec<_> = of_kind(&lines, "sensor.health")
        .into_iter()
        .filter(|e| e["data"].get("capture_mode_reason").is_some())
        .collect();
    assert_eq!(changes.len(), 1, "one signed event per change");
    assert_eq!(changes[0]["data"]["capture_mode"], "etw");
    assert_eq!(
        changes[0]["data"]["previous_capture_mode"],
        "etw+minifilter"
    );
    assert_eq!(
        changes[0]["data"]["capture_mode_reason"],
        REASON_DISCONNECTED
    );
    assert_eq!(changes[0]["agent"]["id"], "undenia-sensor");
    assert_eq!(
        of_kind(&lines, "sensor.stopped")[0]["data"]["capture_mode"],
        "etw"
    );
    assert_eq!(of_kind(&lines, "process.exec").len(), 2);
    assert_eq!(of_kind(&lines, "net.connect").len(), 2);
}

#[test]
fn driver_back_within_the_delay_is_recorded() {
    let driver = SimDriver::default();
    driver.set_loaded(true);
    let mode = probe_at_start(POLICY, &mut driver.clone()).unwrap().mode();
    let sensor = Sensor::start(mode);
    let mut sup = DriverSupervisor::new(mode);

    driver.set_loaded(false);
    on_lost(&mut sup, &sensor, 1_000);
    driver.set_loaded(true); // driver updated and loaded again
    match sup.poll(
        &mut driver.clone(),
        1_000 + RECONNECT_DELAY.as_millis() as u64,
    ) {
        Retry::Reconnected((), c) => {
            assert!(sensor.sender.capture_mode_changed(c.to.as_str(), c.reason));
        }
        r => panic!("unexpected {r:?}"),
    }
    let (lines, status, stats) = sensor.finish(60_000);
    assert_eq!(status, Status::Intact);
    let reasons: Vec<_> = of_kind(&lines, "sensor.health")
        .iter()
        .filter_map(|e| e["data"]["capture_mode_reason"].as_str())
        .collect();
    assert_eq!(reasons, [REASON_DISCONNECTED, REASON_RECONNECTED]);
    assert_eq!(stats.capture_mode().as_deref(), Some("etw+minifilter"));
}
