// SPDX-License-Identifier: Apache-2.0

//! The SDK named pipe (`\\.\pipe\undenia-sdk`).
//!
//! Security:
//!
//! - protected DACL ([`crate::security::pipe_sddl`]): SYSTEM, Administrators
//!   and the configured SIDs may read and write data; nobody else may
//!   connect; network logons are denied and remote clients are rejected
//!   (`PIPE_REJECT_REMOTE_CLIENTS`);
//! - clients are not granted `FILE_CREATE_PIPE_INSTANCE`, and the first
//!   instance is created with `FILE_FLAG_FIRST_PIPE_INSTANCE`: if another
//!   process already owns the name (pipe squatting), the service fails to
//!   start instead of serving under a name it does not control;
//! - the sender is identified by the kernel (`GetNamedPipeClientProcessId`)
//!   and its token; the message cannot claim an identity;
//! - lines are bounded, connections limited in number and rate, idle
//!   connections closed.

use std::os::windows::io::AsRawHandle;
use std::sync::Arc;
use std::time::Duration;

use tokio::io::{AsyncBufReadExt, AsyncWriteExt, BufReader};
use tokio::net::windows::named_pipe::{NamedPipeServer, PipeMode, ServerOptions};
use tokio::sync::{watch, Semaphore};
use undenia_sensor_core::model::{Capture, Observed, PeerCred};
use undenia_sensor_core::pipeline::CaptureSender;
use undenia_sensor_core::stats::Stats;
use windows_sys::Win32::System::Pipes::GetNamedPipeClientProcessId;

use super::acl::SecurityDescriptor;
use crate::decode::UNKNOWN_UID;
use crate::error::{Result, WinError};

/// Pipe server settings.
#[derive(Clone, Debug)]
pub struct PipeSettings {
    /// Full pipe name.
    pub name: String,
    /// SDDL of the pipe.
    pub sddl: String,
    /// Maximum line size.
    pub max_message_bytes: usize,
    /// Maximum concurrent connections.
    pub max_connections: usize,
    /// Messages per second per connection.
    pub max_messages_per_sec: u32,
    /// Idle timeout.
    pub idle_timeout: Duration,
}

fn create(s: &PipeSettings, sd: &SecurityDescriptor, first: bool) -> Result<NamedPipeServer> {
    let mut attrs = sd.attributes();
    let mut opts = ServerOptions::new();
    opts.first_pipe_instance(first)
        .reject_remote_clients(true)
        .pipe_mode(PipeMode::Byte)
        .max_instances(s.max_connections.clamp(1, 254))
        .in_buffer_size(64 * 1024)
        .out_buffer_size(4 * 1024);
    // SAFETY: `attrs` points to a valid SECURITY_ATTRIBUTES whose descriptor
    // (`sd`) outlives the call.
    unsafe {
        opts.create_with_security_attributes_raw(
            &s.name,
            (&mut attrs as *mut windows_sys::Win32::Security::SECURITY_ATTRIBUTES).cast(),
        )
    }
    .map_err(|e| WinError::io(format!("creating pipe {}", s.name), e))
}

/// The first pipe instance, created before the service reports running so
/// that a squatted name is detected at start.
#[derive(Debug)]
pub struct BoundPipe {
    first: NamedPipeServer,
    sd: Arc<SecurityDescriptor>,
    settings: PipeSettings,
}

/// Creates the first instance (must run inside a Tokio runtime).
pub fn bind(settings: PipeSettings) -> Result<BoundPipe> {
    let sd = Arc::new(SecurityDescriptor::from_sddl(&settings.sddl)?);
    let first = create(&settings, &sd, true)?;
    Ok(BoundPipe {
        first,
        sd,
        settings,
    })
}

fn client_pid(p: &NamedPipeServer) -> Option<u32> {
    let mut pid = 0u32;
    // SAFETY: the handle is a connected pipe owned by `p`; `pid` is a valid
    // out pointer.
    let ok = unsafe { GetNamedPipeClientProcessId(p.as_raw_handle().cast(), &mut pid) };
    (ok != 0 && pid != 0).then_some(pid)
}

