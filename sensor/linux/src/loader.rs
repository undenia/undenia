// SPDX-License-Identifier: Apache-2.0

//! Loading and attaching the eBPF programs (Aya).

use std::path::Path;

use aya::maps::{HashMap as BpfHashMap, MapData, PerCpuArray, RingBuf};
use aya::programs::TracePoint;
use aya::{Ebpf, EbpfLoader};
use undenia_sensor_ebpf_common::{LAYOUT_GLOBAL, SENSOR_PID_GLOBAL};

use crate::perf::Companions;
use crate::source::Processes;
use crate::tracefs::{read_layout, Tracefs};

/// One program and the tracepoints it attaches to.
struct Attach {
    program: &'static str,
    tracepoints: &'static [(&'static str, &'static str)],
    required: bool,
}

/// Every program. File syscalls that do not exist on an architecture
/// (`open`, `creat`, `unlink`, `rmdir`, `rename` on arm64) are optional.
const PROGRAMS: &[Attach] = &[
    Attach {
        program: "undenia_sched_process_exec",
        tracepoints: &[("sched", "sched_process_exec")],
        required: true,
    },
    Attach {
        program: "undenia_sys_enter_execve",
        tracepoints: &[("syscalls", "sys_enter_execve")],
        required: true,
    },
    Attach {
        program: "undenia_sys_enter_execveat",
        tracepoints: &[("syscalls", "sys_enter_execveat")],
        required: false,
    },
    Attach {
        program: "undenia_sched_process_fork",
        tracepoints: &[("sched", "sched_process_fork")],
        required: true,
    },
    Attach {
        program: "undenia_sched_process_exit",
        tracepoints: &[("sched", "sched_process_exit")],
        required: true,
    },
    Attach {
        program: "undenia_sys_enter_exit_group",
        tracepoints: &[("syscalls", "sys_enter_exit_group")],
        required: false,
    },
    Attach {
        program: "undenia_sys_enter_openat",
        tracepoints: &[("syscalls", "sys_enter_openat")],
        required: true,
    },
    Attach {
        program: "undenia_sys_enter_openat2",
        tracepoints: &[("syscalls", "sys_enter_openat2")],
        required: false,
    },
    Attach {
        program: "undenia_sys_enter_open",
        tracepoints: &[("syscalls", "sys_enter_open")],
        required: false,
    },
    Attach {
        program: "undenia_sys_enter_creat",
        tracepoints: &[("syscalls", "sys_enter_creat")],
        required: false,
    },
    Attach {
        program: "undenia_sys_enter_unlinkat",
        tracepoints: &[("syscalls", "sys_enter_unlinkat")],
        required: true,
    },
    Attach {
        program: "undenia_sys_enter_unlink",
        tracepoints: &[("syscalls", "sys_enter_unlink")],
        required: false,
    },
    Attach {
        program: "undenia_sys_enter_rmdir",
        tracepoints: &[("syscalls", "sys_enter_rmdir")],
        required: false,
    },
    Attach {
        program: "undenia_sys_enter_renameat",
        tracepoints: &[
            ("syscalls", "sys_enter_renameat"),
            ("syscalls", "sys_enter_renameat2"),
        ],
        required: true,
    },
    Attach {
        program: "undenia_sys_enter_rename",
        tracepoints: &[("syscalls", "sys_enter_rename")],
        required: false,
    },
    Attach {
        program: "undenia_sys_exit_file",
        tracepoints: &[
            ("syscalls", "sys_exit_openat"),
            ("syscalls", "sys_exit_openat2"),
            ("syscalls", "sys_exit_open"),
            ("syscalls", "sys_exit_creat"),
            ("syscalls", "sys_exit_unlinkat"),
            ("syscalls", "sys_exit_unlink"),
            ("syscalls", "sys_exit_rmdir"),
            ("syscalls", "sys_exit_renameat"),
            ("syscalls", "sys_exit_renameat2"),
            ("syscalls", "sys_exit_rename"),
        ],
        required: true,
    },
];

