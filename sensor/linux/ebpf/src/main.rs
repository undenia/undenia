// SPDX-License-Identifier: Apache-2.0 OR GPL-2.0-only

//! eBPF programs of the Undenia Linux sensor.
//!
//! Only stable tracepoints are used, so the same object runs on every
//! supported kernel (5.15, 6.1, 6.8 and later) without BTF relocations:
//!
//! - `sched:sched_process_exec`, `sched:sched_process_fork`,
//!   `sched:sched_process_exit` for the process tree;
//! - `syscalls:sys_enter_execve(at)` for arguments, `sys_enter_exit_group`
//!   for exit codes;
//! - `syscalls:sys_{enter,exit}_{open,openat,openat2,creat,unlink,unlinkat,
//!   rmdir,rename,renameat,renameat2}` for file operations (recorded only
//!   when the syscall succeeds);
//! - `sock:inet_sock_set_state` (transition to `SYN_SENT`) for outgoing TCP
//!   connections;
//! - `signal:signal_generate` for signals sent to the sensor.
//!
//! The offsets of fields that moved between kernel versions are not compiled
//! in: the loader reads them from tracefs `format` files and writes them in
//! `UNDENIA_LAYOUT` before loading. Syscall tracepoint arguments use the
//! fixed `struct syscall_trace_enter` layout.
//!
//! Volume control: exec events are always emitted (userspace needs them to
//! recognize agents); fork, exit, file and network events are emitted only
//! for processes in the `TRACKED` map, which userspace fills with agent roots
//! and the kernel extends to their descendants at fork, and for processes in
//! `PROBATION`, from their exec until userspace decided (design 0045). Records that do not
//! fit in the ring buffer are counted in `DROPS` and declared by userspace
//! with a `sensor.gap` event.
//!
//! `unsafe` is inherent to eBPF programs (helpers and raw context reads);
//! every read goes through checked helpers and the verifier.

#![no_std]
#![no_main]

use aya_ebpf::{
    helpers::{
        bpf_get_current_pid_tgid, bpf_get_current_uid_gid, bpf_ktime_get_ns,
        bpf_probe_read_kernel_buf, bpf_probe_read_kernel_str_bytes, bpf_probe_read_user,
        bpf_probe_read_user_str_bytes,
    },
    macros::{map, tracepoint},
    maps::{HashMap, LruHashMap, PerCpuArray, RingBuf},
    programs::TracePointContext,
    EbpfContext,
};
use undenia_sensor_ebpf_common::{self as c, file_op, kind, layout, probation, syscall_arg};

/// Tracepoint field offsets, written by the loader.
#[no_mangle]
static UNDENIA_LAYOUT: [u32; layout::LEN] = [0; layout::LEN];

/// Process id of the sensor, written by the loader.
#[no_mangle]
static UNDENIA_SENSOR_PID: u32 = 0;

#[map]
static EVENTS: RingBuf = RingBuf::with_byte_size(8 * 1024 * 1024, 0);

#[map]
static TRACKED: HashMap<u32, u8> = HashMap::with_max_entries(65_536, 0);

/// Processes under observation: `[start, skipped]`. Written by the kernel only.
#[map]
static PROBATION: LruHashMap<u32, [u64; 2]> = LruHashMap::with_max_entries(32_768, 0);

/// Observations dismissed by userspace: their start. Read only here.
#[map]
static CLEARED: LruHashMap<u32, u64> = LruHashMap::with_max_entries(32_768, 0);

#[map]
static EXIT_CODES: LruHashMap<u32, i32> = LruHashMap::with_max_entries(16_384, 0);

#[map]
static PENDING: LruHashMap<u64, c::File> = LruHashMap::with_max_entries(16_384, 0);

#[map]
static SCRATCH: PerCpuArray<c::File> = PerCpuArray::with_max_entries(1, 0);

#[map]
static DROPS: PerCpuArray<u64> = PerCpuArray::with_max_entries(1, 0);

