// SPDX-License-Identifier: Apache-2.0

//! Local export transport: appends events and checkpoints to a JSON Lines
//! file that `undenia-verify` checks directly.
//!
//! The file `<dir>/<sensor>.jsonl` only grows. The last position written is
//! kept in `<dir>/<sensor>.stored` (replaced atomically after each flush) and
//! answers the hello of each session.

use std::fs::OpenOptions;
use std::io::Write;
use std::path::PathBuf;

use tokio::sync::mpsc;
use tokio_stream::wrappers::ReceiverStream;

use super::proto::Batch;
use super::{Ack, BoxFuture, Session, Transport};
use crate::error::{Result, SensorError};
use crate::secure_file;

/// File transport.
#[derive(Clone, Debug)]
pub struct FileTransport {
    dir: PathBuf,
    sensor: String,
}

impl FileTransport {
    /// Writes the export of `sensor` into `dir` (created with mode 0700 if
    /// needed).
    pub fn new(dir: PathBuf, sensor: undenia_format::Uuid7) -> Result<Self> {
        secure_file::ensure_private_dir(&dir)?;
        Ok(Self {
            dir,
            sensor: sensor.to_string(),
        })
    }

    /// Path of the export for a sensor.
    pub fn export_path(&self, sensor: &str) -> PathBuf {
        self.dir.join(format!("{sensor}.jsonl"))
    }

    fn stored_path(&self, sensor: &str) -> PathBuf {
        self.dir.join(format!("{sensor}.stored"))
    }

    fn stored(&self, sensor: &str) -> Option<u64> {
        std::fs::read_to_string(self.stored_path(sensor))
            .ok()
            .and_then(|s| s.trim().parse().ok())
    }

    fn write_batch(&self, b: &Batch) -> Result<Option<u64>> {
        if b.sensor != self.sensor {
            return Err(SensorError::Transport("batch for another sensor".into()));
        }
        let mut stored = self.stored(&b.sensor);
        if b.events.is_empty() && b.checkpoints.is_empty() {
            return Ok(stored);
        }
        let path = self.export_path(&b.sensor);
        let mut o = OpenOptions::new();
        o.create(true).append(true);
        #[cfg(unix)]
        {
            use std::os::unix::fs::OpenOptionsExt;
            o.mode(0o600);
        }
        let mut f = o
            .open(&path)
            .map_err(|e| SensorError::io(format!("opening {}", path.display()), e))?;
        let mut buf = Vec::new();
        // Events first, then the checkpoints that sign them.
        for e in &b.events {
            let ev = undenia_format::Event::parse(&e.event_jcs)?;
            if stored.is_some_and(|s| ev.seq <= s) {
                continue;
            }
            buf.extend_from_slice(&e.event_jcs);
            buf.push(b'\n');
            stored = Some(ev.seq);
        }
        for c in &b.checkpoints {
            buf.extend_from_slice(&c.checkpoint_jcs);
            buf.push(b'\n');
        }
        f.write_all(&buf)
            .and_then(|_| f.sync_data())
            .map_err(|e| SensorError::io(format!("writing {}", path.display()), e))?;
        if let Some(s) = stored {
            secure_file::write_atomic(
                &self.stored_path(&b.sensor),
                s.to_string().as_bytes(),
                0o600,
            )?;
        }
        Ok(stored)
    }
}

impl Transport for FileTransport {
    fn connect(&self) -> BoxFuture<'_, Result<Session>> {
        let this = self.clone();
        Box::pin(async move {
            let resume = this.stored(&this.sensor);
            let (tx, mut rx) = mpsc::channel::<Batch>(16);
            let (ack_tx, ack_rx) = mpsc::channel::<Result<Ack>>(16);
            tokio::spawn(async move {
                while let Some(b) = rx.recv().await {
                    let t = this.clone();
                    let r = tokio::task::spawn_blocking(move || t.write_batch(&b))
                        .await
                        .map_err(|e| SensorError::Transport(e.to_string()))
                        .and_then(|r| r);
                    let msg = match r {
                        Ok(Some(s)) => Ok(Ack::Upto(s)),
                        // Nothing stored yet: no acknowledgement.
                        Ok(None) => continue,
                        Err(e) => Err(e),
                    };
                    let failed = msg.is_err();
                    if ack_tx.send(msg).await.is_err() || failed {
                        break;
                    }
                }
            });
            Ok(Session {
                tx,
                acks: Box::pin(ReceiverStream::new(ack_rx)),
                resume: Some(resume),
            })
        })
    }

    fn describe(&self) -> String {
        format!("file {}", self.dir.display())
    }
}
