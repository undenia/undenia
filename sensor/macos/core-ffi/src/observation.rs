// SPDX-License-Identifier: Apache-2.0

//! Observations sent by the Endpoint Security extension.
//!
//! The Swift side encodes each Endpoint Security message as one small JSON
//! object (see `Sources/UndeniaCore/Observation.swift`); this module checks
//! and converts it into the core's capture model. JSON keeps the boundary
//! between the two languages free of shared struct layouts; every field is
//! bounded here, as for any untrusted input.
//!
//! A mirror of the core's process tracker drops file and network events of
//! processes outside agent sessions before they reach the pipeline queue
//! (the same pre-filter as on Windows): Endpoint Security reports every file
//! open of the machine.

use std::net::IpAddr;

use serde::Deserialize;
use undenia_sensor_core::model::{
    Capture, ExecInfo, FileAction, FileOp, NetConnect, NetProto, Observed, SignalSent,
};
use undenia_sensor_core::rules::RuleSet;
use undenia_sensor_core::tracker::ProcessTracker;
use undenia_sensor_core::undenia_format::Timestamp;

/// Maximum size of one encoded observation.
pub const MAX_OBSERVATION_BYTES: usize = 1024 * 1024;
/// Maximum length of a path (bytes).
pub const MAX_PATH_BYTES: usize = 32 * 1024;
/// Maximum number of arguments kept.
pub const MAX_ARGS: usize = 1024;
/// Maximum total size of the arguments kept (bytes).
pub const MAX_ARGV_BYTES: usize = 64 * 1024;

/// File operation names.
#[derive(Clone, Copy, Debug, Deserialize, PartialEq, Eq)]
#[serde(rename_all = "lowercase")]
pub enum Action {
    /// Read-only open.
    Open,
    /// Open for writing, create, truncate, or close after modification.
    Write,
    /// Unlink.
    Delete,
    /// Rename (`new_path` required).
    Rename,
}

/// Protocol names.
#[derive(Clone, Copy, Debug, Deserialize, PartialEq, Eq)]
#[serde(rename_all = "lowercase")]
pub enum Proto {
    /// TCP.
    Tcp,
    /// UDP.
    Udp,
}

/// One observation, as encoded by the extension.
#[derive(Clone, Debug, Deserialize, PartialEq)]
#[serde(tag = "type", rename_all = "lowercase", deny_unknown_fields)]
pub enum Wire {
    /// `ES_EVENT_TYPE_NOTIFY_EXEC`.
    Exec {
        /// Observation time (Unix nanoseconds).
        time_ns: u64,
        /// Process id.
        pid: u32,
        /// Parent process id.
        #[serde(default)]
        ppid: Option<u32>,
        /// Real user id.
        uid: u32,
        /// Executable path.
        path: String,
        /// Arguments.
        #[serde(default)]
        argv: Vec<String>,
        /// The extension cut the arguments.
        #[serde(default)]
        argv_truncated: bool,
        /// Working directory.
        #[serde(default)]
        cwd: Option<String>,
        /// Found by the start-up scan.
        #[serde(default)]
        preexisting: bool,
    },
    /// `ES_EVENT_TYPE_NOTIFY_FORK`.
    Fork {
        /// Observation time.
        time_ns: u64,
        /// Parent process id.
        pid: u32,
        /// Child process id.
        child_pid: u32,
    },
    /// `ES_EVENT_TYPE_NOTIFY_EXIT`.
    Exit {
        /// Observation time.
        time_ns: u64,
        /// Process id.
        pid: u32,
        /// Exit status.
        #[serde(default)]
        code: Option<i32>,
    },
    /// File events (notify and denied auth events).
    File {
        /// Observation time.
        time_ns: u64,
        /// Process id.
        pid: u32,
        /// Operation.
        action: Action,
        /// Path.
        path: String,
        /// Destination of a rename.
        #[serde(default)]
        new_path: Option<String>,
    },
    /// Outgoing connection (from a network extension, when present).
    Net {
        /// Observation time.
        time_ns: u64,
        /// Process id.
        pid: u32,
        /// Protocol.
        proto: Proto,
        /// Destination address.
        dst_ip: IpAddr,
        /// Destination port.
        dst_port: u16,
        /// Destination host name.
        #[serde(default)]
        dst_host: Option<String>,
    },
    /// A signal to the sensor (`ES_EVENT_TYPE_AUTH_SIGNAL`).
    Signal {
        /// Observation time.
        time_ns: u64,
        /// Sender.
        sender_pid: u32,
        /// Target.
        target_pid: u32,
        /// Signal number.
        signal: i32,
    },
}

