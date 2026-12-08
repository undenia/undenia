// SPDX-License-Identifier: Apache-2.0

//! Process information from `/proc`.
//!
//! Used to enrich exec records (parent, control group, working directory) and
//! to find agents that were already running when the sensor started. After
//! the sensor drops its privileges, some entries of other users' processes
//! (working directory, executable link) are no longer readable; those fields
//! are then left empty rather than guessed.

use std::collections::HashMap;
use std::path::{Path, PathBuf};

use undenia_sensor_core::model::ExecInfo;
use undenia_sensor_core::rules::RuleSet;

/// Access to process information (a trait so that tests can simulate it).
pub trait ProcInfo: Send {
    /// Parent process id.
    fn ppid(&self, pid: u32) -> Option<u32>;
    /// cgroup v2 path.
    fn cgroup(&self, pid: u32) -> Option<String>;
    /// Working directory.
    fn cwd(&self, pid: u32) -> Option<String>;
}

/// `/proc` reader.
#[derive(Clone, Debug)]
pub struct ProcFs {
    root: PathBuf,
}

impl Default for ProcFs {
    fn default() -> Self {
        Self::new("/proc")
    }
}

/// Fields of `/proc/<pid>/stat` that the sensor uses.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Stat {
    /// Command name.
    pub comm: String,
    /// Parent process id.
    pub ppid: u32,
    /// Start time in clock ticks since boot.
    pub start: u64,
}

/// Parses `/proc/<pid>/stat`. The command name is in parentheses and may
/// itself contain spaces and parentheses.
pub fn parse_stat(s: &str) -> Option<Stat> {
    let open = s.find('(')?;
    let close = s.rfind(')')?;
    if close < open {
        return None;
    }
    let comm = s[open + 1..close].to_owned();
    let f: Vec<&str> = s[close + 1..].split_whitespace().collect();
    // f[0] = state, f[1] = ppid, ..., f[19] = starttime (field 22).
    Some(Stat {
        comm,
        ppid: f.get(1)?.parse().ok()?,
        start: f.get(19)?.parse().ok()?,
    })
}

/// The cgroup v2 path from `/proc/<pid>/cgroup` (`0::/path`).
pub fn parse_cgroup(s: &str) -> Option<String> {
    s.lines()
        .find_map(|l| l.strip_prefix("0::").map(str::to_owned))
}

/// Container id from a cgroup path (Docker, containerd, CRI-O, Podman).
pub fn container_id(cgroup: &str) -> Option<String> {
    for part in cgroup.split('/').rev() {
        let part = part.strip_suffix(".scope").unwrap_or(part);
        let id = part.rsplit(['-', ':']).next().unwrap_or(part);
        if id.len() == 64 && id.bytes().all(|b| b.is_ascii_hexdigit()) {
            return Some(id.to_owned());
        }
    }
    None
}

fn read_limited(p: &Path, max: usize) -> Option<Vec<u8>> {
    use std::io::Read;
    let f = std::fs::File::open(p).ok()?;
    let mut buf = Vec::new();
    f.take(max as u64).read_to_end(&mut buf).ok()?;
    Some(buf)
}

impl ProcFs {
    /// Reader rooted at `root` (normally `/proc`).
    pub fn new(root: impl Into<PathBuf>) -> Self {
        Self { root: root.into() }
    }

    fn path(&self, pid: u32, name: &str) -> PathBuf {
        self.root.join(pid.to_string()).join(name)
    }

    /// `/proc/<pid>/stat`.
    pub fn stat(&self, pid: u32) -> Option<Stat> {
        let b = read_limited(&self.path(pid, "stat"), 4096)?;
        parse_stat(&String::from_utf8_lossy(&b))
    }

    /// Command line (bounded).
    pub fn cmdline(&self, pid: u32) -> Vec<String> {
        read_limited(&self.path(pid, "cmdline"), 32 * 1024)
            .map(|b| {
                b.split(|&x| x == 0)
                    .filter(|a| !a.is_empty())
                    .take(256)
                    .map(|a| String::from_utf8_lossy(a).into_owned())
                    .collect()
            })
            .unwrap_or_default()
    }

    /// Real user id.
    pub fn uid(&self, pid: u32) -> Option<u32> {
        let b = read_limited(&self.path(pid, "status"), 16 * 1024)?;
        String::from_utf8_lossy(&b)
            .lines()
            .find_map(|l| l.strip_prefix("Uid:"))
            .and_then(|r| r.split_whitespace().next())
            .and_then(|u| u.parse().ok())
    }

    /// Executable path (may be unreadable without privileges).
    pub fn exe(&self, pid: u32) -> Option<String> {
        std::fs::read_link(self.path(pid, "exe"))
            .ok()
            .map(|p| p.to_string_lossy().into_owned())
    }

