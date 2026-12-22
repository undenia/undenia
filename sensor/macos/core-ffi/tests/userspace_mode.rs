// SPDX-License-Identifier: Apache-2.0

//! The user-space daemon end to end, with a simulated process table and a
//! simulated Endpoint Security probe (runs on every Unix platform):
//! automatic fallback when the extension is absent, deferral when it runs,
//! and the evidence written in user-space mode, checked by the reference
//! verifier.

#![cfg(unix)]
#![allow(clippy::unwrap_used, clippy::expect_used, clippy::panic)]

use std::collections::HashMap;
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::Arc;
use std::time::Duration;

use undenia_sensor_core::undenia_format::{verify_export, FindingCode, Status, VerifyOptions};
use undenia_sensor_macos::capture_lock::{lock_path, CaptureLock};
use undenia_sensor_macos::capture_mode::{
    EndpointSecurityProbe, ExtensionState, Startup, UserspaceReason,
};
use undenia_sensor_macos::daemon::{self, Outcome, Platform};
use undenia_sensor_macos::userspace::{
    Descriptor, NoTrigger, NoWatcher, ProcDetails, ProcIdentity, ProcessSource, SourceError,
};

struct Probe {
    state: Result<ExtensionState, String>,
    lock: PathBuf,
    calls: usize,
}

impl EndpointSecurityProbe for Probe {
    fn extension_state(&mut self) -> Result<ExtensionState, String> {
        self.calls += 1;
        self.state.clone()
    }
    fn capture_held_elsewhere(&mut self) -> bool {
        CaptureLock::held_elsewhere(&self.lock)
    }
}

/// A Mac with one agent (`claude`) that holds a file open for writing and a
/// TLS connection, and an unrelated editor.
#[derive(Default)]
struct Table(HashMap<u32, (ProcIdentity, ProcDetails, Vec<Descriptor>)>);

impl Table {
    fn mac() -> Self {
        let mut t = Self::default();
        let mut add = |pid: u32, ppid: u32, path: &str, argv: &[&str], d: Vec<Descriptor>| {
            t.0.insert(
                pid,
                (
                    ProcIdentity {
                        ppid,
                        uid: 501,
                        start_us: 1_765_000_000_000_000 + u64::from(pid),
                        path: path.into(),
                    },
                    ProcDetails {
                        argv: argv.iter().map(|s| (*s).to_owned()).collect(),
                        argv_truncated: false,
                        cwd: Some("/Users/dev/repo".into()),
                    },
                    d,
                ),
            );
        };
        add(1, 0, "/sbin/launchd", &["launchd"], Vec::new());
        add(
            4242,
            1,
            "/usr/local/bin/claude",
            &["claude", "-p", "fix the tests"],
            vec![
                Descriptor::File {
                    fd: 7,
                    path: "/Users/dev/repo/src/main.rs".into(),
                    write: true,
                },
                Descriptor::Socket {
                    fd: 9,
                    tcp: true,
                    dst: "203.0.113.7:443".parse().unwrap(),
                },
            ],
        );
        add(
            5000,
            1,
            "/usr/bin/vim",
            &["vim", "notes.txt"],
            vec![Descriptor::File {
                fd: 3,
                path: "/Users/dev/notes.txt".into(),
                write: true,
            }],
        );
        t
    }
}

impl ProcessSource for Table {
    fn pids(&mut self) -> Result<Vec<u32>, SourceError> {
        Ok(self.0.keys().copied().collect())
    }
    fn identity(&mut self, pid: u32) -> Option<ProcIdentity> {
        self.0.get(&pid).map(|p| p.0.clone())
    }
    fn details(&mut self, pid: u32) -> Option<ProcDetails> {
        self.0.get(&pid).map(|p| p.1.clone())
    }
    fn descriptors(&mut self, pid: u32, _max: usize) -> Vec<Descriptor> {
        self.0.get(&pid).map(|p| p.2.clone()).unwrap_or_default()
    }
}