/// Errors of [`decode`].
#[derive(Debug, thiserror::Error, PartialEq, Eq)]
pub enum ObservationError {
    /// Too large.
    #[error("observation too large")]
    TooLarge,
    /// Not valid JSON for the schema.
    #[error("invalid observation: {0}")]
    Invalid(String),
}

fn bound(mut s: String, max: usize) -> String {
    if s.len() > max {
        let mut cut = max;
        while !s.is_char_boundary(cut) {
            cut -= 1;
        }
        s.truncate(cut);
    }
    s
}

fn time(ns: u64) -> Timestamp {
    Timestamp::from_unix_nanos(ns).unwrap_or_else(undenia_sensor_core::ids::now)
}

/// Parses one observation.
pub fn decode(bytes: &[u8]) -> Result<Observed, ObservationError> {
    if bytes.len() > MAX_OBSERVATION_BYTES {
        return Err(ObservationError::TooLarge);
    }
    let w: Wire =
        serde_json::from_slice(bytes).map_err(|e| ObservationError::Invalid(e.to_string()))?;
    Ok(match w {
        Wire::Exec {
            time_ns,
            pid,
            ppid,
            uid,
            path,
            argv,
            argv_truncated,
            cwd,
            preexisting,
        } => {
            let mut truncated = argv_truncated;
            let mut total = 0usize;
            let mut args = Vec::with_capacity(argv.len().min(MAX_ARGS));
            for a in argv {
                if args.len() >= MAX_ARGS || total >= MAX_ARGV_BYTES {
                    truncated = true;
                    break;
                }
                let room = MAX_ARGV_BYTES - total;
                if a.len() > room {
                    truncated = true;
                }
                let a = bound(a, room);
                total += a.len();
                args.push(a);
            }
            Observed {
                time: time(time_ns),
                capture: Capture::Exec(ExecInfo {
                    pid,
                    ppid,
                    uid,
                    path: bound(path, MAX_PATH_BYTES),
                    argv: args,
                    argv_truncated: truncated,
                    cwd: cwd.map(|c| bound(c, MAX_PATH_BYTES)),
                    cgroup: None,
                    preexisting,
                }),
            }
        }
        Wire::Fork {
            time_ns,
            pid,
            child_pid,
        } => Observed {
            time: time(time_ns),
            capture: Capture::Fork {
                parent_pid: pid,
                child_pid,
            },
        },
        Wire::Exit { time_ns, pid, code } => Observed {
            time: time(time_ns),
            capture: Capture::Exit { pid, code },
        },
        Wire::File {
            time_ns,
            pid,
            action,
            path,
            new_path,
        } => {
            let action = match (action, new_path) {
                (Action::Open, None) => FileAction::Open,
                (Action::Write, None) => FileAction::Write,
                (Action::Delete, None) => FileAction::Delete,
                (Action::Rename, Some(n)) => FileAction::Rename {
                    new_path: bound(n, MAX_PATH_BYTES),
                },
                (Action::Rename, None) => {
                    return Err(ObservationError::Invalid("rename without new_path".into()))
                }
                (_, Some(_)) => {
                    return Err(ObservationError::Invalid(
                        "new_path only for renames".into(),
                    ))
                }
            };
            Observed {
                time: time(time_ns),
                capture: Capture::File(FileOp {
                    pid,
                    action,
                    path: bound(path, MAX_PATH_BYTES),
                }),
            }
        }
        Wire::Net {
            time_ns,
            pid,
            proto,
            dst_ip,
            dst_port,
            dst_host,
        } => Observed {
            time: time(time_ns),
            capture: Capture::Net(NetConnect {
                pid,
                proto: match proto {
                    Proto::Tcp => NetProto::Tcp,
                    Proto::Udp => NetProto::Udp,
                },
                dst_ip,
                dst_port,
                dst_host: dst_host.map(|h| bound(h, 253)),
            }),
        },
        Wire::Signal {
            time_ns,
            sender_pid,
            target_pid,
            signal,
        } => Observed {
            time: time(time_ns),
            capture: Capture::Signal(SignalSent {
                sender_pid,
                target_pid,
                signal,
            }),
        },
    })
}

