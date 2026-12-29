// SPDX-License-Identifier: Apache-2.0

//! FSEvents on the working directories of agent sessions.
//!
//! FSEvents reports *that* something changed under a directory, never *who*
//! changed it (no process id). It therefore never produces an event by
//! itself: a notification only makes the scanner sample the descriptors of
//! agent processes at once, which catches files still open at that moment.
//! Recording a change without knowing the process would attribute it to an
//! agent on a guess, which evidence must never do.
//!
//! The stream is delivered on a private serial dispatch queue; the callback
//! only increments a counter.

use std::collections::BTreeSet;
use std::ffi::{c_char, c_void};
use std::sync::atomic::{AtomicU64, Ordering};
use std::sync::Arc;

use core_foundation_sys::array::{kCFTypeArrayCallBacks, CFArrayCreate, CFArrayRef};
use core_foundation_sys::base::{kCFAllocatorDefault, CFIndex, CFRelease, CFTypeRef};
use core_foundation_sys::string::{kCFStringEncodingUTF8, CFStringCreateWithBytes, CFStringRef};

use crate::userspace::FsTrigger;

type FSEventStreamRef = *mut c_void;
type DispatchQueue = *mut c_void;

#[repr(C)]
struct FSEventStreamContext {
    version: CFIndex,
    info: *mut c_void,
    retain: *const c_void,
    release: *const c_void,
    copy_description: *const c_void,
}

type Callback = extern "C" fn(
    stream: FSEventStreamRef,
    info: *mut c_void,
    count: usize,
    paths: *mut c_void,
    flags: *const u32,
    ids: *const u64,
);

/// `kFSEventStreamEventIdSinceNow`.
const SINCE_NOW: u64 = u64::MAX;
/// `kFSEventStreamCreateFlagNoDefer | kFSEventStreamCreateFlagFileEvents`.
const FLAGS: u32 = 0x0000_0002 | 0x0000_0010;
/// Latency in seconds.
const LATENCY: f64 = 0.05;

#[link(name = "CoreServices", kind = "framework")]
extern "C" {
    fn FSEventStreamCreate(
        allocator: *const c_void,
        callback: Callback,
        context: *const FSEventStreamContext,
        paths: CFArrayRef,
        since_when: u64,
        latency: f64,
        flags: u32,
    ) -> FSEventStreamRef;
    fn FSEventStreamSetDispatchQueue(stream: FSEventStreamRef, queue: DispatchQueue);
    fn FSEventStreamStart(stream: FSEventStreamRef) -> u8;
    fn FSEventStreamStop(stream: FSEventStreamRef);
    fn FSEventStreamInvalidate(stream: FSEventStreamRef);
    fn FSEventStreamRelease(stream: FSEventStreamRef);
}

// libdispatch is part of libSystem.
extern "C" {
    fn dispatch_queue_create(label: *const c_char, attr: *const c_void) -> DispatchQueue;
    fn dispatch_sync_f(
        queue: DispatchQueue,
        context: *mut c_void,
        work: extern "C" fn(*mut c_void),
    );
    fn dispatch_release(object: *mut c_void);
}

extern "C" fn on_events(
    _stream: FSEventStreamRef,
    info: *mut c_void,
    count: usize,
    _paths: *mut c_void,
    _flags: *const u32,
    _ids: *const u64,
) {
    if info.is_null() {
        return;
    }
    // SAFETY: `info` is the `AtomicU64` of the `Shared` counter that the
    // stream's owner keeps alive until the stream is invalidated and the
    // queue drained (see `Stream::drop`).
    let counter = unsafe { &*(info as *const AtomicU64) };
    counter.fetch_add(count as u64, Ordering::Relaxed);
}

extern "C" fn noop(_: *mut c_void) {}

/// One running stream and its queue.
struct Stream {
    stream: FSEventStreamRef,
    queue: DispatchQueue,
}