const AT_FDCWD: i32 = -100;
const O_CREAT_WRONLY_TRUNC: u32 = 0o1101;
const TCP_SYN_SENT: i32 = 2;
const IPPROTO_TCP: u16 = 6;
const AF_INET: u16 = 2;
const BPF_RB_AVAIL_DATA: u64 = 0;
const BPF_RB_RING_SIZE: u64 = 1;

#[inline(always)]
fn layout_at(i: usize) -> usize {
    // SAFETY: reading a global written by the loader; volatile so that the
    // compiler does not fold the initial zero.
    unsafe { core::ptr::read_volatile(&UNDENIA_LAYOUT[i]) as usize }
}

#[inline(always)]
fn sensor_pid() -> u32 {
    // SAFETY: as above.
    unsafe { core::ptr::read_volatile(&UNDENIA_SENSOR_PID) }
}

#[inline(always)]
fn header(k: u32) -> c::Header {
    let pt = bpf_get_current_pid_tgid();
    let ug = bpf_get_current_uid_gid();
    c::Header {
        kind: k,
        pid: (pt >> 32) as u32,
        tid: pt as u32,
        uid: ug as u32,
        // SAFETY: helper without arguments.
        ktime_ns: unsafe { bpf_ktime_get_ns() },
    }
}

#[inline(always)]
fn dropped() {
    if let Some(p) = DROPS.get_ptr_mut(0) {
        // SAFETY: per-CPU value, no concurrent writer on this CPU.
        unsafe { *p += 1 };
    }
}

#[inline(always)]
fn tracked(pid: u32) -> bool {
    // SAFETY: the value is not dereferenced.
    unsafe { TRACKED.get(&pid).is_some() }
}

/// Whether the operations of a process are recorded: `Some(0)` for an agent
/// process, `Some(PROVISIONAL)` while userspace has not decided, else `None`.
#[inline(always)]
fn watched(pid: u32) -> Option<u32> {
    if tracked(pid) {
        return Some(0);
    }
    let p = PROBATION.get_ptr_mut(&pid)?;
    // SAFETY: `p` points to a map value; only the process itself changes it.
    let start = unsafe { (*p)[probation::START] };
    // SAFETY: value copied out immediately.
    if let Some(cleared) = unsafe { CLEARED.get(&pid) } {
        if *cleared >= start {
            let _ = PROBATION.remove(&pid);
            return None;
        }
    }
    // SAFETY: helper without arguments.
    if unsafe { bpf_ktime_get_ns() }.wrapping_sub(start) > probation::MAX_NS {
        skipped(pid);
        return None;
    }
    Some(c::PROVISIONAL)
}

/// Counts an operation that is not recorded: declared if userspace then
/// recognizes the process.
#[inline(always)]
fn skipped(pid: u32) {
    if let Some(p) = PROBATION.get_ptr_mut(&pid) {
        // SAFETY: `p` points to a map value; the count is informational, two
        // threads of a process may lose an increment.
        unsafe { (*p)[probation::SKIPPED] += 1 };
    }
}

/// Whether a file or network record may be written: records of processes that
/// may not be agents leave half of the ring buffer to those that are.
#[inline(always)]
fn room(watch: u32, pid: u32) -> bool {
    if watch == 0 || EVENTS.query(BPF_RB_AVAIL_DATA) < EVENTS.query(BPF_RB_RING_SIZE) / 2 {
        return true;
    }
    skipped(pid);
    false
}

#[inline(always)]
fn current_tgid() -> u32 {
    (bpf_get_current_pid_tgid() >> 32) as u32
}

// ---------------------------------------------------------------- exec ----

#[tracepoint]
pub fn undenia_sys_enter_execve(ctx: TracePointContext) -> u32 {
    let _ = exec_args(&ctx, syscall_arg(1));
    0
}

#[tracepoint]
pub fn undenia_sys_enter_execveat(ctx: TracePointContext) -> u32 {
    let _ = exec_args(&ctx, syscall_arg(2));
    0
}

