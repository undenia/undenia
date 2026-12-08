// SPDX-License-Identifier: Apache-2.0

//! Messages exchanged with the `undenia-filter` minifilter driver.
//!
//! The layout mirrors `sensor/windows-driver/inc/undenia_protocol.h`; any
//! change there must be made here too and the protocol version bumped.
//! Messages from the driver are untrusted input as far as this parser is
//! concerned: every length is checked against the buffer.

use undenia_sensor_core::model::{Capture, FileAction, FileOp, SignalSent};

/// Name of the communication port created by the driver.
pub const PORT_NAME: &str = r"\UndeniaSensorPort";
/// Protocol version.
pub const PROTOCOL_VERSION: u32 = 1;
/// Capacity of the name buffer, in UTF-16 code units.
pub const MAX_NAME_CHARS: usize = 1024;
/// Size of `FILTER_MESSAGE_HEADER` (ULONG + padding + ULONGLONG).
pub const FILTER_MESSAGE_HEADER_BYTES: usize = 16;
/// Size of `UNDENIA_NOTIFICATION`.
pub const NOTIFICATION_BYTES: usize = 32 + MAX_NAME_CHARS * 2;
/// Size of the receive buffer for `FilterGetMessage`.
pub const RECEIVE_BUFFER_BYTES: usize = FILTER_MESSAGE_HEADER_BYTES + NOTIFICATION_BYTES;
/// Maximum size of a command.
pub const MAX_COMMAND_BYTES: usize = 64 * 1024;
/// Signal number used to record an attempt to obtain terminate rights on the
/// sensor process (the closest equivalent of `SIGKILL`).
pub const TERMINATE_SIGNAL: i32 = 9;

/// What the driver observed.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
#[repr(u32)]
pub enum Operation {
    /// Open for write, overwrite or supersede of a protected file.
    Write = 1,
    /// Deletion of a protected file.
    Delete = 2,
    /// Rename or hard link of, or onto, a protected file.
    Rename = 3,
    /// Change of security descriptor, owner or attributes.
    SetSecurity = 4,
    /// Handle to the sensor process with terminate, write or suspend rights.
    ProcessAccess = 5,
    /// Modification of a protected registry key (service configuration).
    Registry = 6,
}

impl Operation {
    fn from_u32(v: u32) -> Option<Self> {
        Some(match v {
            1 => Self::Write,
            2 => Self::Delete,
            3 => Self::Rename,
            4 => Self::SetSecurity,
            5 => Self::ProcessAccess,
            6 => Self::Registry,
            _ => return None,
        })
    }

    /// Short name for logs.
    pub fn as_str(self) -> &'static str {
        match self {
            Self::Write => "write",
            Self::Delete => "delete",
            Self::Rename => "rename",
            Self::SetSecurity => "set_security",
            Self::ProcessAccess => "process_access",
            Self::Registry => "registry",
        }
    }
}

/// A notification from the driver.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Notification {
    /// What was attempted.
    pub operation: Operation,
    /// Process that attempted it.
    pub pid: u32,
    /// Whether the driver denied it.
    pub blocked: bool,
    /// FILETIME of the attempt.
    pub filetime: u64,
    /// Requested access mask.
    pub desired_access: u32,
    /// Target (NT path, registry path, or empty for process access).
    pub path: String,
    /// Destination of a rename.
    pub target: Option<String>,
}

/// Errors of the protocol parser.
#[derive(Debug, thiserror::Error, PartialEq, Eq)]
pub enum ProtocolError {
    /// The buffer is shorter than the structure.
    #[error("message too short")]
    Short,
    /// Unsupported protocol version.
    #[error("unsupported protocol version {0}")]
    Version(u32),
    /// Unknown operation.
    #[error("unknown operation {0}")]
    Operation(u32),
    /// Inconsistent name lengths.
    #[error("invalid name lengths")]
    Names,
    /// A command is too large.
    #[error("command too large")]
    TooLarge,
}

fn u16_at(b: &[u8], o: usize) -> Result<u16, ProtocolError> {
    b.get(o..o + 2)
        .and_then(|s| s.try_into().ok())
        .map(u16::from_le_bytes)
        .ok_or(ProtocolError::Short)
}

fn u32_at(b: &[u8], o: usize) -> Result<u32, ProtocolError> {
    b.get(o..o + 4)
        .and_then(|s| s.try_into().ok())
        .map(u32::from_le_bytes)
        .ok_or(ProtocolError::Short)
}

fn u64_at(b: &[u8], o: usize) -> Result<u64, ProtocolError> {
    b.get(o..o + 8)
        .and_then(|s| s.try_into().ok())
        .map(u64::from_le_bytes)
        .ok_or(ProtocolError::Short)
}

fn utf16(b: &[u8]) -> String {
    let units: Vec<u16> = b
        .chunks_exact(2)
        .map(|c| u16::from_le_bytes([c[0], c[1]]))
        .collect();
    String::from_utf16_lossy(&units)
}