fn config(dir: &Path, extra: &str) -> PathBuf {
    let p = dir.join("config.toml");
    std::fs::write(
        &p,
        format!(
            "[sensor]\nstate_dir = {:?}\n[upload]\nmode = \"file\"\ndir = {:?}\n[sdk]\nenabled = false\n[platform]\npoll_interval_ms = 100\n{extra}\n",
            dir.join("state"),
            dir.join("export"),
        ),
    )
    .unwrap();
    p
}

fn platform() -> Platform<Table, NoWatcher, NoTrigger> {
    Platform {
        sources: Box::new(|| (Table::mac(), NoWatcher, NoTrigger)),
        usage: undenia_sensor_core::health::sample,
        os: "macos 15.0 arm64 (simulated)".into(),
    }
}

fn read_export(dir: &Path) -> Vec<u8> {
    let mut files: Vec<_> = std::fs::read_dir(dir)
        .unwrap()
        .map(|e| e.unwrap().path())
        .filter(|p| p.extension().is_some_and(|x| x == "jsonl"))
        .collect();
    files.sort();
    let mut out = Vec::new();
    for f in files {
        out.extend(std::fs::read(f).unwrap());
    }
    out
}

fn events(export: &[u8], kind: &str) -> Vec<serde_json::Value> {
    export
        .split(|b| *b == b'\n')
        .filter(|l| !l.is_empty())
        .map(|l| serde_json::from_slice::<serde_json::Value>(l).unwrap())
        .filter(|v| v["kind"] == kind)
        .collect()
}

fn run_for(cfg_path: &Path, startup: Startup, probe: &mut Probe, duration: Duration) -> Outcome {
    let (cfg, mac) = daemon::load(cfg_path).unwrap();
    let stop = Arc::new(AtomicBool::new(false));
    let s = stop.clone();
    let t = std::thread::spawn(move || {
        std::thread::sleep(duration);
        s.store(true, Ordering::Relaxed);
    });
    let out = daemon::run(cfg, &mac, startup, probe, platform(), stop).unwrap();
    t.join().unwrap();
    out
}

#[test]
fn extension_absent_switches_to_userspace_and_marks_best_effort() {
    let d = tempfile::tempdir().unwrap();
    let cfg_path = config(d.path(), "");
    let (cfg, mac) = daemon::load(&cfg_path).unwrap();
    let mut probe = Probe {
        state: Ok(ExtensionState::NotInstalled),
        lock: lock_path(&cfg.sensor.state_dir),
        calls: 0,
    };
    let startup = daemon::decide(&mut probe, &mac);
    assert_eq!(startup, Startup::Userspace(UserspaceReason::NotInstalled));
    assert_eq!(probe.calls, 1);
    let out = run_for(&cfg_path, startup, &mut probe, Duration::from_millis(1500));
    assert_eq!(out, Outcome::Stopped("stop requested".into()));

    let export = read_export(&d.path().join("export"));
    let report = verify_export(&export, VerifyOptions::default()).unwrap();
    assert_eq!(report.status, Status::Intact, "{:#?}", report.findings);
    assert!(report
        .findings
        .iter()
        .any(|f| f.code == FindingCode::BestEffortCapture));
    assert!(report.sensors[0].best_effort_events >= 4);

    let started = &events(&export, "sensor.started")[0];
    assert_eq!(started["data"]["capture_mode"], "userspace");
    assert_eq!(started["data"]["completeness"], "best_effort");
    let exec = events(&export, "process.exec");
    assert_eq!(exec.len(), 1, "only the agent is recorded: {exec:?}");
    assert_eq!(exec[0]["data"]["path"], "/usr/local/bin/claude");
    assert_eq!(exec[0]["data"]["preexisting"], true);
    assert_eq!(exec[0]["data"]["completeness"], "best_effort");
    let writes = events(&export, "file.write");
    assert_eq!(writes.len(), 1);
    assert_eq!(writes[0]["data"]["path"], "/Users/dev/repo/src/main.rs");
    assert_eq!(writes[0]["data"]["completeness"], "best_effort");
    let net = events(&export, "net.connect");
    assert_eq!(net.len(), 1);
    assert_eq!(net[0]["data"]["dst_port"], 443);
    let stopped = &events(&export, "sensor.stopped")[0];
    assert_eq!(stopped["data"]["capture_mode"], "userspace");
    // The editor's activity is never recorded.
    assert!(!String::from_utf8_lossy(&export).contains("notes.txt"));
    // The lock is released at the end.
    assert!(!CaptureLock::held_elsewhere(&lock_path(
        &cfg.sensor.state_dir
    )));
}