/// Serves the pipe until `shutdown` becomes true.
pub async fn serve(
    bound: BoundPipe,
    sender: CaptureSender,
    stats: Arc<Stats>,
    mut shutdown: watch::Receiver<bool>,
) -> Result<()> {
    let BoundPipe {
        first,
        sd,
        settings,
    } = bound;
    let s = Arc::new(settings);
    let limit = Arc::new(Semaphore::new(s.max_connections));
    let mut server = first;
    loop {
        tokio::select! {
            r = server.connect() => {
                if let Err(e) = r {
                    tracing::warn!(error = %e, "sdk pipe connect failed");
                    tokio::time::sleep(Duration::from_millis(100)).await;
                }
                let next = loop {
                    match create(&s, &sd, false) {
                        Ok(n) => break n,
                        Err(e) => {
                            tracing::warn!(error = %e, "creating sdk pipe instance");
                            tokio::time::sleep(Duration::from_secs(1)).await;
                        }
                    }
                };
                let client = std::mem::replace(&mut server, next);
                let Ok(permit) = limit.clone().try_acquire_owned() else {
                    Stats::add(&stats.sdk_rejected, 1);
                    continue;
                };
                let (s, sender, stats) = (s.clone(), sender.clone(), stats.clone());
                tokio::spawn(async move {
                    let _permit = permit;
                    if let Err(e) = connection(client, &s, &sender, &stats).await {
                        tracing::debug!(error = %e, "sdk connection closed");
                    }
                });
            }
            _ = shutdown.changed() => break,
        }
    }
    Ok(())
}

struct Bucket {
    tokens: f64,
    rate: f64,
    last: tokio::time::Instant,
}

impl Bucket {
    fn take(&mut self) -> bool {
        let now = tokio::time::Instant::now();
        self.tokens =
            (self.tokens + now.duration_since(self.last).as_secs_f64() * self.rate).min(self.rate);
        self.last = now;
        if self.tokens >= 1.0 {
            self.tokens -= 1.0;
            true
        } else {
            false
        }
    }
}

async fn connection(
    pipe: NamedPipeServer,
    s: &PipeSettings,
    sender: &CaptureSender,
    stats: &Stats,
) -> Result<()> {
    let pid = client_pid(&pipe);
    let uid = pid
        .and_then(super::procinfo::user_rid_of)
        .unwrap_or(UNKNOWN_UID);
    let peer = PeerCred { pid, uid, gid: 0 };
    let (rd, mut wr) = tokio::io::split(pipe);
    let mut rd = BufReader::new(rd);
    let mut bucket = Bucket {
        tokens: f64::from(s.max_messages_per_sec),
        rate: f64::from(s.max_messages_per_sec),
        last: tokio::time::Instant::now(),
    };
    let mut line = Vec::new();
    loop {
        line.clear();
        let n = tokio::time::timeout(
            s.idle_timeout,
            read_line_bounded(&mut rd, &mut line, s.max_message_bytes),
        )
        .await
        .map_err(|_| WinError::Service("idle sdk connection".into()))??;
        if n == 0 {
            return Ok(());
        }
        let trimmed = line.strip_suffix(b"\r").unwrap_or(&line);
        if trimmed.is_empty() {
            continue;
        }
        let reply = if !bucket.take() {
            Stats::add(&stats.sdk_rejected, 1);
            r#"{"ok":false,"error":"rate limited"}"#.to_owned()
        } else if line.len() > s.max_message_bytes {
            Stats::add(&stats.sdk_rejected, 1);
            r#"{"ok":false,"error":"message too large"}"#.to_owned()
        } else {
            match undenia_sensor_core::sdk::parse_message(trimmed, peer) {
                Ok(app) => {
                    if !sender.send(Observed {
                        time: undenia_sensor_core::ids::now(),
                        capture: Capture::App(app),
                    }) {
                        return Ok(());
                    }
                    r#"{"ok":true}"#.to_owned()
                }
                Err(e) => {
                    Stats::add(&stats.sdk_rejected, 1);
                    serde_json::json!({"ok": false, "error": e.to_string()}).to_string()
                }
            }
        };
        // The SDKs write and close without reading: a failed reply is not an
        // error of the message.
        let _ = wr.write_all(format!("{reply}\n").as_bytes()).await;
    }
}

async fn read_line_bounded<R: AsyncBufReadExt + Unpin>(
    r: &mut R,
    out: &mut Vec<u8>,
    max: usize,
) -> Result<usize> {
    let mut total = 0usize;
    loop {
        let buf = r
            .fill_buf()
            .await
            .map_err(|e| WinError::io("sdk read", e))?;
        if buf.is_empty() {
            return Ok(total);
        }
        let (chunk, done) = match buf.iter().position(|&b| b == b'\n') {
            Some(i) => (&buf[..i], Some(i + 1)),
            None => (buf, None),
        };
        if out.len() <= max {
            let room = max + 1 - out.len();
            out.extend_from_slice(&chunk[..chunk.len().min(room)]);
        }
        let used = done.unwrap_or(buf.len());
        total += used;
        r.consume(used);
        if done.is_some() {
            return Ok(total);
        }
    }
}