/// Errors.
#[derive(Debug, thiserror::Error)]
pub enum LoadError {
    /// tracefs problem.
    #[error(transparent)]
    Tracefs(#[from] crate::tracefs::TracefsError),
    /// Loading failed (verifier, permissions).
    #[error("loading eBPF programs: {0}")]
    Load(String),
    /// A required program could not be attached.
    #[error("attaching {0} to {1}: {2}")]
    Attach(&'static str, String, String),
    /// A map is missing from the object.
    #[error("eBPF object has no map {0}")]
    Map(&'static str),
    /// The perf events that this kernel needs on every CPU could not be opened:
    /// file operations would be lost without a trace.
    #[error("perf events on every CPU: {0}")]
    Companions(String),
    /// The object file is not trusted.
    #[error("eBPF object {0}: {1}")]
    Object(String, String),
}

/// Loaded programs and the maps userspace uses.
pub struct Probes {
    /// Keeps programs and links alive.
    pub ebpf: Ebpf,
    /// Records.
    pub ring: RingBuf<MapData>,
    /// Processes the kernel records.
    pub processes: Processes,
    /// Dropped records per CPU.
    pub drops: PerCpuArray<MapData, u64>,
    /// Perf events that keep the programs running on every CPU.
    pub companions: Companions,
    /// Attached tracepoints.
    pub attached: Vec<String>,
    /// Optional tracepoints that could not be attached.
    pub skipped: Vec<String>,
}

impl std::fmt::Debug for Probes {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("Probes")
            .field("attached", &self.attached.len())
            .field("skipped", &self.skipped)
            .finish_non_exhaustive()
    }
}

/// Reads an eBPF object from disk after checking that only root can change
/// it (it runs in the kernel).
pub fn read_object(path: &Path) -> Result<Vec<u8>, LoadError> {
    use std::os::unix::fs::MetadataExt;
    let err = |m: &str| LoadError::Object(path.display().to_string(), m.into());
    let meta = std::fs::symlink_metadata(path).map_err(|e| err(&e.to_string()))?;
    if !meta.file_type().is_file() {
        return Err(err("not a regular file"));
    }
    if meta.uid() != 0 || meta.mode() & 0o022 != 0 {
        return Err(err(
            "must be owned by root and not writable by group or others",
        ));
    }
    if meta.len() > 16 * 1024 * 1024 {
        return Err(err("too large"));
    }
    std::fs::read(path).map_err(|e| err(&e.to_string()))
}

/// Loads `object`, attaches every program, and returns the maps.
pub fn load(
    object: &[u8],
    sensor_pid: u32,
    ring_bytes: u32,
    max_tracked: u32,
) -> Result<Probes, LoadError> {
    let tracefs = Tracefs::find()?;
    let layout = read_layout(&tracefs)?;
    let offsets = layout.offsets;
    let mut ebpf = EbpfLoader::new()
        .override_global(LAYOUT_GLOBAL, &offsets[..], true)
        .override_global(SENSOR_PID_GLOBAL, &sensor_pid, true)
        .map_max_entries("EVENTS", ring_bytes)
        .map_max_entries("TRACKED", max_tracked)
        .load(object)
        .map_err(|e| LoadError::Load(format!("{e:#}")))?;

    let mut attached = Vec::new();
    let mut skipped = Vec::new();
    let mut optional: Vec<Attach> = Vec::new();
    if layout.inet {
        optional.push(Attach {
            program: "undenia_inet_sock_set_state",
            tracepoints: &[("sock", "inet_sock_set_state")],
            required: false,
        });
    } else {
        skipped.push("sock/inet_sock_set_state (layout)".into());
    }
    if layout.signal {
        optional.push(Attach {
            program: "undenia_signal_generate",
            tracepoints: &[("signal", "signal_generate")],
            required: false,
        });
    } else {
        skipped.push("signal/signal_generate (layout)".into());
    }
    let mut companion_ids = Vec::new();
    for a in PROGRAMS.iter().chain(optional.iter()) {
        let prog: &mut TracePoint = ebpf
            .program_mut(a.program)
            .ok_or_else(|| LoadError::Attach(a.program, "-".into(), "not in object".into()))?
            .try_into()
            .map_err(|e: aya::programs::ProgramError| {
                LoadError::Attach(a.program, "-".into(), e.to_string())
            })?;
        if let Err(e) = prog.load() {
            if a.required {
                return Err(LoadError::Attach(
                    a.program,
                    "load".into(),
                    format!("{e:#}"),
                ));
            }
            skipped.push(format!("{} (load: {e})", a.program));
            continue;
        }
        let mut any = false;
        for (cat, name) in a.tracepoints {
            let tp = format!("{cat}/{name}");
            if !tracefs.exists(cat, name) {
                skipped.push(tp);
                continue;
            }
            match prog.attach(cat, name) {
                Ok(_) => {
                    any = true;
                    if tracefs.copies_user_memory(cat, name) {
                        companion_ids.push(tracefs.id(cat, name).ok_or_else(|| {
                            LoadError::Companions(format!("{tp} has no id in tracefs"))
                        })?);
                    }
                    attached.push(tp);
                }
                Err(e) => skipped.push(format!("{tp} ({e})")),
            }
        }
        if a.required && !any {
            return Err(LoadError::Attach(
                a.program,
                format!("{:?}", a.tracepoints),
                "no tracepoint attached".into(),
            ));
        }
    }
    let companions = online_cpus()
        .and_then(|cpus| Companions::open(&companion_ids, &cpus))
        .map_err(|e| LoadError::Companions(e.to_string()))?;
    let ring = RingBuf::try_from(ebpf.take_map("EVENTS").ok_or(LoadError::Map("EVENTS"))?)
        .map_err(|e| LoadError::Load(e.to_string()))?;
    let processes = Processes {
        tracked: hash_map(&mut ebpf, "TRACKED")?,
        probation: hash_map(&mut ebpf, "PROBATION")?,
        cleared: hash_map(&mut ebpf, "CLEARED")?,
    };
    let drops = PerCpuArray::try_from(ebpf.take_map("DROPS").ok_or(LoadError::Map("DROPS"))?)
        .map_err(|e| LoadError::Load(e.to_string()))?;
    Ok(Probes {
        ebpf,
        ring,
        processes,
        drops,
        companions,
        attached,
        skipped,
    })
}

fn hash_map<K: aya::Pod, V: aya::Pod>(
    ebpf: &mut Ebpf,
    name: &'static str,
) -> Result<BpfHashMap<MapData, K, V>, LoadError> {
    BpfHashMap::try_from(ebpf.take_map(name).ok_or(LoadError::Map(name))?)
        .map_err(|e| LoadError::Load(e.to_string()))
}

/// CPUs that are online now.
pub fn online_cpus() -> std::io::Result<Vec<u32>> {
    aya::util::online_cpus().map_err(|(_, e)| e)
}

/// Total dropped records over every CPU.
pub fn total_drops(drops: &PerCpuArray<MapData, u64>) -> u64 {
    drops
        .get(&0, 0)
        .map(|v| v.iter().copied().sum())
        .unwrap_or(0)
}
