// SPDX-License-Identifier: Apache-2.0

//! Records written by the Undenia eBPF programs into the ring buffer, and the
//! globals the loader writes into the programs before loading them.
//!
//! Every record starts with a [`Header`]. All integers are in the host's byte
//! order (little-endian on every supported target). Strings are NUL-padded
//! byte arrays with an explicit length. The layouts are `#[repr(C)]` with
//! explicit padding so that the eBPF side and the userspace decoder agree
//! without any compiler-dependent rule; the userspace decoder checks sizes
//! and offsets in its tests.

#![no_std]
#![forbid(unsafe_code)]

/// Record kinds.
pub mod kind {
    /// `execve` arguments, emitted at syscall entry.
    pub const EXEC_ARGS: u32 = 1;
    /// Successful exec (`sched_process_exec`).
    pub const EXEC: u32 = 2;
    /// Fork of a tracked or observed process.
    pub const FORK: u32 = 3;
    /// Exit of a tracked or observed task.
    pub const EXIT: u32 = 4;
    /// File operation of a tracked or observed process.
    pub const FILE: u32 = 5;
    /// TCP connection attempt of a tracked or observed process.
    pub const CONNECT: u32 = 6;
    /// Signal sent to the sensor.
    pub const SIGNAL: u32 = 7;
}

/// File operations.
pub mod file_op {
    /// `open`, `openat`, `openat2`, `creat`.
    pub const OPEN: u32 = 1;
    /// `unlink`, `unlinkat`, `rmdir`.
    pub const UNLINK: u32 = 2;
    /// `rename`, `renameat`, `renameat2`.
    pub const RENAME: u32 = 3;
}

/// Bit of [`Header::kind`]: the process was under observation when the record
/// was written, not yet known to be an agent (see [`probation`]). Userspace
/// discards the record unless it recognized the process since.
pub const PROVISIONAL: u32 = 1 << 31;

/// Observation of a process between its exec and userspace's decision.
///
/// The kernel cannot tell an agent: userspace does, after reading the exec
/// record. Until then the kernel records the process as if it was an agent,
/// with [`PROVISIONAL`] set. `PROBATION` maps a process to `[start, skipped]`
/// and is written by the kernel only; `CLEARED` maps it to the start that
/// userspace dismissed and is written by userspace only, so that dismissing
/// one program never ends the observation of the next one in the same process.
pub mod probation {
    /// `PROBATION` value: `bpf_ktime_get_ns()` of the record that started it.
    pub const START: usize = 0;
    /// `PROBATION` value: operations not recorded, for want of room or because
    /// userspace took longer than [`MAX_NS`].
    pub const SKIPPED: usize = 1;
    /// Longest observation without a decision, in nanoseconds.
    pub const MAX_NS: u64 = 10_000_000_000;
}

/// Maximum captured arguments.
pub const MAX_ARGS: usize = 16;
/// Maximum bytes captured per argument (NUL included).
pub const ARG_LEN: usize = 128;
/// Maximum bytes captured per path (NUL included).
pub const PATH_LEN: usize = 256;

/// `ExecArgs::flags`: more arguments than [`MAX_ARGS`].
pub const ARGS_TRUNCATED: u32 = 1;
/// `Exit::flags`: the exit code is known (from `exit_group`).
pub const EXIT_HAS_CODE: u32 = 1;
/// `Exit::flags`: a thread ended, not a process.
pub const EXIT_THREAD: u32 = 2;

/// Common header (24 bytes).
#[repr(C)]
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct Header {
    /// One of [`kind`], with [`PROVISIONAL`] when it applies.
    pub kind: u32,
    /// Thread-group id (process id).
    pub pid: u32,
    /// Thread id.
    pub tid: u32,
    /// Real user id.
    pub uid: u32,
    /// `bpf_ktime_get_ns()` at capture.
    pub ktime_ns: u64,
}

impl Header {
    /// Whether the process was not known to be an agent yet.
    pub fn provisional(&self) -> bool {
        self.kind & PROVISIONAL != 0
    }
}

/// `execve` arguments.
#[repr(C)]
#[derive(Clone, Copy)]
pub struct ExecArgs {
    /// Header.
    pub hdr: Header,
    /// Number of captured arguments.
    pub argc: u32,
    /// [`ARGS_TRUNCATED`].
    pub flags: u32,
    /// Length of each argument, without the NUL.
    pub lens: [u16; MAX_ARGS],
    /// Arguments.
    pub args: [[u8; ARG_LEN]; MAX_ARGS],
}