impl Notification {
    /// Parses a message as returned by `FilterGetMessage` (with its
    /// `FILTER_MESSAGE_HEADER`).
    pub fn parse_message(buf: &[u8]) -> Result<Self, ProtocolError> {
        Self::parse(
            buf.get(FILTER_MESSAGE_HEADER_BYTES..)
                .ok_or(ProtocolError::Short)?,
        )
    }

    /// Parses an `UNDENIA_NOTIFICATION`.
    pub fn parse(b: &[u8]) -> Result<Self, ProtocolError> {
        if b.len() < 32 {
            return Err(ProtocolError::Short);
        }
        let version = u32_at(b, 0)?;
        if version != PROTOCOL_VERSION {
            return Err(ProtocolError::Version(version));
        }
        let op = u32_at(b, 4)?;
        let operation = Operation::from_u32(op).ok_or(ProtocolError::Operation(op))?;
        let path_bytes = usize::from(u16_at(b, 28)?);
        let target_bytes = usize::from(u16_at(b, 30)?);
        if path_bytes % 2 != 0
            || target_bytes % 2 != 0
            || path_bytes + target_bytes > MAX_NAME_CHARS * 2
        {
            return Err(ProtocolError::Names);
        }
        let names = b
            .get(32..32 + path_bytes + target_bytes)
            .ok_or(ProtocolError::Short)?;
        let (p, t) = names.split_at(path_bytes);
        Ok(Self {
            operation,
            pid: u32_at(b, 8)?,
            blocked: u32_at(b, 12)? != 0,
            filetime: u64_at(b, 16)?,
            desired_access: u32_at(b, 24)?,
            path: utf16(p),
            target: (target_bytes > 0).then(|| utf16(t)),
        })
    }

    /// Converts the notification into a capture for the core. `to_win32`
    /// translates NT paths; `sensor_pid` is the pid of this service.
    pub fn to_capture(&self, to_win32: impl Fn(&str) -> String, sensor_pid: u32) -> Capture {
        let path = to_win32(&self.path);
        let file = |action| {
            Capture::File(FileOp {
                pid: self.pid,
                action,
                path: path.clone(),
            })
        };
        match self.operation {
            Operation::ProcessAccess => Capture::Signal(SignalSent {
                sender_pid: self.pid,
                target_pid: sensor_pid,
                signal: TERMINATE_SIGNAL,
            }),
            Operation::Write | Operation::SetSecurity | Operation::Registry => {
                file(FileAction::Write)
            }
            Operation::Delete => file(FileAction::Delete),
            Operation::Rename => file(FileAction::Rename {
                new_path: self.target.as_deref().map(&to_win32).unwrap_or_default(),
            }),
        }
    }
}

/// Commands sent to the driver.
#[derive(Clone, Debug, PartialEq, Eq)]
pub enum Command {
    /// Replaces the list of protected path prefixes (NT form).
    SetProtectedPaths(Vec<String>),
    /// Suspends protection until the next connection of the service (clean
    /// stop, upgrade, uninstall). Sent only when the service stops on a
    /// request from the Service Control Manager.
    EnterMaintenance,
    /// Liveness check.
    Ping,
}

impl Command {
    fn code(&self) -> u32 {
        match self {
            Command::SetProtectedPaths(_) => 1,
            Command::EnterMaintenance => 2,
            Command::Ping => 3,
        }
    }