/// Pre-filter: a mirror of the core's process tracker.
pub struct Prefilter {
    tracker: ProcessTracker,
    sensor_pid: u32,
    /// Observations dropped by the pre-filter.
    pub dropped: u64,
}

impl std::fmt::Debug for Prefilter {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("Prefilter")
            .field("tracked", &self.tracker.tracked())
            .field("dropped", &self.dropped)
            .finish()
    }
}

impl Prefilter {
    /// A pre-filter with the core's rules.
    pub fn new(rules: RuleSet, max_tracked: usize, sensor_pid: u32) -> Self {
        let mut tracker =
            ProcessTracker::new(rules, max_tracked, undenia_sensor_core::ids::session_id);
        tracker.ignore_pid(sensor_pid);
        Self {
            tracker,
            sensor_pid,
            dropped: 0,
        }
    }

    /// Whether the observation must be forwarded to the core. Process
    /// events are always forwarded (they keep both trackers identical).
    pub fn keep(&mut self, o: &Observed) -> bool {
        let pid = match &o.capture {
            Capture::Exec(e) => {
                self.tracker.on_exec(e);
                return true;
            }
            Capture::Fork {
                parent_pid,
                child_pid,
            } => {
                self.tracker.on_fork(*parent_pid, *child_pid);
                return true;
            }
            Capture::Exit { pid, .. } => {
                self.tracker.on_exit(*pid);
                return true;
            }
            Capture::Signal(_) | Capture::App(_) | Capture::ThreadExit { .. } => return true,
            Capture::File(f) => f.pid,
            Capture::Net(n) => n.pid,
        };
        if pid == self.sensor_pid || self.tracker.session_of(pid).is_none() {
            self.dropped += 1;
            return false;
        }
        true
    }

    /// Whether a process belongs to an agent session.
    pub fn is_tracked(&self, pid: u32) -> bool {
        self.tracker.session_of(pid).is_some()
    }

