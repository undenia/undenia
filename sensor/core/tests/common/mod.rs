// SPDX-License-Identifier: Apache-2.0

//! Helpers shared by the integration tests: a simulated capture source and
//! export utilities.

#![allow(
    dead_code,
    clippy::unwrap_used,
    clippy::expect_used,
    clippy::panic,
    missing_docs
)]

use std::net::{IpAddr, Ipv4Addr};
use std::path::{Path, PathBuf};
use std::sync::{Arc, Mutex};

use undenia_sensor_core::journal::{Journal, Record};
use undenia_sensor_core::model::{
    Capture, ExecInfo, FileAction, FileOp, NetConnect, NetProto, Observed,
};
use undenia_sensor_core::undenia_format::{verify_export, Report, Timestamp, VerifyOptions};

pub fn ts(n: u64) -> Timestamp {
    Timestamp::from_unix_nanos(1_765_000_000_000_000_000 + n).unwrap()
}

pub fn exec(pid: u32, ppid: u32, path: &str, argv: &[&str]) -> Capture {
    Capture::Exec(ExecInfo {
        pid,
        ppid: Some(ppid),
        uid: 1000,
        path: path.into(),
        argv: argv.iter().map(|s| (*s).to_string()).collect(),
        argv_truncated: false,
        cwd: Some("/home/dev/project".into()),
        cgroup: None,
        preexisting: false,
    })
}

pub fn file(pid: u32, action: FileAction, path: &str) -> Capture {
    Capture::File(FileOp {
        pid,
        action,
        path: path.into(),
    })
}

pub fn connect(pid: u32, port: u16) -> Capture {
    Capture::Net(NetConnect {
        pid,
        proto: NetProto::Tcp,
        dst_ip: IpAddr::V4(Ipv4Addr::new(93, 184, 215, 14)),
        dst_port: port,
        dst_host: None,
    })
}

/// A scripted session: a shell (not an agent), an agent started from it,
/// its children doing work, and unrelated noise.
pub fn scenario() -> Vec<Capture> {
    vec![
        exec(100, 1, "/bin/bash", &["bash"]),
        file(100, FileAction::Write, "/home/dev/.bash_history"),
        Capture::Fork {
            parent_pid: 100,
            child_pid: 200,
        },
        exec(
            200,
            100,
            "/usr/local/bin/claude",
            &[
                "claude",
                "-p",
                "fix the tests",
                "--api-key",
                "sk-ant-0123456789abcdef",
            ],
        ),
        file(200, FileAction::Open, "/home/dev/project/src/lib.rs"),
        file(200, FileAction::Open, "/proc/self/status"),
        Capture::Fork {
            parent_pid: 200,
            child_pid: 201,
        },
        exec(
            201,
            200,
            "/usr/bin/git",
            &["git", "push", "https://user:hunter2@example.com/r.git"],
        ),
        connect(201, 443),
        Capture::Exit {
            pid: 201,
            code: Some(0),
        },
        Capture::Fork {
            parent_pid: 200,
            child_pid: 202,
        },
        exec(202, 200, "/bin/rm", &["rm", "-rf", "build"]),
        file(202, FileAction::Delete, "/home/dev/project/build/out.o"),
        file(
            202,
            FileAction::Rename {
                new_path: "/home/dev/project/b.rs".into(),
            },
            "/home/dev/project/a.rs",
        ),
        Capture::Exit {
            pid: 202,
            code: Some(0),
        },
        exec(300, 1, "/usr/sbin/cron", &["cron"]),
        file(300, FileAction::Write, "/var/log/cron.log"),
        connect(300, 25),
        Capture::Exit {
            pid: 200,
            code: Some(0),
        },
    ]
}

pub fn observed(captures: Vec<Capture>) -> Vec<Observed> {
    captures
        .into_iter()
        .enumerate()
        .map(|(i, capture)| Observed {
            time: ts(i as u64 * 1000),
            capture,
        })
        .collect()
}

/// The journal as an export (JSON Lines).
pub fn export_journal(j: &Arc<Mutex<Journal>>) -> Vec<u8> {
    let mut j = j.lock().unwrap();
    j.sync().unwrap();
    let mut c = j.start();
    let mut out = Vec::new();
    loop {
        let recs = j.read(&mut c, 1000, 1 << 24).unwrap();
        if recs.is_empty() {
            return out;
        }
        for r in recs {
            out.extend_from_slice(r.jcs());
            out.push(b'\n');
        }
    }
}

pub fn records(export: &[u8]) -> Vec<serde_json::Value> {
    export
        .split(|&b| b == b'\n')
        .filter(|l| !l.is_empty())
        .map(|l| serde_json::from_slice(l).unwrap())
        .collect()
}

pub fn events_of_kind<'a>(
    lines: &'a [serde_json::Value],
    kind: &str,
) -> Vec<&'a serde_json::Value> {
    lines.iter().filter(|v| v["kind"] == kind).collect()
}

pub fn verify(export: &[u8]) -> Report {
    verify_export(export, VerifyOptions::default()).unwrap()
}

pub fn private_dir(base: &Path, name: &str) -> PathBuf {
    let p = base.join(name);
    std::fs::create_dir_all(&p).unwrap();
    #[cfg(unix)]
    {
        use std::os::unix::fs::PermissionsExt;
        std::fs::set_permissions(&p, std::fs::Permissions::from_mode(0o700)).unwrap();
    }
    p
}

pub fn record_seq(r: &Record) -> u64 {
    r.seq()
}
