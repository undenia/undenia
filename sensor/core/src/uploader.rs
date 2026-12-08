// SPDX-License-Identifier: Apache-2.0

//! Sends the journal to the ingestion service and trims it on
//! acknowledgement.
//!
//! Resumption follows `BatchAck.stored_seq`: after each (re)connection the
//! uploader learns the highest stored position and starts after it.
//! `BatchAck.has_stored` tells "event 0 stored" from "nothing stored"; a
//! service that does not set it answers an ambiguous `stored_seq` of 0, and
//! position 0 is then re-sent (services deduplicate) and never trimmed from
//! the journal on that answer alone.
//! Checkpoints are re-sent only when their position is above the resume
//! point: a later checkpoint always covers an earlier one.
//!
//! Reconnection uses exponential backoff with full jitter between
//! `backoff_min` and `backoff_max`. A session that receives no
//! acknowledgement for `timeout` while data is in flight is abandoned.

use std::sync::{Arc, Mutex};
use std::time::Duration;

use tokio::sync::watch;
use tokio::time::{sleep, timeout, Instant};
use tokio_stream::StreamExt;
use undenia_format::Uuid7;

use crate::error::{Result, SensorError};
use crate::journal::{Cursor, Journal, Record};
use crate::stats::{Stats, NONE};
use crate::transport::proto::{Batch, CheckpointEnvelope, EventEnvelope};
use crate::transport::{Ack, Session, Transport};

/// Maximum bytes of canonical JSON per batch.
pub const MAX_BATCH_BYTES: usize = 4 * 1024 * 1024;
const POLL: Duration = Duration::from_millis(200);

/// Uploader settings.
#[derive(Clone, Debug)]
pub struct UploaderConfig {
    /// Maximum events per batch.
    pub batch_max_events: usize,
    /// Maximum unacknowledged events.
    pub max_in_flight: u64,
    /// Minimum reconnection delay.
    pub backoff_min: Duration,
    /// Maximum reconnection delay.
    pub backoff_max: Duration,
    /// Connection, hello and acknowledgement timeout.
    pub timeout: Duration,
    /// How long to keep sending after shutdown is requested.
    pub drain_timeout: Duration,
}

impl Default for UploaderConfig {
    fn default() -> Self {
        Self {
            batch_max_events: 500,
            max_in_flight: 20_000,
            backoff_min: Duration::from_millis(500),
            backoff_max: Duration::from_secs(60),
            timeout: Duration::from_secs(15),
            drain_timeout: Duration::from_secs(5),
        }
    }
}

/// Exponential backoff with full jitter.
#[derive(Clone, Debug)]
pub struct Backoff {
    min: Duration,
    max: Duration,
    cur: Duration,
}

impl Backoff {
    /// New backoff.
    pub fn new(min: Duration, max: Duration) -> Self {
        Self { min, max, cur: min }
    }

    /// Next delay, in `[min, current]`; the current bound doubles up to max.
    pub fn next_delay(&mut self) -> Duration {
        let span = self.cur.saturating_sub(self.min).as_millis() as u64;
        let mut r = [0u8; 8];
        let jitter = if span > 0 && getrandom::fill(&mut r).is_ok() {
            u64::from_le_bytes(r) % (span + 1)
        } else {
            0
        };
        let d = self.min + Duration::from_millis(jitter);
        self.cur = (self.cur * 2).min(self.max);
        d
    }

    /// Back to the minimum after a successful connection.
    pub fn reset(&mut self) {
        self.cur = self.min;
    }
}

enum End {
    Shutdown,
    Closed,
}

/// The uploader task.
pub struct Uploader<T: Transport> {
    transport: T,
    journal: Arc<Mutex<Journal>>,
    sensor: Uuid7,
    stats: Arc<Stats>,
    cfg: UploaderConfig,
}

impl<T: Transport> std::fmt::Debug for Uploader<T> {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("Uploader")
            .field("transport", &self.transport.describe())
            .finish_non_exhaustive()
    }
}