    /// Encodes an `UNDENIA_COMMAND`.
    pub fn encode(&self) -> Result<Vec<u8>, ProtocolError> {
        let mut data = Vec::new();
        if let Command::SetProtectedPaths(paths) = self {
            // REG_MULTI_SZ layout: NUL-terminated UTF-16 strings, then an
            // empty string.
            for p in paths.iter().filter(|p| !p.is_empty()) {
                for u in p.encode_utf16().chain(std::iter::once(0)) {
                    data.extend_from_slice(&u.to_le_bytes());
                }
            }
            data.extend_from_slice(&0u16.to_le_bytes());
        }
        if 16 + data.len() > MAX_COMMAND_BYTES {
            return Err(ProtocolError::TooLarge);
        }
        let mut out = Vec::with_capacity(16 + data.len());
        out.extend_from_slice(&PROTOCOL_VERSION.to_le_bytes());
        out.extend_from_slice(&self.code().to_le_bytes());
        out.extend_from_slice(
            &u32::try_from(data.len())
                .map_err(|_| ProtocolError::TooLarge)?
                .to_le_bytes(),
        );
        out.extend_from_slice(&0u32.to_le_bytes());
        out.extend_from_slice(&data);
        Ok(out)
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use proptest::prelude::*;

    fn notification(op: u32, path: &str, target: &str) -> Vec<u8> {
        let p: Vec<u8> = path.encode_utf16().flat_map(u16::to_le_bytes).collect();
        let t: Vec<u8> = target.encode_utf16().flat_map(u16::to_le_bytes).collect();
        let mut b = vec![0u8; FILTER_MESSAGE_HEADER_BYTES];
        b.extend_from_slice(&PROTOCOL_VERSION.to_le_bytes());
        b.extend_from_slice(&op.to_le_bytes());
        b.extend_from_slice(&4242u32.to_le_bytes());
        b.extend_from_slice(&1u32.to_le_bytes());
        b.extend_from_slice(&133_000_000_000_000_000u64.to_le_bytes());
        b.extend_from_slice(&0x0001_0000u32.to_le_bytes());
        b.extend_from_slice(&(p.len() as u16).to_le_bytes());
        b.extend_from_slice(&(t.len() as u16).to_le_bytes());
        b.extend_from_slice(&p);
        b.extend_from_slice(&t);
        b.resize(RECEIVE_BUFFER_BYTES, 0);
        b
    }

    #[test]
    fn parses_notifications() {
        let n = Notification::parse_message(&notification(
            3,
            r"\Device\HarddiskVolume3\ProgramData\Undenia\state\buffer\0001.seg",
            r"\Device\HarddiskVolume3\tmp\x",
        ))
        .unwrap();
        assert_eq!(n.operation, Operation::Rename);
        assert_eq!(n.pid, 4242);
        assert!(n.blocked);
        assert_eq!(n.desired_access, 0x10000);
        assert!(n.path.ends_with("0001.seg"));
        assert_eq!(n.target.as_deref(), Some(r"\Device\HarddiskVolume3\tmp\x"));
        let c = n.to_capture(|p| p.replace(r"\Device\HarddiskVolume3", "C:"), 1);
        assert_eq!(
            c,
            Capture::File(FileOp {
                pid: 4242,
                action: FileAction::Rename {
                    new_path: r"C:\tmp\x".into()
                },
                path: r"C:\ProgramData\Undenia\state\buffer\0001.seg".into()
            })
        );
    }

    #[test]
    fn process_access_maps_to_terminate_signal() {
        let n = Notification::parse_message(&notification(5, "", "")).unwrap();
        assert_eq!(n.target, None);
        assert_eq!(
            n.to_capture(|p| p.into(), 77),
            Capture::Signal(SignalSent {
                sender_pid: 4242,
                target_pid: 77,
                signal: 9
            })
        );
        for (op, action) in [
            (1, FileAction::Write),
            (4, FileAction::Write),
            (6, FileAction::Write),
            (2, FileAction::Delete),
        ] {
            let n = Notification::parse_message(&notification(op, "p", "")).unwrap();
            assert!(
                matches!(n.to_capture(|p| p.into(), 1), Capture::File(f) if f.action == action)
            );
        }
    }

    #[test]
    fn rejects_bad_messages() {
        assert_eq!(
            Notification::parse_message(&[0; 10]),
            Err(ProtocolError::Short)
        );
        let mut b = notification(1, "x", "");
        b[16] = 9;
        assert_eq!(
            Notification::parse_message(&b),
            Err(ProtocolError::Version(9))
        );
        let b = notification(77, "x", "");
        assert_eq!(
            Notification::parse_message(&b),
            Err(ProtocolError::Operation(77))
        );
        let mut b = notification(1, "x", "");
        b[16 + 28] = 3; // odd length
        assert_eq!(Notification::parse_message(&b), Err(ProtocolError::Names));
        let mut b = notification(1, "x", "");
        b[16 + 28..16 + 30].copy_from_slice(&4000u16.to_le_bytes());
        b[16 + 30..16 + 32].copy_from_slice(&4000u16.to_le_bytes());
        assert_eq!(Notification::parse_message(&b), Err(ProtocolError::Names));
        let mut b = notification(1, "abc", "");
        b.truncate(16 + 32 + 2);
        assert_eq!(Notification::parse_message(&b), Err(ProtocolError::Short));
    }

    #[test]
    fn encodes_commands() {
        let c = Command::SetProtectedPaths(vec![r"\A".into(), String::new(), "é".into()])
            .encode()
            .unwrap();
        assert_eq!(&c[0..4], &1u32.to_le_bytes());
        assert_eq!(&c[4..8], &1u32.to_le_bytes());
        let data: Vec<u16> = c[16..]
            .chunks(2)
            .map(|x| u16::from_le_bytes([x[0], x[1]]))
            .collect();
        assert_eq!(data, [u16::from(b'\\'), u16::from(b'A'), 0, 0xe9, 0, 0]);
        assert_eq!(
            u32::from_le_bytes(c[8..12].try_into().unwrap()) as usize,
            c.len() - 16
        );
        assert_eq!(Command::EnterMaintenance.encode().unwrap().len(), 16);
        assert_eq!(Command::Ping.encode().unwrap()[4], 3);
        let huge = Command::SetProtectedPaths(vec!["x".repeat(40_000)]);
        assert_eq!(huge.encode(), Err(ProtocolError::TooLarge));
    }

    proptest! {
        #[test]
        fn parser_never_panics(b in proptest::collection::vec(any::<u8>(), 0..2200)) {
            let _ = Notification::parse_message(&b);
            let _ = Notification::parse(&b);
        }
    }
}