impl Stream {
    fn start(roots: &BTreeSet<String>, counter: &Arc<AtomicU64>) -> Option<Self> {
        if roots.is_empty() {
            return None;
        }
        let mut strings: Vec<CFStringRef> = Vec::with_capacity(roots.len());
        for r in roots {
            let Ok(len) = CFIndex::try_from(r.len()) else {
                continue;
            };
            // SAFETY: `r` is valid UTF-8 for `len` bytes; the result is owned
            // (released below) or null.
            let s = unsafe {
                CFStringCreateWithBytes(
                    kCFAllocatorDefault,
                    r.as_ptr(),
                    len,
                    kCFStringEncodingUTF8,
                    0,
                )
            };
            if !s.is_null() {
                strings.push(s);
            }
        }
        let n = CFIndex::try_from(strings.len()).ok()?;
        // SAFETY: `strings` holds `n` valid CFStrings; the array retains them
        // (kCFTypeArrayCallBacks).
        let array = unsafe {
            CFArrayCreate(
                kCFAllocatorDefault,
                strings.as_ptr().cast::<*const c_void>(),
                n,
                &kCFTypeArrayCallBacks,
            )
        };
        for s in strings {
            // SAFETY: each string was created above and is released once.
            unsafe { CFRelease(s as CFTypeRef) };
        }
        if array.is_null() {
            return None;
        }
        let ctx = FSEventStreamContext {
            version: 0,
            info: Arc::as_ptr(counter) as *mut c_void,
            retain: std::ptr::null(),
            release: std::ptr::null(),
            copy_description: std::ptr::null(),
        };
        // SAFETY: valid callback, context (copied by FSEvents) and path
        // array; the counter outlives the stream (owned by `FsEvents`, which
        // drops the stream first).
        let stream = unsafe {
            FSEventStreamCreate(
                std::ptr::null(),
                on_events,
                &ctx,
                array,
                SINCE_NOW,
                LATENCY,
                FLAGS,
            )
        };
        // SAFETY: the stream retained the array if it needed it.
        unsafe { CFRelease(array as CFTypeRef) };
        if stream.is_null() {
            return None;
        }
        // SAFETY: a static NUL-terminated label; null attributes: serial queue.
        let queue = unsafe {
            dispatch_queue_create(c"com.undenia.sensor.fsevents".as_ptr(), std::ptr::null())
        };
        if queue.is_null() {
            // SAFETY: the stream was created above and never started.
            unsafe { FSEventStreamRelease(stream) };
            return None;
        }
        let s = Self { stream, queue };
        // SAFETY: valid stream and queue.
        let started = unsafe {
            FSEventStreamSetDispatchQueue(stream, queue);
            FSEventStreamStart(stream)
        };
        if started == 0 {
            // Dropping `s` invalidates and releases the stream and queue.
            return None;
        }
        Some(s)
    }
}

impl Drop for Stream {
    fn drop(&mut self) {
        // SAFETY: the stream and queue were created by `start` and are
        // released exactly once here. Stop and invalidate end the callbacks;
        // the synchronous no-op on the serial queue waits for one that was
        // already running, so the counter is no longer used afterwards.
        unsafe {
            FSEventStreamStop(self.stream);
            FSEventStreamInvalidate(self.stream);
            dispatch_sync_f(self.queue, std::ptr::null_mut(), noop);
            FSEventStreamRelease(self.stream);
            dispatch_release(self.queue);
        }
    }
}

/// FSEvents trigger.
pub struct FsEvents {
    // Declared before `counter`: dropped first.
    stream: Option<Stream>,
    counter: Arc<AtomicU64>,
    seen: u64,
}

impl std::fmt::Debug for FsEvents {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("FsEvents")
            .field("running", &self.stream.is_some())
            .field("events", &self.counter.load(Ordering::Relaxed))
            .finish()
    }
}

impl Default for FsEvents {
    fn default() -> Self {
        Self::new()
    }
}

impl FsEvents {
    /// A trigger watching nothing yet.
    pub fn new() -> Self {
        Self {
            stream: None,
            counter: Arc::new(AtomicU64::new(0)),
            seen: 0,
        }
    }

    /// Whether a stream runs.
    pub fn running(&self) -> bool {
        self.stream.is_some()
    }
}

impl FsTrigger for FsEvents {
    fn set_roots(&mut self, roots: &BTreeSet<String>) {
        self.stream = None;
        self.stream = Stream::start(roots, &self.counter);
        if !roots.is_empty() && self.stream.is_none() {
            tracing::debug!(roots = roots.len(), "FSEvents stream not started");
        }
    }

    fn fired(&mut self) -> bool {
        let n = self.counter.load(Ordering::Relaxed);
        let fired = n != self.seen;
        self.seen = n;
        fired
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::time::{Duration, Instant};

    /// Longest wait for a notification. The test ends at the first one: this
    /// only bounds a failure, and hosted runners can take tens of seconds.
    const PATIENCE: Duration = Duration::from_secs(120);

    #[test]
    fn notices_a_change() {
        let d = tempfile::tempdir().unwrap();
        // FSEvents reports canonical paths (/private/var/...).
        let root = d.path().canonicalize().unwrap();
        let mut fs = FsEvents::new();
        fs.set_roots(&BTreeSet::from([root.to_string_lossy().into_owned()]));
        assert!(fs.running());
        // FSEvents may still report the creation of the directory itself, made
        // just before the stream started: wait until it is quiet, so that the
        // notification below can only come from the files written here.
        let quiet = Instant::now() + PATIENCE;
        loop {
            std::thread::sleep(Duration::from_millis(500));
            if !fs.fired() {
                break;
            }
            assert!(Instant::now() < quiet, "FSEvents never went quiet");
        }
        let deadline = Instant::now() + PATIENCE;
        let mut fired = false;
        let mut i = 0;
        while !fired && Instant::now() < deadline {
            std::fs::write(root.join(format!("f{i}")), b"x").unwrap();
            i += 1;
            std::thread::sleep(Duration::from_millis(200));
            fired = fs.fired();
        }
        assert!(fired, "no FSEvents notification");
        fs.set_roots(&BTreeSet::new());
        assert!(!fs.running());
    }
}
