// SPDX-License-Identifier: Apache-2.0

//! The user-space capture on a real Mac (GitHub `macos-latest` runners, as
//! an unprivileged user, without the Endpoint Security extension): libproc
//! descriptors, kqueue, the scanner, and the `undenia-sensor-macos` binary
//! end to end (automatic fallback to user space, evidence verified).

#![cfg(target_os = "macos")]
#![allow(clippy::unwrap_used, clippy::expect_used, clippy::panic)]

use std::io::Write;
use std::net::{TcpListener, TcpStream};
use std::path::{Path, PathBuf};
use std::process::{Command, Stdio};
use std::time::{Duration, Instant};

use undenia_sensor_core::model::Capture;
use undenia_sensor_core::rules::{AgentRule, RuleSet};
use undenia_sensor_core::undenia_format::{verify_export, FindingCode, Status, VerifyOptions};
use undenia_sensor_macos::macos::kqueue::Kqueue;
use undenia_sensor_macos::macos::libproc::LibProc;
use undenia_sensor_macos::userspace::{
    Descriptor, ProcNote, ProcWatcher, ProcessSource, ScanLimits, Scanner,
};

/// A recognizable "agent": `/bin/sleep` with a unique duration argument
/// (one per test: tests run in parallel and each sees every process).
const AGENT_ARG: &str = "31.4159";
const SCANNER_AGENT_ARG: &str = "27.1828";

fn rules() -> RuleSet {
    RuleSet::with_builtin(
        vec![AgentRule {
            id: "live-test".into(),
            name: "Live test agent".into(),
            exe_names: vec!["sleep".into()],
            exe_paths: Vec::new(),
            argv_contains: vec![SCANNER_AGENT_ARG.into()],
            cgroup_contains: Vec::new(),
        }],
        false,
    )
    .unwrap()
}

#[test]
fn libproc_sees_open_files_and_connections_of_this_process() {
    let d = tempfile::tempdir().unwrap();
    let path = d.path().canonicalize().unwrap().join("written.txt");
    let mut f = std::fs::File::create(&path).unwrap();
    f.write_all(b"x").unwrap();
    let listener = TcpListener::bind("127.0.0.1:0").unwrap();
    let addr = listener.local_addr().unwrap();
    let _client = TcpStream::connect(addr).unwrap();
    let _server = listener.accept().unwrap();

    let descs = LibProc.descriptors(std::process::id(), 4096);
    assert!(
        descs.iter().any(|x| matches!(x,
            Descriptor::File { path: p, write: true, .. } if Path::new(p) == path)),
        "{descs:?}"
    );
    assert!(
        descs.iter().any(|x| matches!(x,
            Descriptor::Socket { tcp: true, dst, .. } if *dst == addr)),
        "{descs:?}"
    );
    drop(f);
}

#[test]
fn scanner_and_kqueue_follow_a_real_agent() {
    let mut src = LibProc;
    let mut scanner = Scanner::new(rules(), ScanLimits::default(), std::process::id());
    let now = undenia_sensor_core::ids::now;
    scanner.scan(&mut src, now()).unwrap();
    let mut child = Command::new("/bin/sleep")
        .arg(SCANNER_AGENT_ARG)
        .spawn()
        .unwrap();
    let pid = child.id();
    std::thread::sleep(Duration::from_millis(200));
    let obs = scanner.scan(&mut src, now()).unwrap();
    let exec = obs
        .iter()
        .find_map(|o| match &o.capture {
            Capture::Exec(e) if e.pid == pid => Some(e.clone()),
            _ => None,
        })
        .expect("the agent's exec");
    assert_eq!(exec.path, "/bin/sleep");
    assert_eq!(
        exec.argv,
        vec!["/bin/sleep".to_owned(), SCANNER_AGENT_ARG.to_owned()]
    );
    assert_eq!(exec.ppid, Some(std::process::id()));
    assert!(!exec.preexisting);
    assert!(exec.cwd.is_some());
    assert!(scanner.take_new_tracked().contains(&pid));

    let mut kq = Kqueue::new().unwrap();
    kq.watch(pid);
    child.kill().unwrap();
    let deadline = Instant::now() + Duration::from_secs(10);
    let mut status = None;
    while status.is_none() && Instant::now() < deadline {
        for n in kq.wait(Duration::from_millis(200)) {
            if let ProcNote::Exit { pid: p, status: s } = n {
                if p == pid {
                    status = Some(s);
                }
            }
        }
    }
    let status = status.expect("kqueue exit notification");
    let exit = scanner.on_exit(pid, status, now());
    // Killed by SIGKILL: no exit code, like Endpoint Security reports it.
    assert!(matches!(
        exit[0].capture,
        Capture::Exit {
            pid: p,
            code: None
        } if p == pid
    ));
    let _ = child.wait();
    // The zombie is gone or skipped: no second exit.
    assert!(scanner
        .scan(&mut src, now())
        .unwrap()
        .iter()
        .all(|o| !matches!(
            o.capture,
            Capture::Exit { pid: p, .. } if p == pid
        )));
}

fn bin() -> PathBuf {
    PathBuf::from(env!("CARGO_BIN_EXE_undenia-sensor-macos"))
}