async fn read_journal(
    j: &Arc<Mutex<Journal>>,
    cursor: Cursor,
    n: usize,
) -> Result<(Vec<Record>, Cursor)> {
    let j = j.clone();
    tokio::task::spawn_blocking(move || {
        let mut c = cursor;
        let mut g = j
            .lock()
            .map_err(|_| SensorError::Journal("journal lock poisoned".into()))?;
        let r = g.read(&mut c, n, MAX_BATCH_BYTES)?;
        Ok((r, c))
    })
    .await
    .map_err(|e| SensorError::Journal(e.to_string()))?
}

async fn ack_journal(j: &Arc<Mutex<Journal>>, seq: u64) -> Result<(u64, Cursor)> {
    let j = j.clone();
    tokio::task::spawn_blocking(move || {
        let mut g = j
            .lock()
            .map_err(|_| SensorError::Journal("journal lock poisoned".into()))?;
        g.ack(seq)?;
        Ok((g.bytes(), g.start()))
    })
    .await
    .map_err(|e| SensorError::Journal(e.to_string()))?
}

impl<T: Transport> Uploader<T> {
    /// Creates the uploader.
    pub fn new(
        transport: T,
        journal: Arc<Mutex<Journal>>,
        sensor: Uuid7,
        stats: Arc<Stats>,
        cfg: UploaderConfig,
    ) -> Self {
        Self {
            transport,
            journal,
            sensor,
            stats,
            cfg,
        }
    }

    /// Runs until `shutdown` becomes true and the journal is drained (or the
    /// drain timeout expires).
    pub async fn run(self, mut shutdown: watch::Receiver<bool>) -> Result<()> {
        let mut backoff = Backoff::new(self.cfg.backoff_min, self.cfg.backoff_max);
        loop {
            match self.session(&mut shutdown, &mut backoff).await {
                Ok(End::Shutdown) => return Ok(()),
                Ok(End::Closed) => {
                    tracing::info!(target = %self.transport.describe(), "upload session closed");
                }
                Err(e @ SensorError::ChainDiverged { .. }) => {
                    Stats::add(&self.stats.upload_errors, 1);
                    tracing::error!(error = %e, "ingestion and local chain disagree; events are kept locally");
                    backoff = Backoff::new(self.cfg.backoff_max, self.cfg.backoff_max);
                }
                Err(e) => {
                    Stats::add(&self.stats.upload_errors, 1);
                    tracing::warn!(error = %e, target = %self.transport.describe(), "upload failed");
                }
            }
            if *shutdown.borrow() {
                return Ok(());
            }
            let d = backoff.next_delay();
            tokio::select! {
                _ = sleep(d) => {}
                _ = shutdown.changed() => return Ok(()),
            }
        }
    }

    fn check_stored(&self, stored: u64) -> Result<()> {
        let head = Stats::get(&self.stats.head_seq);
        if head == NONE || stored > head {
            return Err(SensorError::ChainDiverged {
                stored,
                local: (head != NONE).then_some(head),
            });
        }
        Ok(())
    }

