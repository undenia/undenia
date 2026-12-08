// SPDX-License-Identifier: Apache-2.0

//! Platform-independent capture model.
//!
//! Every capture layer (eBPF on Linux, ETW on Windows, Endpoint Security on
//! macOS, the local SDK socket, simulated sources in tests) translates what it
//! sees into [`Capture`] values. The core decides which of them belong to an
//! AI agent and turns those into chained events.

use std::net::IpAddr;

use serde_json::{Map, Value};
use undenia_format::{Kind, Timestamp};

/// A process start (successful `execve`).
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct ExecInfo {
    /// Process id (thread-group id) after the exec.
    pub pid: u32,
    /// Parent process id, when the capture layer knows it.
    pub ppid: Option<u32>,
    /// Real user id.
    pub uid: u32,
    /// Path of the executed file, as passed to the kernel.
    pub path: String,
    /// Arguments, `argv[0]` included. May be truncated by the capture layer.
    pub argv: Vec<String>,
    /// Whether the capture layer had to truncate `argv`.
    pub argv_truncated: bool,
    /// Working directory, when known.
    pub cwd: Option<String>,
    /// Control group path (cgroup v2) of the process, when known.
    pub cgroup: Option<String>,
    /// The process was already running when the sensor started (found by
    /// the start-up scan, not observed at exec time).
    pub preexisting: bool,
}

/// What happened to a file.
#[derive(Clone, Debug, PartialEq, Eq)]
pub enum FileAction {
    /// Opened for reading only.
    Open,
    /// Opened with write intent (write, read-write, create or truncate).
    Write,
    /// Unlinked.
    Delete,
    /// Renamed to `new_path`.
    Rename {
        /// Destination path.
        new_path: String,
    },
}

/// A file operation.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct FileOp {
    /// Process id.
    pub pid: u32,
    /// The operation.
    pub action: FileAction,
    /// Path as seen by the capture layer (may be relative to the working
    /// directory of the process when the capture layer cannot resolve it).
    pub path: String,
}

/// Transport protocol of a connection.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum NetProto {
    /// TCP.
    Tcp,
    /// UDP.
    Udp,
}

impl NetProto {
    /// Name used in `net.connect` events.
    pub fn as_str(self) -> &'static str {
        match self {
            NetProto::Tcp => "tcp",
            NetProto::Udp => "udp",
        }
    }
}

/// An outgoing connection attempt.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct NetConnect {
    /// Process id.
    pub pid: u32,
    /// Protocol.
    pub proto: NetProto,
    /// Destination address.
    pub dst_ip: IpAddr,
    /// Destination port.
    pub dst_port: u16,
    /// Destination host name, when known.
    pub dst_host: Option<String>,
}

/// A signal sent to the sensor process.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct SignalSent {
    /// Process id of the sender.
    pub sender_pid: u32,
    /// Target process id.
    pub target_pid: u32,
    /// Signal number.
    pub signal: i32,
}

/// Credentials of a local SDK client, as reported by the kernel for the
/// socket peer (`SO_PEERCRED` on Linux). Never taken from the message.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct PeerCred {
    /// Process id of the peer, when the platform reports it.
    pub pid: Option<u32>,
    /// Effective user id of the peer.
    pub uid: u32,
    /// Effective group id of the peer.
    pub gid: u32,
}

/// An application-level event reported by an SDK (`llm.*`, `mcp.*`,
/// `approval.*`).
#[derive(Clone, Debug, PartialEq)]
pub struct AppEvent {
    /// Who sent it, from the kernel.
    pub peer: PeerCred,
    /// Event kind (already checked against the allowed families).
    pub kind: Kind,
    /// Payload (already sanitized).
    pub data: Map<String, Value>,
    /// Agent display name suggested by the SDK. Informational only:
    /// attribution relies on the peer process.
    pub agent_name: Option<String>,
}

/// One observation from a capture layer.
#[derive(Clone, Debug, PartialEq)]
pub enum Capture {
    /// A process forked.
    Fork {
        /// Parent process id.
        parent_pid: u32,
        /// Child process id.
        child_pid: u32,
    },
    /// A process executed a new program.
    Exec(ExecInfo),
    /// A thread of a tracked process ended (no event, only bookkeeping).
    ThreadExit {
        /// Thread id.
        tid: u32,
    },
    /// A process exited.
    Exit {
        /// Process id.
        pid: u32,
        /// Exit code, when known.
        code: Option<i32>,
    },
    /// A file operation.
    File(FileOp),
    /// An outgoing connection.
    Net(NetConnect),
    /// A signal sent to the sensor.
    Signal(SignalSent),
    /// An application event from a local SDK.
    App(AppEvent),
}

/// A capture with its observation time.
#[derive(Clone, Debug, PartialEq)]
pub struct Observed {
    /// When the capture layer saw it (wall clock).
    pub time: Timestamp,
    /// What it saw.
    pub capture: Capture,
}