fn write_config(dir: &Path) -> PathBuf {
    let p = dir.join("config.toml");
    std::fs::write(
        &p,
        format!(
            "[sensor]\nstate_dir = {:?}\n[upload]\nmode = \"file\"\ndir = {:?}\n[sdk]\nenabled = false\n[agents]\nbuiltin_rules = false\n[[agents.rules]]\nid = \"live-test\"\nexe_names = [\"sleep\"]\nargv_contains = [\"{AGENT_ARG}\"]\n[platform]\npoll_interval_ms = 100\nendpoint_security_wait_secs = 2\n",
            dir.join("state"),
            dir.join("export"),
        ),
    )
    .unwrap();
    p
}

#[test]
fn binary_probes_and_falls_back_to_userspace_without_the_extension() {
    let d = tempfile::tempdir().unwrap();
    let d = d.path().canonicalize().unwrap();
    let cfg = write_config(&d);
    let out = Command::new(bin())
        .args(["--config"])
        .arg(&cfg)
        .arg("check-config")
        .output()
        .unwrap();
    assert!(out.status.success(), "{out:?}");
    let out = Command::new(bin())
        .arg("--config")
        .arg(&cfg)
        .arg("probe")
        .output()
        .unwrap();
    assert!(out.status.success(), "{out:?}");
    let v: serde_json::Value = serde_json::from_slice(&out.stdout).unwrap();
    assert_eq!(v["capture_mode"], "userspace");
    assert_eq!(v["completeness"], "best_effort");
    assert!(v["reason"]
        .as_str()
        .unwrap()
        .starts_with("endpoint_security_not_"));
    assert!(v["coverage"].as_array().unwrap().len() >= 8);
}

#[test]
fn binary_records_an_agent_in_userspace_mode() {
    let d = tempfile::tempdir().unwrap();
    let d = d.path().canonicalize().unwrap();
    let cfg = write_config(&d);
    let mut sensor = Command::new(bin())
        .arg("--config")
        .arg(&cfg)
        .arg("run")
        .stdout(Stdio::null())
        .stderr(Stdio::piped())
        .spawn()
        .unwrap();
    // Wait for the chain to start.
    let status_file = d.join("state/buffer/health.json");
    let deadline = Instant::now() + Duration::from_secs(30);
    while !status_file.exists() && Instant::now() < deadline {
        std::thread::sleep(Duration::from_millis(100));
    }
    assert!(status_file.exists(), "the sensor did not start");
    let status = std::fs::read_to_string(&status_file).unwrap();
    assert!(
        status.contains("\"capture_mode\":\"userspace\""),
        "{status}"
    );
    assert!(
        status.contains("\"completeness\":\"best_effort\""),
        "{status}"
    );

    // An agent that runs long enough to be sampled.
    let mut agent = Command::new("/bin/sleep").arg(AGENT_ARG).spawn().unwrap();
    std::thread::sleep(Duration::from_millis(1500));
    agent.kill().unwrap();
    let _ = agent.wait();
    std::thread::sleep(Duration::from_millis(500));

    // SIGTERM: sensor.stopped, final checkpoint, export drained.
    let ok = Command::new("/bin/kill")
        .args(["-TERM", &sensor.id().to_string()])
        .status()
        .unwrap();
    assert!(ok.success());
    let deadline = Instant::now() + Duration::from_secs(30);
    let code = loop {
        if let Some(s) = sensor.try_wait().unwrap() {
            break s;
        }
        assert!(Instant::now() < deadline, "the sensor did not stop");
        std::thread::sleep(Duration::from_millis(100));
    };
    let mut log = String::new();
    std::io::Read::read_to_string(&mut sensor.stderr.take().unwrap(), &mut log).unwrap();
    assert!(code.success(), "{code:?}\n{log}");
    assert!(log.contains("endpoint_security_not_"), "{log}");

    let mut export = Vec::new();
    for e in std::fs::read_dir(d.join("export")).unwrap() {
        let p = e.unwrap().path();
        if p.extension().is_some_and(|x| x == "jsonl") {
            export.extend(std::fs::read(p).unwrap());
        }
    }
    let report = verify_export(&export, VerifyOptions::default()).unwrap();
    assert_eq!(report.status, Status::Intact, "{:#?}", report.findings);
    assert!(report
        .findings
        .iter()
        .any(|f| f.code == FindingCode::BestEffortCapture));
    let lines: Vec<serde_json::Value> = export
        .split(|b| *b == b'\n')
        .filter(|l| !l.is_empty())
        .map(|l| serde_json::from_slice(l).unwrap())
        .collect();
    let started = lines
        .iter()
        .find(|l| l["kind"] == "sensor.started")
        .unwrap();
    assert_eq!(started["data"]["capture_mode"], "userspace");
    assert_eq!(started["data"]["completeness"], "best_effort");
    assert!(started["data"]["os"]
        .as_str()
        .unwrap()
        .starts_with("macos "));
    let exec = lines
        .iter()
        .find(|l| l["kind"] == "process.exec" && l["data"]["pid"] == agent.id())
        .unwrap_or_else(|| panic!("no exec of the agent in {lines:#?}"));
    assert_eq!(exec["data"]["path"], "/bin/sleep");
    assert_eq!(exec["data"]["completeness"], "best_effort");
    assert!(lines
        .iter()
        .any(|l| l["kind"] == "process.exit" && l["data"]["pid"] == agent.id()));
    let health = lines.iter().filter(|l| l["kind"] == "sensor.health");
    for h in health {
        assert_eq!(h["data"]["capture_mode"], "userspace");
    }
}