    async fn session(
        &self,
        shutdown: &mut watch::Receiver<bool>,
        backoff: &mut Backoff,
    ) -> Result<End> {
        let Session {
            tx,
            mut acks,
            resume,
        } = timeout(self.cfg.timeout, self.transport.connect())
            .await
            .map_err(|_| SensorError::Transport("connect timeout".into()))??;
        let sensor = self.sensor.to_string();
        let stored: Option<u64> = match resume {
            Some(r) => r,
            None => {
                let hello = Batch {
                    sensor: sensor.clone(),
                    events: Vec::new(),
                    checkpoints: Vec::new(),
                };
                tx.send(hello)
                    .await
                    .map_err(|_| SensorError::Transport("session closed".into()))?;
                match timeout(self.cfg.timeout, acks.next()).await {
                    // Nothing stored, or only event 0 (re-sent, deduplicated).
                    Ok(Some(Ok(Ack::ZeroOrNothing))) => None,
                    Ok(Some(Ok(Ack::Upto(a)))) => Some(a),
                    Ok(Some(Err(e))) => return Err(e),
                    Ok(None) => return Ok(End::Closed),
                    Err(_) => return Err(SensorError::Transport("no answer to hello".into())),
                }
            }
        };
        if let Some(s) = stored {
            self.check_stored(s)?;
            let (bytes, _) = ack_journal(&self.journal, s).await?;
            Stats::set(&self.stats.acked_seq, s);
            Stats::set(&self.stats.buffer_bytes, bytes);
        }
        backoff.reset();
        tracing::info!(target = %self.transport.describe(), resume = ?stored, "upload session open");

        let resume_from = stored;
        let mut cursor = {
            self.journal
                .lock()
                .map_err(|_| SensorError::Journal("lock".into()))?
                .start()
        };
        let mut last_sent = stored;
        let mut acked = stored;
        let mut last_progress = Instant::now();
        let mut draining_since: Option<Instant> = (*shutdown.borrow()).then(Instant::now);
        loop {
            let in_flight = match (last_sent, acked) {
                (Some(s), Some(a)) => s.saturating_sub(a),
                (Some(s), None) => s + 1,
                _ => 0,
            };
            let mut sent_any = false;
            let mut at_end = false;
            if in_flight < self.cfg.max_in_flight {
                let (recs, c) =
                    read_journal(&self.journal, cursor, self.cfg.batch_max_events).await?;
                cursor = c;
                at_end = recs.is_empty();
                let mut batch = Batch {
                    sensor: sensor.clone(),
                    events: Vec::new(),
                    checkpoints: Vec::new(),
                };
                for r in recs {
                    match r {
                        Record::Event { seq, jcs } => {
                            if last_sent.is_none_or(|s| seq > s) {
                                batch.events.push(EventEnvelope { event_jcs: jcs });
                                last_sent = Some(seq);
                            }
                        }
                        Record::Checkpoint { seq, jcs } => {
                            if resume_from.is_none_or(|s| seq > s) {
                                batch.checkpoints.push(CheckpointEnvelope {
                                    checkpoint_jcs: jcs,
                                });
                            }
                        }
                    }
                }
                if !batch.events.is_empty() || !batch.checkpoints.is_empty() {
                    if in_flight == 0 {
                        last_progress = Instant::now();
                    }
                    tx.send(batch)
                        .await
                        .map_err(|_| SensorError::Transport("session closed".into()))?;
                    Stats::add(&self.stats.batches_sent, 1);
                    sent_any = true;
                }
            }
            let all_acked = last_sent.is_none() || acked >= last_sent;
            if let Some(t) = draining_since {
                if (at_end && all_acked) || t.elapsed() >= self.cfg.drain_timeout {
                    return Ok(End::Shutdown);
                }
            }
            if !all_acked && last_progress.elapsed() >= self.cfg.timeout {
                return Err(SensorError::Transport("acknowledgement timeout".into()));
            }
            let wait = if sent_any { Duration::ZERO } else { POLL };
            tokio::select! {
                biased;
                a = acks.next() => match a {
                    // `stored_seq = 0` without `has_stored` may mean that
                    // nothing is stored: never trim the journal on it. The
                    // service answered, so the session is alive; the next
                    // unambiguous acknowledgement covers event 0.
                    Some(Ok(Ack::ZeroOrNothing)) => {
                        last_progress = Instant::now();
                    }
                    Some(Ok(Ack::Upto(a))) => {
                        if last_sent.is_some_and(|s| a > s) {
                            self.check_stored(a)?;
                        }
                        if acked.is_none_or(|x| a > x) {
                            let (bytes, _) = ack_journal(&self.journal, a).await?;
                            acked = Some(a);
                            last_progress = Instant::now();
                            Stats::set(&self.stats.acked_seq, a);
                            Stats::set(&self.stats.buffer_bytes, bytes);
                        }
                    }
                    Some(Err(e)) => return Err(e),
                    None => return Ok(End::Closed),
                },
                _ = shutdown.changed(), if draining_since.is_none() => {
                    draining_since = Some(Instant::now());
                }
                _ = sleep(wait) => {}
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn backoff_bounds() {
        let mut b = Backoff::new(Duration::from_millis(100), Duration::from_millis(1000));
        for _ in 0..20 {
            let d = b.next_delay();
            assert!(d >= Duration::from_millis(100) && d <= Duration::from_millis(1000));
        }
        b.reset();
        assert_eq!(b.next_delay(), Duration::from_millis(100));
    }
}