    /// Number of followed processes.
    pub fn tracked(&self) -> usize {
        self.tracker.tracked()
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use proptest::prelude::*;

    fn rules() -> RuleSet {
        RuleSet::with_builtin(Vec::new(), true).unwrap()
    }

    #[test]
    fn decodes_every_type() {
        let e = decode(br#"{"type":"exec","time_ns":5,"pid":10,"ppid":1,"uid":501,"path":"/usr/local/bin/claude","argv":["claude","-p","x"],"cwd":"/Users/a"}"#).unwrap();
        assert_eq!(e.time.unix_nanos(), Some(5));
        let Capture::Exec(x) = &e.capture else {
            panic!()
        };
        assert_eq!(x.argv.len(), 3);
        assert_eq!(x.cwd.as_deref(), Some("/Users/a"));
        assert!(!x.preexisting);
        assert!(matches!(
            decode(br#"{"type":"fork","time_ns":1,"pid":10,"child_pid":11}"#)
                .unwrap()
                .capture,
            Capture::Fork {
                parent_pid: 10,
                child_pid: 11
            }
        ));
        assert!(matches!(
            decode(br#"{"type":"exit","time_ns":1,"pid":10,"code":3}"#)
                .unwrap()
                .capture,
            Capture::Exit {
                pid: 10,
                code: Some(3)
            }
        ));
        let r = decode(br#"{"type":"file","time_ns":1,"pid":11,"action":"rename","path":"/a","new_path":"/b"}"#).unwrap();
        assert!(matches!(
            r.capture,
            Capture::File(FileOp {
                action: FileAction::Rename { .. },
                ..
            })
        ));
        let n = decode(br#"{"type":"net","time_ns":1,"pid":11,"proto":"tcp","dst_ip":"2001:db8::1","dst_port":443,"dst_host":"api.example.com"}"#).unwrap();
        assert!(matches!(
            n.capture,
            Capture::Net(NetConnect { dst_port: 443, .. })
        ));
        let s =
            decode(br#"{"type":"signal","time_ns":1,"sender_pid":11,"target_pid":99,"signal":9}"#)
                .unwrap();
        assert!(matches!(
            s.capture,
            Capture::Signal(SignalSent { signal: 9, .. })
        ));
    }

    #[test]
    fn rejects_bad_input() {
        for bad in [
            &br#"{"type":"exec","time_ns":5,"pid":10,"uid":0,"path":"/x","extra":1}"#[..],
            br#"{"type":"file","time_ns":1,"pid":1,"action":"rename","path":"/a"}"#,
            br#"{"type":"file","time_ns":1,"pid":1,"action":"open","path":"/a","new_path":"/b"}"#,
            br#"{"type":"file","time_ns":1,"pid":1,"action":"chmod","path":"/a"}"#,
            br#"{"type":"net","time_ns":1,"pid":1,"proto":"tcp","dst_ip":"x","dst_port":1}"#,
            br#"{"type":"unknown"}"#,
            br#"{"type":"exit","time_ns":1,"pid":-1}"#,
            b"[]",
        ] {
            assert!(decode(bad).is_err(), "{}", String::from_utf8_lossy(bad));
        }
        assert_eq!(
            decode(&vec![b' '; MAX_OBSERVATION_BYTES + 1]),
            Err(ObservationError::TooLarge)
        );
    }

    #[test]
    fn bounds_strings_and_arguments() {
        let argv: Vec<String> = (0..2000).map(|i| format!("a{i}")).collect();
        let msg = serde_json::json!({"type":"exec","time_ns":1,"pid":1,"uid":0,"path":"é".repeat(MAX_PATH_BYTES),"argv":argv});
        let o = decode(msg.to_string().as_bytes()).unwrap();
        let Capture::Exec(e) = o.capture else {
            panic!()
        };
        assert!(e.path.len() <= MAX_PATH_BYTES);
        assert_eq!(e.argv.len(), MAX_ARGS);
        assert!(e.argv_truncated);
        let big = vec!["x".repeat(MAX_ARGV_BYTES - 10), "y".repeat(100)];
        let msg =
            serde_json::json!({"type":"exec","time_ns":1,"pid":1,"uid":0,"path":"/p","argv":big});
        let Capture::Exec(e) = decode(msg.to_string().as_bytes()).unwrap().capture else {
            panic!()
        };
        assert!(e.argv_truncated);
        assert!(e.argv.iter().map(String::len).sum::<usize>() <= MAX_ARGV_BYTES);
    }

    #[test]
    fn prefilter_follows_agents() {
        let mut p = Prefilter::new(rules(), 1024, 999);
        let obs = |s: &str| decode(s.as_bytes()).unwrap();
        assert!(p.keep(&obs(r#"{"type":"exec","time_ns":1,"pid":10,"ppid":1,"uid":501,"path":"/opt/bin/claude","argv":["claude"]}"#)));
        assert!(p.keep(&obs(
            r#"{"type":"fork","time_ns":1,"pid":10,"child_pid":11}"#
        )));
        assert!(p.keep(&obs(
            r#"{"type":"file","time_ns":1,"pid":11,"action":"write","path":"/tmp/x"}"#
        )));
        assert!(!p.keep(&obs(
            r#"{"type":"file","time_ns":1,"pid":12,"action":"write","path":"/tmp/x"}"#
        )));
        assert!(!p.keep(&obs(
            r#"{"type":"file","time_ns":1,"pid":999,"action":"write","path":"/tmp/x"}"#
        )));
        assert!(p.keep(&obs(
            r#"{"type":"signal","time_ns":1,"sender_pid":12,"target_pid":999,"signal":15}"#
        )));
        assert_eq!(p.tracked(), 2);
        assert!(p.keep(&obs(r#"{"type":"exit","time_ns":1,"pid":11,"code":0}"#)));
        assert!(!p.keep(&obs(
            r#"{"type":"net","time_ns":1,"pid":11,"proto":"udp","dst_ip":"1.1.1.1","dst_port":53}"#
        )));
        assert_eq!(p.dropped, 3);
    }

    proptest! {
        #[test]
        fn decode_never_panics(b in proptest::collection::vec(any::<u8>(), 0..300)) {
            let _ = decode(&b);
        }

        #[test]
        fn file_roundtrip(path in "/[a-zA-Z0-9/._ -]{0,64}", pid in any::<u32>()) {
            let msg = serde_json::json!({"type":"file","time_ns":7,"pid":pid,"action":"delete","path":path});
            let o = decode(msg.to_string().as_bytes()).unwrap();
            prop_assert_eq!(o.capture, Capture::File(FileOp { pid, action: FileAction::Delete, path }));
        }
    }
}
