// SPDX-License-Identifier: Apache-2.0

//! The eBPF capture source: reads the ring buffer, assembles observations,
//! keeps the kernel's tracked set up to date and reports drops.

use std::time::Duration;

use aya::maps::{HashMap as BpfHashMap, MapData, MapError, PerCpuArray, RingBuf};
use tokio::io::unix::AsyncFd;
use tokio::sync::watch;
use undenia_sensor_core::model::Observed;
use undenia_sensor_core::pipeline::CaptureSender;
use undenia_sensor_ebpf_common::probation;

use crate::assemble::{Assembler, Output};
use crate::decode::decode;
use crate::loader::{online_cpus, total_drops};
use crate::perf::Companions;
use crate::procfs::ProcFs;

/// Wall-clock time of an observation (the kernel's monotonic timestamp is
/// not converted: `time` is informational, order comes from the chain).
fn now() -> undenia_sensor_core::undenia_format::Timestamp {
    undenia_sensor_core::ids::now()
}

/// The kernel's sets of processes.
pub struct Processes {
    /// Agent processes.
    pub tracked: BpfHashMap<MapData, u32, u8>,
    /// Processes under observation (read only here).
    pub probation: BpfHashMap<MapData, u32, [u64; 2]>,
    /// Observations dismissed.
    pub cleared: BpfHashMap<MapData, u32, u64>,
}

impl std::fmt::Debug for Processes {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("Processes").finish_non_exhaustive()
    }
}

impl Processes {
    /// Whether the kernel lets this process use the maps now.
    pub fn usable(&self) -> bool {
        !matches!(self.tracked.get(&0, 0), Err(MapError::SyscallError(_)))
    }

    /// Applies the decisions taken on one record. Returns how many operations
    /// of a process just recognized were not recorded.
    fn apply(&mut self, out: &Output) -> u64 {
        let mut skipped = 0;
        if let Some(pid) = out.track {
            if self.tracked.insert(&pid, &1, 0).is_err() {
                tracing::warn!(pid, "kernel tracking table full");
            }
            skipped = self
                .probation
                .get(&pid, 0)
                .map_or(0, |p| p[probation::SKIPPED]);
        }
        if let Some(pid) = out.untrack {
            let _ = self.tracked.remove(&pid);
        }
        if let Some((pid, start)) = out.clear {
            // Failing only makes the kernel observe the process for longer.
            let _ = self.cleared.insert(&pid, &start, 0);
        }
        skipped
    }

    /// Adds already-running agent processes to the kernel's tracked set.
    pub fn seed(&mut self, pids: impl IntoIterator<Item = u32>) {
        for p in pids {
            let _ = self.tracked.insert(&p, &1, 0);
        }
    }
}

/// Runs until `shutdown`.
pub async fn run(
    ring: RingBuf<MapData>,
    mut processes: Processes,
    drops: PerCpuArray<MapData, u64>,
    companions: Companions,
    mut assembler: Assembler<ProcFs>,
    sender: CaptureSender,
    mut shutdown: watch::Receiver<bool>,
) -> std::io::Result<()> {
    // `AsyncFd::new` is deprecated in favor of the `unsafe` `register`, for
    // types whose descriptor could be closed while registered. `RingBuf`
    // owns its descriptor (`OwnedFd` inside `MapData`) for as long as the
    // `AsyncFd` holds it, so the safe constructor is sound here.
    #[allow(deprecated)]
    let mut fd = AsyncFd::new(ring)?;
    let mut tick = tokio::time::interval(Duration::from_secs(1));
    let mut last_drops = 0u64;
    let mut malformed = 0u64;
    let mut uncovered = Vec::new();
    loop {
        tokio::select! {
            guard = fd.readable_mut() => {
                let mut guard = guard?;
                let ring = guard.get_inner_mut();
                while let Some(item) = ring.next() {
                    match decode(&item) {
                        Ok(rec) => {
                            let out = assembler.on_record(rec);
                            let skipped = processes.apply(&out);
                            if skipped > 0 {
                                sender.lost(skipped);
                                tracing::warn!(skipped, "operations of an agent not recorded before it was recognized");
                            }
                            if let Some(c) = out.capture {
                                if !sender.send(Observed { time: now(), capture: c }) {
                                    return Ok(());
                                }
                            }
                        }
                        Err(e) => {
                            malformed += 1;
                            tracing::debug!(error = %e, malformed, "malformed ring buffer record");
                        }
                    }
                }
                guard.clear_ready();
            }
            _ = tick.tick() => {
                let d = total_drops(&drops);
                if d > last_drops {
                    sender.lost(d - last_drops);
                    tracing::warn!(dropped = d - last_drops, "kernel ring buffer full: records lost");
                    last_drops = d;
                }
                // A CPU brought online after the start: the sensor no longer
                // has the privileges to cover it.
                if !companions.is_empty() {
                    let now = companions.uncovered(&online_cpus().unwrap_or_default());
                    if now != uncovered && !now.is_empty() {
                        tracing::warn!(cpus = ?now, "file operations on CPUs added after the start are not captured: restart the sensor");
                    }
                    uncovered = now;
                }
            }
            _ = shutdown.changed() => return Ok(()),
        }
    }
}
