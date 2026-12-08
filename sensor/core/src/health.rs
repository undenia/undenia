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

/// Samples the current process. Not implemented here: platform layers pass
/// their own sampler in `PipelineConfig::usage`.
#[cfg(not(target_os = "linux"))]
pub fn sample() -> Usage {
    Usage::default()
}

/// Name of the status file in the buffer directory.
pub const STATUS_FILE: &str = "health.json";

/// Checks a status file written by a running sensor: it must be fresh
/// (`max_age_ms`) and report a live pipeline. Returns a short summary.
pub fn check_status_file(
    path: &std::path::Path,
    now_ms: u64,
    max_age_ms: u64,
) -> Result<String, String> {
    let meta = std::fs::metadata(path).map_err(|e| format!("{}: {e}", path.display()))?;
    if meta.len() > 64 * 1024 {
        return Err("status file too large".into());
    }
    let text = std::fs::read_to_string(path).map_err(|e| format!("{}: {e}", path.display()))?;
    let v: serde_json::Value =
        serde_json::from_str(&text).map_err(|e| format!("status file: {e}"))?;
    let tick = v["last_tick_ms"].as_u64().unwrap_or(0);
    if tick == 0 || now_ms.saturating_sub(tick) > max_age_ms {
        return Err(format!(
            "sensor not running (last activity {} ms ago)",
            now_ms.saturating_sub(tick)
        ));
    }
    if v["head_seq"].is_null() {
        return Err("sensor starting".into());
    }
    Ok(text)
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

    #[test]
    fn status_file() {
        let d = tempfile::tempdir().unwrap();
        let p = d.path().join(STATUS_FILE);
        assert!(check_status_file(&p, 1000, 100).is_err());
        let s = crate::stats::Stats::new();
        crate::stats::Stats::set(&s.last_tick_ms, 1000);
        std::fs::write(&p, s.status_json(1000)).unwrap();
        assert!(check_status_file(&p, 1050, 100)
            .unwrap_err()
            .contains("starting"));
        crate::stats::Stats::set(&s.head_seq, 3);
        std::fs::write(&p, s.status_json(1000)).unwrap();
        assert!(check_status_file(&p, 1050, 100).is_ok());
        assert!(check_status_file(&p, 2000, 100).is_err());
        assert!(s.is_ready(1050, 100));
        assert!(!s.is_live(2000, 100));
    }

    #[cfg(target_os = "linux")]
    #[test]
    fn sample_linux() {
        let u = sample();
        assert!(u.rss_bytes > 0);
    }
}