#[test]
fn running_extension_takes_precedence_without_touching_the_state() {
    let d = tempfile::tempdir().unwrap();
    let cfg_path = config(d.path(), "endpoint_security_wait_secs = 1\n");
    let (cfg, mac) = daemon::load(&cfg_path).unwrap();
    // The extension's core holds the lock of another state folder copy:
    // simulate it with a lock taken by this test.
    undenia_sensor_core::secure_file::ensure_private_dir(&cfg.sensor.state_dir).unwrap();
    let held = CaptureLock::try_acquire(&lock_path(&cfg.sensor.state_dir))
        .unwrap()
        .unwrap();
    let mut probe = Probe {
        state: Ok(ExtensionState::Enabled),
        lock: lock_path(&cfg.sensor.state_dir),
        calls: 0,
    };
    let startup = daemon::decide(&mut probe, &mac);
    assert_eq!(startup, Startup::EndpointSecurity);
    let out = run_for(&cfg_path, startup, &mut probe, Duration::ZERO);
    assert_eq!(out, Outcome::Deferred("endpoint_security_running"));
    // Nothing was created: no keys, no buffer, no export.
    let entries: Vec<_> = std::fs::read_dir(&cfg.sensor.state_dir)
        .unwrap()
        .map(|e| e.unwrap().file_name())
        .collect();
    assert_eq!(entries, vec![std::ffi::OsString::from("capture.lock")]);
    assert!(!d.path().join("export").exists());

    // The extension started its core between the probe and the lock: the
    // daemon defers as well.
    let out = run_for(
        &cfg_path,
        Startup::Userspace(UserspaceReason::NotRunning),
        &mut probe,
        Duration::ZERO,
    );
    assert_eq!(out, Outcome::Deferred("endpoint_security_running"));
    drop(held);
}

#[test]
fn enabled_extension_that_does_not_start_falls_back_once() {
    let d = tempfile::tempdir().unwrap();
    let cfg_path = config(d.path(), "endpoint_security_wait_secs = 1\n");
    let (cfg, mac) = daemon::load(&cfg_path).unwrap();
    let mut probe = Probe {
        state: Ok(ExtensionState::Enabled),
        lock: lock_path(&cfg.sensor.state_dir),
        calls: 0,
    };
    let t = std::time::Instant::now();
    let startup = daemon::decide(&mut probe, &mac);
    assert!(t.elapsed() < Duration::from_secs(5));
    assert_eq!(startup, Startup::Userspace(UserspaceReason::NotRunning));
    assert_eq!(probe.calls, 1);
    let out = run_for(&cfg_path, startup, &mut probe, Duration::from_millis(600));
    assert_eq!(out, Outcome::Stopped("stop requested".into()));
    let export = read_export(&d.path().join("export"));
    assert_eq!(
        events(&export, "sensor.started")[0]["data"]["capture_mode"],
        "userspace"
    );
}

#[test]
fn probe_failure_and_policy_off_also_fall_back() {
    let d = tempfile::tempdir().unwrap();
    let cfg_path = config(d.path(), "endpoint_security = \"off\"\n");
    let (cfg, mac) = daemon::load(&cfg_path).unwrap();
    let mut probe = Probe {
        state: Ok(ExtensionState::Enabled),
        lock: lock_path(&cfg.sensor.state_dir),
        calls: 0,
    };
    assert_eq!(
        daemon::decide(&mut probe, &mac),
        Startup::Userspace(UserspaceReason::Disabled)
    );
    assert_eq!(probe.calls, 0);
    let cfg_path = config(d.path(), "");
    let (_, mac) = daemon::load(&cfg_path).unwrap();
    probe.state = Err("systemextensionsctl: Operation not permitted".into());
    assert!(matches!(
        daemon::decide(&mut probe, &mac),
        Startup::Userspace(UserspaceReason::ProbeFailed(_))
    ));
}
