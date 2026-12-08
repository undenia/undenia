// SPDX-License-Identifier: Apache-2.0

//! Resource usage of the sensor process, for `sensor.health` events.

/// A sample of process resource usage.
#[derive(Clone, Copy, Debug, Default, PartialEq, Eq)]
pub struct Usage {
    /// CPU time used so far, in microseconds.
    pub cpu_us: u64,
    /// Resident set size in bytes.
    pub rss_bytes: u64,
}

/// Samples the current process.
#[cfg(target_os = "linux")]
pub fn sample() -> Usage {
    fn read() -> Option<Usage> {
        let stat = std::fs::read_to_string("/proc/self/stat").ok()?;
        // Fields after the command name, which is in parentheses and may
        // contain spaces.
        let rest = stat.rsplit_once(')')?.1;
        let f: Vec<&str> = rest.split_whitespace().collect();
        // utime and stime are fields 14 and 15 of the full line, i.e. 11 and
        // 12 after the state field (index 0 here).
        let utime: u64 = f.get(11)?.parse().ok()?;
        let stime: u64 = f.get(12)?.parse().ok()?;
        let ticks = rustix::param::clock_ticks_per_second().max(1);
        let statm = std::fs::read_to_string("/proc/self/statm").ok()?;
        let rss_pages: u64 = statm.split_whitespace().nth(1)?.parse().ok()?;
        Some(Usage {
            cpu_us: (utime + stime).saturating_mul(1_000_000) / ticks,
            rss_bytes: rss_pages.saturating_mul(rustix::param::page_size() as u64),
        })
    }
    read().unwrap_or_default()
}

/// Samples the current process (not implemented on this platform yet).
#[cfg(not(target_os = "linux"))]
pub fn sample() -> Usage {
    Usage::default()
}

/// CPU usage between two samples, in hundredths of a percent of one core.
pub fn cpu_pct_x100(prev: Usage, cur: Usage, wall_us: u64) -> u64 {
    if wall_us == 0 {
        return 0;
    }
    cur.cpu_us
        .saturating_sub(prev.cpu_us)
        .saturating_mul(10_000)
        / wall_us
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn pct() {
        let a = Usage {
            cpu_us: 0,
            rss_bytes: 0,
        };
        let b = Usage {
            cpu_us: 500_000,
            rss_bytes: 0,
        };
        assert_eq!(cpu_pct_x100(a, b, 1_000_000), 5000);
        assert_eq!(cpu_pct_x100(a, b, 0), 0);
        assert_eq!(cpu_pct_x100(b, a, 10), 0);
    }

    #[cfg(target_os = "linux")]
    #[test]
    fn sample_linux() {
        let u = sample();
        assert!(u.rss_bytes > 0);
    }
}