#[inline(always)]
fn exec_args(ctx: &TracePointContext, argv_off: usize) -> Result<(), i64> {
    // SAFETY: fixed syscall tracepoint layout.
    let argv: *const *const u8 = unsafe { ctx.read_at(argv_off) }.map_err(i64::from)?;
    let Some(mut e) = EVENTS.reserve::<c::ExecArgs>(0) else {
        dropped();
        return Err(0);
    };
    let p = e.as_mut_ptr();
    // SAFETY: `p` points to our exclusive ring buffer reservation.
    unsafe {
        (*p).hdr = header(kind::EXEC_ARGS);
        (*p).argc = 0;
        (*p).flags = 0;
        (*p).lens = [0; c::MAX_ARGS];
    }
    let mut i = 0usize;
    while i < c::MAX_ARGS {
        // SAFETY: user pointer read through the checked helper.
        let ap: *const u8 = match unsafe { bpf_probe_read_user(argv.wrapping_add(i)) } {
            Ok(a) => a,
            Err(_) => break,
        };
        if ap.is_null() {
            break;
        }
        // SAFETY: destination is inside the reservation.
        let n = match unsafe { bpf_probe_read_user_str_bytes(ap, &mut (*p).args[i]) } {
            Ok(s) => s.len(),
            Err(_) => 0,
        };
        // SAFETY: as above.
        unsafe {
            (*p).lens[i] = n as u16;
            (*p).argc = (i + 1) as u32;
        }
        i += 1;
    }
    if i == c::MAX_ARGS {
        // SAFETY: user pointer read through the checked helper.
        if let Ok(next) = unsafe { bpf_probe_read_user::<*const u8>(argv.wrapping_add(i)) } {
            if !next.is_null() {
                // SAFETY: as above.
                unsafe { (*p).flags = c::ARGS_TRUNCATED };
            }
        }
    }
    e.submit(0);
    Ok(())
}

#[tracepoint]
pub fn undenia_sched_process_exec(ctx: TracePointContext) -> u32 {
    let _ = process_exec(&ctx);
    0
}

#[inline(always)]
fn process_exec(ctx: &TracePointContext) -> Result<(), i64> {
    // SAFETY: offsets come from the tracefs format of this kernel.
    let loc: u32 = unsafe { ctx.read_at(layout_at(layout::EXEC_FILENAME)) }.map_err(i64::from)?;
    // SAFETY: as above.
    let old_pid: i32 = unsafe { ctx.read_at(layout_at(layout::EXEC_OLD_PID)) }.map_err(i64::from)?;
    let off = (loc & 0xffff) as usize;
    let mut hdr = header(kind::EXEC);
    if !tracked(hdr.pid) {
        // Observed until userspace reads this record and decides. What the
        // previous program could not record still counts if no decision was
        // taken on it: it may have been an agent.
        let skipped = match (watched(hdr.pid), PROBATION.get_ptr(&hdr.pid)) {
            // SAFETY: `p` points to a map value.
            (Some(_), Some(p)) => unsafe { (*p)[probation::SKIPPED] },
            _ => 0,
        };
        hdr.kind |= c::PROVISIONAL;
        let _ = PROBATION.insert(&hdr.pid, &[hdr.ktime_ns, skipped], 0);
    }
    let Some(mut e) = EVENTS.reserve::<c::Exec>(0) else {
        dropped();
        let _ = PROBATION.remove(&hdr.pid);
        return Err(0);
    };
    let p = e.as_mut_ptr();
    // SAFETY: exclusive reservation; the source is the tracepoint record.
    unsafe {
        (*p).hdr = hdr;
        (*p).old_pid = old_pid as u32;
        let src = (ctx.as_ptr() as *const u8).wrapping_add(off);
        (*p).filename_len = match bpf_probe_read_kernel_str_bytes(src, &mut (*p).filename) {
            Ok(s) => s.len() as u32,
            Err(_) => 0,
        };
    }
    e.submit(0);
    Ok(())
}

