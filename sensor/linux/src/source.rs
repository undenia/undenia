// SPDX-License-Identifier: Apache-2.0

//! The eBPF capture source: reads the ring buffer, assembles observations,
//! keeps the kernel's tracked set up to date and reports drops.

use std::time::Duration;

use aya::maps::{HashMap as BpfHashMap, MapData, PerCpuArray, RingBuf};
use tokio::io::unix::AsyncFd;
use tokio::sync::watch;
use undenia_sensor_core::model::Observed;
use undenia_sensor_core::pipeline::CaptureSender;

use crate::assemble::Assembler;
use crate::decode::decode;
use crate::loader::{online_cpus, total_drops};
use crate::perf::Companions;
use crate::procfs::ProcFs;

/// Wall-clock time of an observation (the kernel's monotonic timestamp is
/// not converted: `time` is informational, order comes from the chain).
fn now() -> undenia_sensor_core::undenia_format::Timestamp {
    undenia_sensor_core::ids::now()
}

/// Runs until `shutdown`.
pub async fn run(
    ring: RingBuf<MapData>,
    mut tracked: BpfHashMap<MapData, u32, u8>,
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
                            if let Some(pid) = out.track {
                                if tracked.insert(&pid, &1, 0).is_err() {
                                    tracing::warn!(pid, "kernel tracking table full");
                                }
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

/// Adds already-running agent processes to the kernel's tracked set.
pub fn seed_tracked(
    tracked: &mut BpfHashMap<MapData, u32, u8>,
    pids: impl IntoIterator<Item = u32>,
) {
    for p in pids {
        let _ = tracked.insert(&p, &1, 0);
    }
}
