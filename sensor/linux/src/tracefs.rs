// SPDX-License-Identifier: Apache-2.0

//! Tracepoint layouts from tracefs.
//!
//! Several tracepoints changed layout across kernel versions (for instance
//! `sched_process_fork` switched `parent_comm` from `char[16]` to a
//! `__data_loc` string). The loader reads the `format` file of each
//! tracepoint and passes the byte offsets of the fields to the programs.

use std::collections::HashMap;
use std::path::{Path, PathBuf};

use undenia_sensor_ebpf_common::{layout, syscall_arg};

/// A field of a tracepoint format.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct Field {
    /// Byte offset.
    pub offset: u32,
    /// Size in bytes.
    pub size: u32,
}

/// Parses a tracepoint `format` file into `name -> field`.
pub fn parse_format(text: &str) -> HashMap<String, Field> {
    let mut out = HashMap::new();
    for line in text.lines() {
        let line = line.trim();
        let Some(rest) = line.strip_prefix("field:") else {
            continue;
        };
        let mut decl = None;
        let mut offset = None;
        let mut size = None;
        for part in rest.split(';') {
            let part = part.trim();
            if let Some(v) = part.strip_prefix("offset:") {
                offset = v.trim().parse().ok();
            } else if let Some(v) = part.strip_prefix("size:") {
                size = v.trim().parse().ok();
            } else if decl.is_none() && !part.is_empty() && !part.contains(':') {
                decl = Some(part.to_owned());
            }
        }
        let (Some(decl), Some(offset), Some(size)) = (decl, offset, size) else {
            continue;
        };
        let name = decl
            .split_whitespace()
            .last()
            .unwrap_or("")
            .split('[')
            .next()
            .unwrap_or("")
            .trim_start_matches('*')
            .to_owned();
        if !name.is_empty() {
            out.insert(name, Field { offset, size });
        }
    }
    out
}

/// Errors reading tracefs.
#[derive(Debug, thiserror::Error)]
pub enum TracefsError {
    /// tracefs is not mounted or not readable.
    #[error("tracefs not found (mount it on /sys/kernel/tracing)")]
    NotMounted,
    /// A tracepoint does not exist on this kernel.
    #[error("tracepoint {0} not available")]
    Missing(String),
    /// A field is missing or has an unexpected size.
    #[error("tracepoint {0}: field {1} missing or unexpected")]
    Field(String, &'static str),
}

/// A tracefs mount.
#[derive(Clone, Debug)]
pub struct Tracefs {
    root: PathBuf,
}

impl Tracefs {
    /// Finds tracefs (`/sys/kernel/tracing`, then the debugfs location).
    pub fn find() -> Result<Self, TracefsError> {
        ["/sys/kernel/tracing", "/sys/kernel/debug/tracing"]
            .iter()
            .map(Path::new)
            .find(|p| p.join("events").is_dir())
            .map(|p| Self { root: p.to_owned() })
            .ok_or(TracefsError::NotMounted)
    }

    /// Uses `root` (tests).
    pub fn at(root: impl Into<PathBuf>) -> Self {
        Self { root: root.into() }
    }

    /// Whether a tracepoint exists.
    pub fn exists(&self, category: &str, name: &str) -> bool {
        self.root.join("events").join(category).join(name).is_dir()
    }

    /// Fields of a tracepoint.
    pub fn format(
        &self,
        category: &str,
        name: &str,
    ) -> Result<HashMap<String, Field>, TracefsError> {
        let p = self
            .root
            .join("events")
            .join(category)
            .join(name)
            .join("format");
        let text = std::fs::read_to_string(&p)
            .map_err(|_| TracefsError::Missing(format!("{category}/{name}")))?;
        Ok(parse_format(&text))
    }

    /// The tracepoint's id, for `perf_event_open`.
    pub fn id(&self, category: &str, name: &str) -> Option<u64> {
        let p = self.root.join("events").join(category).join(name);
        std::fs::read_to_string(p.join("id"))
            .ok()?
            .trim()
            .parse()
            .ok()
    }