// --------------------------------------------------------- fork / exit ----

#[tracepoint]
pub fn undenia_sched_process_fork(ctx: TracePointContext) -> u32 {
    let Some(watch) = watched(current_tgid()) else {
        return 0;
    };
    // SAFETY: offset from the tracefs format.
    let child: i32 = match unsafe { ctx.read_at(layout_at(layout::FORK_CHILD_PID)) } {
        Ok(c) => c,
        Err(_) => return 0,
    };
    let child = child as u32;
    // Track in the kernel at once, so that the child's first operations are
    // captured even before userspace sees this record.
    let hdr = header(kind::FORK | watch);
    if watch == 0 {
        let _ = TRACKED.insert(&child, &1, 0);
    } else {
        let _ = PROBATION.insert(&child, &[hdr.ktime_ns, 0], 0);
    }
    let rec = c::Fork {
        hdr,
        child,
        _pad: 0,
    };
    if EVENTS.output::<c::Fork>(&rec, 0).is_err() {
        dropped();
    }
    0
}

#[tracepoint]
pub fn undenia_sys_enter_exit_group(ctx: TracePointContext) -> u32 {
    let tgid = current_tgid();
    if watched(tgid).is_some() {
        // SAFETY: fixed syscall tracepoint layout.
        if let Ok(code) = unsafe { ctx.read_at::<u64>(syscall_arg(0)) } {
            let _ = EXIT_CODES.insert(&tgid, &((code & 0xff) as i32), 0);
        }
    }
    0
}

#[tracepoint]
pub fn undenia_sched_process_exit(_ctx: TracePointContext) -> u32 {
    let pt = bpf_get_current_pid_tgid();
    let (tgid, tid) = ((pt >> 32) as u32, pt as u32);
    let Some(watch) = watched(tid) else {
        return 0;
    };
    // An observation is ended by userspace, which still reads its count.
    if watch == 0 {
        let _ = TRACKED.remove(&tid);
    }
    let mut rec = c::Exit {
        hdr: header(kind::EXIT | watch),
        code: 0,
        flags: 0,
    };
    if tid == tgid {
        // SAFETY: value copied out immediately.
        if let Some(code) = unsafe { EXIT_CODES.get(&tgid) } {
            rec.code = *code;
            rec.flags |= c::EXIT_HAS_CODE;
        }
        let _ = EXIT_CODES.remove(&tgid);
    } else {
        rec.flags |= c::EXIT_THREAD;
    }
    if EVENTS.output::<c::Exit>(&rec, 0).is_err() {
        dropped();
    }
    0
}

// --------------------------------------------------------------- files ----

struct FileArgs {
    op: u32,
    dfd: Option<usize>,
    path: usize,
    path2: Option<usize>,
    flags: Option<usize>,
    fixed_flags: u32,
    how: Option<usize>,
}

#[inline(always)]
fn file_enter(ctx: &TracePointContext, a: FileArgs) -> Result<(), i64> {
    let Some(watch) = watched(current_tgid()) else {
        return Ok(());
    };
    let s = SCRATCH.get_ptr_mut(0).ok_or(0i64)?;
    // SAFETY: per-CPU scratch value; context reads use fixed syscall
    // offsets; user memory is read through checked helpers.
    unsafe {
        (*s).hdr = header(kind::FILE | watch);
        (*s).op = a.op;
        (*s).flags = a.fixed_flags;
        if let Some(o) = a.flags {
            (*s).flags = ctx.read_at::<u64>(o).map_err(i64::from)? as u32;
        }
        if let Some(o) = a.how {
            let how: *const u64 = ctx.read_at(o).map_err(i64::from)?;
            (*s).flags = bpf_probe_read_user(how).unwrap_or(0) as u32;
        }
        (*s).dfd = match a.dfd {
            Some(o) => ctx.read_at::<u64>(o).map_err(i64::from)? as i32,
            None => AT_FDCWD,
        };
        let path: *const u8 = ctx.read_at(a.path).map_err(i64::from)?;
        (*s).path_len = match bpf_probe_read_user_str_bytes(path, &mut (*s).path) {
            Ok(b) => b.len() as u32,
            Err(_) => 0,
        };
        (*s).path2_len = 0;
        if let Some(o) = a.path2 {
            let p2: *const u8 = ctx.read_at(o).map_err(i64::from)?;
            (*s).path2_len = match bpf_probe_read_user_str_bytes(p2, &mut (*s).path2) {
                Ok(b) => b.len() as u32,
                Err(_) => 0,
            };
        }
        (*s)._pad = 0;
        let key = bpf_get_current_pid_tgid();
        PENDING.insert(&key, &*s, 0).map_err(i64::from)?;
    }
    Ok(())
}