/// Successful exec.
#[repr(C)]
#[derive(Clone, Copy)]
pub struct Exec {
    /// Header.
    pub hdr: Header,
    /// Thread id that called `execve` (matches [`ExecArgs`]).
    pub old_pid: u32,
    /// Length of `filename`, without the NUL.
    pub filename_len: u32,
    /// Executed path.
    pub filename: [u8; PATH_LEN],
}

/// Fork.
#[repr(C)]
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct Fork {
    /// Header (pid: parent).
    pub hdr: Header,
    /// Child task id.
    pub child: u32,
    /// Padding.
    pub _pad: u32,
}

/// Exit.
#[repr(C)]
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct Exit {
    /// Header.
    pub hdr: Header,
    /// Exit code when [`EXIT_HAS_CODE`].
    pub code: i32,
    /// [`EXIT_HAS_CODE`], [`EXIT_THREAD`].
    pub flags: u32,
}

/// File operation.
#[repr(C)]
#[derive(Clone, Copy)]
pub struct File {
    /// Header.
    pub hdr: Header,
    /// One of [`file_op`].
    pub op: u32,
    /// `open` flags.
    pub flags: u32,
    /// Directory file descriptor of a relative path (`AT_FDCWD` = -100).
    pub dfd: i32,
    /// Length of `path`.
    pub path_len: u32,
    /// Length of `path2` (rename destination).
    pub path2_len: u32,
    /// Padding.
    pub _pad: u32,
    /// Path.
    pub path: [u8; PATH_LEN],
    /// Rename destination.
    pub path2: [u8; PATH_LEN],
}

/// TCP connection attempt.
#[repr(C)]
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct Connect {
    /// Header.
    pub hdr: Header,
    /// `AF_INET` (2) or `AF_INET6` (10).
    pub family: u16,
    /// IP protocol (6 for TCP).
    pub proto: u16,
    /// Destination port, host order.
    pub dport: u16,
    /// Padding.
    pub _pad: u16,
    /// Destination address (first 4 bytes for IPv4).
    pub daddr: [u8; 16],
}

/// Signal to the sensor.
#[repr(C)]
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct Signal {
    /// Header (pid: sender).
    pub hdr: Header,
    /// Target task id.
    pub target: u32,
    /// Signal number.
    pub sig: i32,
    /// Delivery result reported by the kernel.
    pub result: i32,
    /// Padding.
    pub _pad: u32,
}

/// Name of the global array of tracepoint field offsets.
pub const LAYOUT_GLOBAL: &str = "UNDENIA_LAYOUT";
/// Name of the global holding the sensor's process id.
pub const SENSOR_PID_GLOBAL: &str = "UNDENIA_SENSOR_PID";

/// Indexes into the layout global: byte offsets of tracepoint fields, read
/// by the loader from tracefs `format` files (their layout differs between
/// kernel versions).
pub mod layout {
    /// `sched_process_exec`: `__data_loc char[] filename`.
    pub const EXEC_FILENAME: usize = 0;
    /// `sched_process_exec`: `pid`.
    pub const EXEC_PID: usize = 1;
    /// `sched_process_exec`: `old_pid`.
    pub const EXEC_OLD_PID: usize = 2;
    /// `sched_process_fork`: `child_pid`.
    pub const FORK_CHILD_PID: usize = 3;
    /// `sched_process_exit`: `pid`.
    pub const EXIT_PID: usize = 4;
    /// `signal_generate`: `sig`.
    pub const SIGNAL_SIG: usize = 5;
    /// `signal_generate`: `pid`.
    pub const SIGNAL_PID: usize = 6;
    /// `signal_generate`: `result`.
    pub const SIGNAL_RESULT: usize = 7;
    /// `inet_sock_set_state`: `newstate`.
    pub const INET_NEWSTATE: usize = 8;
    /// `inet_sock_set_state`: `dport`.
    pub const INET_DPORT: usize = 9;
    /// `inet_sock_set_state`: `family`.
    pub const INET_FAMILY: usize = 10;
    /// `inet_sock_set_state`: `protocol`.
    pub const INET_PROTOCOL: usize = 11;
    /// `inet_sock_set_state`: `daddr`.
    pub const INET_DADDR: usize = 12;
    /// `inet_sock_set_state`: `daddr_v6`.
    pub const INET_DADDR_V6: usize = 13;
    /// Number of entries.
    pub const LEN: usize = 16;
}

/// Offsets of syscall tracepoint arguments (`struct syscall_trace_enter`):
/// the syscall number at 8, then 8-byte arguments from 16. This layout is
/// part of the stable tracepoint ABI.
pub const fn syscall_arg(n: usize) -> usize {
    16 + 8 * n
}

/// Offset of the return value in `sys_exit_*` tracepoints.
pub const SYSCALL_RET: usize = 16;