    /// Every process id.
    pub fn pids(&self) -> Vec<u32> {
        std::fs::read_dir(&self.root)
            .map(|rd| {
                rd.filter_map(|e| e.ok())
                    .filter_map(|e| e.file_name().to_str().and_then(|n| n.parse().ok()))
                    .collect()
            })
            .unwrap_or_default()
    }

    /// Finds agent processes that are already running, and their
    /// descendants, ordered parents first. Returns them as exec records.
    pub fn scan_agents(&self, rules: &RuleSet, self_pid: u32) -> Vec<ExecInfo> {
        let mut procs: Vec<(u32, Stat)> = self
            .pids()
            .into_iter()
            .filter(|&p| p != self_pid)
            .filter_map(|p| self.stat(p).map(|s| (p, s)))
            .collect();
        procs.sort_by_key(|(p, s)| (s.start, *p));
        let mut agent: HashMap<u32, bool> = HashMap::new();
        let mut out = Vec::new();
        for (pid, st) in procs {
            let argv = self.cmdline(pid);
            if argv.is_empty() {
                // Kernel threads.
                continue;
            }
            let path = self.exe(pid).unwrap_or_else(|| argv[0].clone());
            let info = ExecInfo {
                pid,
                ppid: Some(st.ppid),
                uid: self.uid(pid).unwrap_or(u32::MAX),
                path,
                argv,
                argv_truncated: false,
                cwd: self.cwd(pid),
                cgroup: if rules.needs_cgroup() {
                    self.cgroup(pid)
                } else {
                    None
                },
                preexisting: true,
            };
            let is_agent =
                agent.get(&st.ppid).copied().unwrap_or(false) || rules.find(&info).is_some();
            agent.insert(pid, is_agent);
            if is_agent {
                out.push(info);
            }
        }
        out
    }
}

impl ProcInfo for ProcFs {
    fn ppid(&self, pid: u32) -> Option<u32> {
        self.stat(pid).map(|s| s.ppid)
    }

    fn cgroup(&self, pid: u32) -> Option<String> {
        let b = read_limited(&self.path(pid, "cgroup"), 16 * 1024)?;
        parse_cgroup(&String::from_utf8_lossy(&b))
    }

    fn cwd(&self, pid: u32) -> Option<String> {
        std::fs::read_link(self.path(pid, "cwd"))
            .ok()
            .map(|p| p.to_string_lossy().into_owned())
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn stat_parsing() {
        let s = "1234 (my (weird) cmd) S 99 1234 1234 0 -1 4194560 100 0 0 0 1 2 0 0 20 0 1 0 5555 1000 10";
        let st = parse_stat(s).unwrap();
        assert_eq!(st.comm, "my (weird) cmd");
        assert_eq!(st.ppid, 99);
        assert_eq!(st.start, 5555);
        assert!(parse_stat("garbage").is_none());
    }

    #[test]
    fn cgroup_and_container() {
        let c = parse_cgroup("0::/system.slice/docker-0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef.scope\n").unwrap();
        assert_eq!(
            container_id(&c).unwrap(),
            "0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef"
        );
        assert_eq!(container_id("/user.slice/user-1000.slice"), None);
        let k = "/kubepods/burstable/pod1/cri-containerd:fedcba9876543210fedcba9876543210fedcba9876543210fedcba9876543210";
        assert!(container_id(k).is_some());
    }

    #[test]
    fn fake_proc_scan() {
        let d = tempfile::tempdir().unwrap();
        let mk = |pid: u32, ppid: u32, start: u64, argv: &[&str]| {
            let p = d.path().join(pid.to_string());
            std::fs::create_dir_all(&p).unwrap();
            std::fs::write(
                p.join("stat"),
                format!("{pid} (x) S {ppid} 0 0 0 -1 0 0 0 0 0 0 0 0 0 20 0 1 0 {start} 0 0"),
            )
            .unwrap();
            std::fs::write(p.join("cmdline"), argv.join("\0") + "\0").unwrap();
            std::fs::write(p.join("status"), "Name:\tx\nUid:\t1000\t1000\t1000\t1000\n").unwrap();
            std::fs::write(p.join("cgroup"), "0::/user.slice\n").unwrap();
        };
        mk(1, 0, 1, &["/sbin/init"]);
        mk(10, 1, 5, &["/usr/local/bin/claude", "-p", "x"]);
        mk(11, 10, 6, &["/bin/sh", "-c", "make"]);
        mk(12, 11, 7, &["make"]);
        mk(20, 1, 8, &["/usr/sbin/sshd"]);
        let fs = ProcFs::new(d.path());
        assert_eq!(fs.ppid(12), Some(11));
        assert_eq!(fs.cgroup(12).as_deref(), Some("/user.slice"));
        let rules = RuleSet::with_builtin(vec![], true).unwrap();
        let found = fs.scan_agents(&rules, 999);
        let pids: Vec<u32> = found.iter().map(|e| e.pid).collect();
        assert_eq!(pids, [10, 11, 12]);
        assert!(found.iter().all(|e| e.preexisting && e.uid == 1000));
    }
}