macro_rules! file_prog {
    ($name:ident, $args:expr) => {
        #[tracepoint]
        pub fn $name(ctx: TracePointContext) -> u32 {
            let _ = file_enter(&ctx, $args);
            0
        }
    };
}

file_prog!(undenia_sys_enter_openat, FileArgs {
    op: file_op::OPEN,
    dfd: Some(syscall_arg(0)),
    path: syscall_arg(1),
    path2: None,
    flags: Some(syscall_arg(2)),
    fixed_flags: 0,
    how: None,
});
file_prog!(undenia_sys_enter_openat2, FileArgs {
    op: file_op::OPEN,
    dfd: Some(syscall_arg(0)),
    path: syscall_arg(1),
    path2: None,
    flags: None,
    fixed_flags: 0,
    how: Some(syscall_arg(2)),
});
file_prog!(undenia_sys_enter_open, FileArgs {
    op: file_op::OPEN,
    dfd: None,
    path: syscall_arg(0),
    path2: None,
    flags: Some(syscall_arg(1)),
    fixed_flags: 0,
    how: None,
});
file_prog!(undenia_sys_enter_creat, FileArgs {
    op: file_op::OPEN,
    dfd: None,
    path: syscall_arg(0),
    path2: None,
    flags: None,
    fixed_flags: O_CREAT_WRONLY_TRUNC,
    how: None,
});
file_prog!(undenia_sys_enter_unlinkat, FileArgs {
    op: file_op::UNLINK,
    dfd: Some(syscall_arg(0)),
    path: syscall_arg(1),
    path2: None,
    flags: Some(syscall_arg(2)),
    fixed_flags: 0,
    how: None,
});
file_prog!(undenia_sys_enter_unlink, FileArgs {
    op: file_op::UNLINK,
    dfd: None,
    path: syscall_arg(0),
    path2: None,
    flags: None,
    fixed_flags: 0,
    how: None,
});
file_prog!(undenia_sys_enter_rmdir, FileArgs {
    op: file_op::UNLINK,
    dfd: None,
    path: syscall_arg(0),
    path2: None,
    flags: None,
    fixed_flags: 0,
    how: None,
});
file_prog!(undenia_sys_enter_renameat, FileArgs {
    op: file_op::RENAME,
    dfd: Some(syscall_arg(0)),
    path: syscall_arg(1),
    path2: Some(syscall_arg(3)),
    flags: None,
    fixed_flags: 0,
    how: None,
});
file_prog!(undenia_sys_enter_rename, FileArgs {
    op: file_op::RENAME,
    dfd: None,
    path: syscall_arg(0),
    path2: Some(syscall_arg(1)),
    flags: None,
    fixed_flags: 0,
    how: None,
});

