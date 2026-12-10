// SPDX-License-Identifier: Apache-2.0

//! Resource usage of the sensor process for `sensor.health`.

use std::mem::MaybeUninit;

use undenia_sensor_core::health::Usage;

/// CPU time (`getrusage`) and resident size (`PROC_PIDTASKINFO`).
pub fn sample() -> Usage {
    let mut ru = MaybeUninit::<libc::rusage>::zeroed();
    // SAFETY: `ru` is a writable rusage; RUSAGE_SELF is valid.
    let cpu_us = if unsafe { libc::getrusage(libc::RUSAGE_SELF, ru.as_mut_ptr()) } == 0 {
        // SAFETY: getrusage succeeded and filled the structure.
        let ru = unsafe { ru.assume_init() };
        let us = |t: libc::timeval| {
            u64::try_from(t.tv_sec)
                .unwrap_or(0)
                .saturating_mul(1_000_000)
                .saturating_add(u64::try_from(t.tv_usec).unwrap_or(0))
        };
        us(ru.ru_utime).saturating_add(us(ru.ru_stime))
    } else {
        0
    };
    let mut ti = MaybeUninit::<libc::proc_taskinfo>::zeroed();
    let size = libc::c_int::try_from(std::mem::size_of::<libc::proc_taskinfo>()).unwrap_or(0);
    let Ok(pid) = libc::c_int::try_from(std::process::id()) else {
        return Usage {
            cpu_us,
            rss_bytes: 0,
        };
    };
    // SAFETY: `ti` is writable for `size` bytes.
    let n = unsafe {
        libc::proc_pidinfo(
            pid,
            libc::PROC_PIDTASKINFO,
            0,
            ti.as_mut_ptr().cast::<libc::c_void>(),
            size,
        )
    };
    let rss_bytes = if n == size {
        // SAFETY: the kernel filled the whole structure.
        unsafe { ti.assume_init() }.pti_resident_size
    } else {
        0
    };
    Usage { cpu_us, rss_bytes }
}

#[cfg(test)]
mod tests {
    #[test]
    fn samples_this_process() {
        let u = super::sample();
        assert!(u.rss_bytes > 0);
    }
}