    /// Whether the kernel copies user memory (a path, arguments) into the
    /// record of this tracepoint, as system call tracepoints do since Linux
    /// 6.19. See [`crate::perf`] for what follows.
    pub fn copies_user_memory(&self, category: &str, name: &str) -> bool {
        self.format(category, name)
            .is_ok_and(|f| f.keys().any(|k| k.starts_with("__") && k.ends_with("_val")))
    }
}

fn need(
    fields: &HashMap<String, Field>,
    tp: &str,
    name: &'static str,
    size: Option<u32>,
) -> Result<u32, TracefsError> {
    match fields.get(name) {
        Some(f) if size.is_none_or(|s| s == f.size) => Ok(f.offset),
        _ => Err(TracefsError::Field(tp.into(), name)),
    }
}

/// Offsets for the programs, and which optional programs can run.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Layout {
    /// Values for the `UNDENIA_LAYOUT` global.
    pub offsets: [u32; layout::LEN],
    /// `inet_sock_set_state` is usable.
    pub inet: bool,
    /// `signal_generate` is usable.
    pub signal: bool,
}

/// Reads every layout the programs need. Exec, fork and exit are required;
/// network and signal capture are optional (disabled with a warning).
pub fn read_layout(t: &Tracefs) -> Result<Layout, TracefsError> {
    let mut o = [0u32; layout::LEN];
    let f = t.format("sched", "sched_process_exec")?;
    o[layout::EXEC_FILENAME] = need(&f, "sched_process_exec", "filename", Some(4))?;
    o[layout::EXEC_PID] = need(&f, "sched_process_exec", "pid", Some(4))?;
    o[layout::EXEC_OLD_PID] = need(&f, "sched_process_exec", "old_pid", Some(4))?;
    let f = t.format("sched", "sched_process_fork")?;
    o[layout::FORK_CHILD_PID] = need(&f, "sched_process_fork", "child_pid", Some(4))?;
    let f = t.format("sched", "sched_process_exit")?;
    o[layout::EXIT_PID] = need(&f, "sched_process_exit", "pid", Some(4))?;
    // Syscall tracepoints: check the fixed layout the programs assume.
    let f = t.format("syscalls", "sys_enter_execve")?;
    if need(&f, "sys_enter_execve", "argv", Some(8))? as usize != syscall_arg(1) {
        return Err(TracefsError::Field("sys_enter_execve".into(), "argv"));
    }
    let f = t.format("syscalls", "sys_enter_openat")?;
    if need(&f, "sys_enter_openat", "filename", Some(8))? as usize != syscall_arg(1) {
        return Err(TracefsError::Field("sys_enter_openat".into(), "filename"));
    }

    let inet = (|| -> Result<(), TracefsError> {
        let tp = "inet_sock_set_state";
        let f = t.format("sock", tp)?;
        o[layout::INET_NEWSTATE] = need(&f, tp, "newstate", Some(4))?;
        o[layout::INET_DPORT] = need(&f, tp, "dport", Some(2))?;
        o[layout::INET_FAMILY] = need(&f, tp, "family", Some(2))?;
        o[layout::INET_PROTOCOL] = need(&f, tp, "protocol", Some(2))?;
        o[layout::INET_DADDR] = need(&f, tp, "daddr", Some(4))?;
        o[layout::INET_DADDR_V6] = need(&f, tp, "daddr_v6", Some(16))?;
        Ok(())
    })()
    .is_ok();
    let signal = (|| -> Result<(), TracefsError> {
        let tp = "signal_generate";
        let f = t.format("signal", tp)?;
        o[layout::SIGNAL_SIG] = need(&f, tp, "sig", Some(4))?;
        o[layout::SIGNAL_PID] = need(&f, tp, "pid", Some(4))?;
        o[layout::SIGNAL_RESULT] = need(&f, tp, "result", Some(4))?;
        Ok(())
    })()
    .is_ok();
    Ok(Layout {
        offsets: o,
        inet,
        signal,
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    const FORK_6X: &str = "name: sched_process_fork\nID: 300\nformat:\n\
\tfield:unsigned short common_type;\toffset:0;\tsize:2;\tsigned:0;\n\
\tfield:__data_loc char[] parent_comm;\toffset:8;\tsize:4;\tsigned:0;\n\
\tfield:pid_t parent_pid;\toffset:12;\tsize:4;\tsigned:1;\n\
\tfield:__data_loc char[] child_comm;\toffset:16;\tsize:4;\tsigned:0;\n\
\tfield:pid_t child_pid;\toffset:20;\tsize:4;\tsigned:1;\n\nprint fmt: \"x\"\n";

    const FORK_5X: &str = "format:\n\
\tfield:char parent_comm[16];\toffset:8;\tsize:16;\tsigned:1;\n\
\tfield:pid_t parent_pid;\toffset:24;\tsize:4;\tsigned:1;\n\
\tfield:char child_comm[16];\toffset:28;\tsize:16;\tsigned:1;\n\
\tfield:pid_t child_pid;\toffset:44;\tsize:4;\tsigned:1;\n";

    #[test]
    fn parses_both_fork_layouts() {
        assert_eq!(
            parse_format(FORK_6X)["child_pid"],
            Field {
                offset: 20,
                size: 4
            }
        );
        assert_eq!(
            parse_format(FORK_5X)["child_pid"],
            Field {
                offset: 44,
                size: 4
            }
        );
        assert_eq!(parse_format(FORK_5X)["parent_comm"].size, 16);
        let f = parse_format("\tfield:const char *const * argv;\toffset:24;\tsize:8;\tsigned:0;\n");
        assert_eq!(f["argv"].offset, 24);
        let f = parse_format("\tfield:__u8 daddr_v6[16];\toffset:56;\tsize:16;\tsigned:0;\n");
        assert_eq!(
            f["daddr_v6"],
            Field {
                offset: 56,
                size: 16
            }
        );
    }

    #[test]
    fn reads_layout_from_fake_tracefs() {
        let d = tempfile::tempdir().unwrap();
        let w = |cat: &str, name: &str, body: &str| {
            let p = d.path().join("events").join(cat).join(name);
            std::fs::create_dir_all(&p).unwrap();
            std::fs::write(p.join("format"), body).unwrap();
        };
        let fld = |ty: &str, n: &str, o: u32, s: u32| {
            format!("\tfield:{ty} {n};\toffset:{o};\tsize:{s};\tsigned:0;\n")
        };
        w(
            "sched",
            "sched_process_exec",
            &(fld("__data_loc char[]", "filename", 8, 4)
                + &fld("pid_t", "pid", 12, 4)
                + &fld("pid_t", "old_pid", 16, 4)),
        );
        w("sched", "sched_process_fork", FORK_5X);
        w("sched", "sched_process_exit", &fld("pid_t", "pid", 24, 4));
        w(
            "syscalls",
            "sys_enter_execve",
            &fld("const char *const *", "argv", 24, 8),
        );
        w(
            "syscalls",
            "sys_enter_openat",
            &fld("const char *", "filename", 24, 8),
        );
        let l = read_layout(&Tracefs::at(d.path())).unwrap();
        assert_eq!(l.offsets[layout::FORK_CHILD_PID], 44);
        assert_eq!(l.offsets[layout::EXEC_OLD_PID], 16);
        assert!(!l.inet && !l.signal);
        w(
            "syscalls",
            "sys_enter_openat",
            &fld("const char *", "filename", 32, 8),
        );
        assert!(read_layout(&Tracefs::at(d.path())).is_err());
    }

    #[cfg(target_os = "linux")]
    #[test]
    fn host_layout_if_readable() {
        // Runs where tracefs is mounted and readable (CI with privileges).
        if let Ok(t) = Tracefs::find() {
            if let Ok(l) = read_layout(&t) {
                assert!(l.offsets[layout::EXEC_FILENAME] >= 8);
            }
        }
    }

    #[test]
    fn system_call_tracepoints_that_copy_user_memory() {
        let dir = tempfile::tempdir().unwrap();
        let t = Tracefs::at(dir.path());
        let write = |name: &str, last: &str| {
            let tp = dir.path().join("events/syscalls").join(name);
            std::fs::create_dir_all(&tp).unwrap();
            let format = format!(
                "format:\n\tfield:int dfd;\toffset:16;\tsize:8;\tsigned:0;\n\
                 \tfield:const char * filename;\toffset:24;\tsize:8;\tsigned:0;\n{last}"
            );
            std::fs::write(tp.join("format"), format).unwrap();
            std::fs::write(tp.join("id"), "756\n").unwrap();
        };
        write("old", "");
        // As in Linux 7.0.
        write(
            "new",
            "\tfield:__data_loc char[] __filename_val;\toffset:48;\tsize:4;\tsigned:0;\n",
        );
        assert!(!t.copies_user_memory("syscalls", "old"));
        assert!(t.copies_user_memory("syscalls", "new"));
        assert!(!t.copies_user_memory("syscalls", "absent"));
        assert_eq!(t.id("syscalls", "new"), Some(756));
        assert_eq!(t.id("syscalls", "absent"), None);
    }
}