/// Attached to every `sys_exit_*` matching the enter programs above.
#[tracepoint]
pub fn undenia_sys_exit_file(ctx: TracePointContext) -> u32 {
    let key = bpf_get_current_pid_tgid();
    let Some(p) = PENDING.get_ptr(&key) else {
        return 0;
    };
    // SAFETY: fixed syscall exit layout.
    let ret: i64 = unsafe { ctx.read_at(c::SYSCALL_RET) }.unwrap_or(-1);
    // SAFETY: `p` points to a map value.
    let watch = unsafe { (*p).hdr.kind } & c::PROVISIONAL;
    if ret >= 0 && room(watch, (key >> 32) as u32) {
        // SAFETY: `p` points to a map value; the helper copies it without
        // going through the stack.
        if EVENTS.output::<c::File>(unsafe { &*p }, 0).is_err() {
            dropped();
        }
    }
    let _ = PENDING.remove(&key);
    0
}

// ------------------------------------------------------------- network ----

#[tracepoint]
pub fn undenia_inet_sock_set_state(ctx: TracePointContext) -> u32 {
    let _ = inet_state(&ctx);
    0
}

#[inline(always)]
fn inet_state(ctx: &TracePointContext) -> Result<(), i64> {
    // SAFETY: offsets from the tracefs format.
    let newstate: i32 = unsafe { ctx.read_at(layout_at(layout::INET_NEWSTATE)) }.map_err(i64::from)?;
    if newstate != TCP_SYN_SENT {
        return Ok(());
    }
    let pid = current_tgid();
    let Some(watch) = watched(pid) else {
        return Ok(());
    };
    // SAFETY: as above.
    let (proto, family, dport) = unsafe {
        (
            ctx.read_at::<u16>(layout_at(layout::INET_PROTOCOL)).map_err(i64::from)?,
            ctx.read_at::<u16>(layout_at(layout::INET_FAMILY)).map_err(i64::from)?,
            ctx.read_at::<u16>(layout_at(layout::INET_DPORT)).map_err(i64::from)?,
        )
    };
    if proto != IPPROTO_TCP || !room(watch, pid) {
        return Ok(());
    }
    let mut rec = c::Connect {
        hdr: header(kind::CONNECT | watch),
        family,
        proto,
        dport,
        _pad: 0,
        daddr: [0; 16],
    };
    let base = ctx.as_ptr() as *const u8;
    // SAFETY: reads inside the tracepoint record.
    unsafe {
        if family == AF_INET {
            let src = base.wrapping_add(layout_at(layout::INET_DADDR));
            bpf_probe_read_kernel_buf(src, &mut rec.daddr[..4]).map_err(i64::from)?;
        } else {
            let src = base.wrapping_add(layout_at(layout::INET_DADDR_V6));
            bpf_probe_read_kernel_buf(src, &mut rec.daddr).map_err(i64::from)?;
        }
    }
    if EVENTS.output::<c::Connect>(&rec, 0).is_err() {
        dropped();
    }
    Ok(())
}

// ------------------------------------------------------------- signals ----

#[tracepoint]
pub fn undenia_signal_generate(ctx: TracePointContext) -> u32 {
    let me = sensor_pid();
    if me == 0 {
        return 0;
    }
    // SAFETY: offsets from the tracefs format.
    let (target, sig, result) = unsafe {
        (
            ctx.read_at::<i32>(layout_at(layout::SIGNAL_PID)).unwrap_or(0),
            ctx.read_at::<i32>(layout_at(layout::SIGNAL_SIG)).unwrap_or(0),
            ctx.read_at::<i32>(layout_at(layout::SIGNAL_RESULT)).unwrap_or(0),
        )
    };
    if target as u32 != me {
        return 0;
    }
    let rec = c::Signal {
        hdr: header(kind::SIGNAL),
        target: target as u32,
        sig,
        result,
        _pad: 0,
    };
    if EVENTS.output::<c::Signal>(&rec, 0).is_err() {
        dropped();
    }
    0
}

#[cfg(not(test))]
#[panic_handler]
fn panic(_info: &core::panic::PanicInfo) -> ! {
    loop {}
}

/// GPL-compatible license declaration required by the GPL-only helpers
/// (see Cargo.toml).
#[link_section = "license"]
#[no_mangle]
static LICENSE: [u8; 4] = *b"GPL\0";
