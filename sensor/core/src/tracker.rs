// SPDX-License-Identifier: Apache-2.0

//! Process tree tracking and agent attribution.
//!
//! Only agent processes are tracked: a process becomes an agent process when
//! its exec matches a rule (it is then the root of a new agent session), when
//! it is forked or executed by an agent process, or when an SDK declares it.
//! Everything else is filtered out. The table is bounded; when it is full,
//! new descendants are not tracked and counted in
//! [`ProcessTracker::untracked`].

use std::collections::HashMap;
use std::sync::Arc;

use undenia_format::Agent;

use crate::model::ExecInfo;
use crate::rules::RuleSet;

/// Default maximum number of tracked processes.
pub const DEFAULT_MAX_TRACKED: usize = 65_536;

/// An agent session: one root process matched by a rule and its descendants.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct AgentSession {
    /// Agent as written in events: `id` is `<rule id>:<session uuid>`.
    pub agent: Agent,
    /// Rule that matched the root.
    pub rule_id: String,
    /// Process id of the root.
    pub root_pid: u32,
}

/// What the tracker decided about an exec.
#[derive(Clone, Debug, PartialEq, Eq)]
pub enum ExecDecision {
    /// Not an agent process: drop.
    Ignore,
    /// The process starts a new agent session.
    NewRoot(Arc<AgentSession>),
    /// The process belongs to an existing session.
    Descendant(Arc<AgentSession>),
}

/// Tracks agent processes.
#[derive(Debug)]
pub struct ProcessTracker {
    rules: RuleSet,
    procs: HashMap<u32, Arc<AgentSession>>,
    max: usize,
    untracked: u64,
    ignore_pids: Vec<u32>,
    new_session_id: fn() -> String,
}

impl ProcessTracker {
    /// Creates a tracker. `new_session_id` returns a fresh unique id for each
    /// agent session (a UUID v7 in production).
    pub fn new(rules: RuleSet, max: usize, new_session_id: fn() -> String) -> Self {
        Self {
            rules,
            procs: HashMap::new(),
            max: max.max(1),
            untracked: 0,
            ignore_pids: Vec::new(),
            new_session_id,
        }
    }

    /// Never attribute these processes (the sensor itself).
    pub fn ignore_pid(&mut self, pid: u32) {
        self.ignore_pids.push(pid);
        self.procs.remove(&pid);
    }

    /// The rule set.
    pub fn rules(&self) -> &RuleSet {
        &self.rules
    }

    fn insert(&mut self, pid: u32, s: Arc<AgentSession>) -> bool {
        if self.ignore_pids.contains(&pid) {
            return false;
        }
        if self.procs.len() >= self.max && !self.procs.contains_key(&pid) {
            self.untracked += 1;
            return false;
        }
        self.procs.insert(pid, s);
        true
    }

    /// The session of a process, if it is an agent process.
    pub fn session_of(&self, pid: u32) -> Option<&Arc<AgentSession>> {
        self.procs.get(&pid)
    }

    /// Handles a fork: the child inherits the parent's session.
    pub fn on_fork(&mut self, parent: u32, child: u32) -> Option<Arc<AgentSession>> {
        let s = self.procs.get(&parent)?.clone();
        self.insert(child, s.clone()).then_some(s)
    }

    /// Handles an exec.
    pub fn on_exec(&mut self, exec: &ExecInfo) -> ExecDecision {
        if self.ignore_pids.contains(&exec.pid) {
            return ExecDecision::Ignore;
        }
        if let Some(s) = self.procs.get(&exec.pid) {
            return ExecDecision::Descendant(s.clone());
        }
        if let Some(s) = exec.ppid.and_then(|pp| self.procs.get(&pp)).cloned() {
            return if self.insert(exec.pid, s.clone()) {
                ExecDecision::Descendant(s)
            } else {
                ExecDecision::Ignore
            };
        }
        let Some(rule) = self.rules.find(exec) else {
            return ExecDecision::Ignore;
        };
        let session = Arc::new(AgentSession {
            agent: Agent::new(
                format!("{}:{}", rule.id, (self.new_session_id)()),
                if rule.name.is_empty() {
                    rule.id.clone()
                } else {
                    rule.name.clone()
                },
            ),
            rule_id: rule.id.clone(),
            root_pid: exec.pid,
        });
        if self.insert(exec.pid, session.clone()) {
            ExecDecision::NewRoot(session)
        } else {
            ExecDecision::Ignore
        }
    }

    /// Declares a process as an agent root (SDK registration). Returns the
    /// existing session when the process is already tracked.
    pub fn declare(&mut self, pid: u32, rule_id: &str, name: &str) -> Option<Arc<AgentSession>> {
        if let Some(s) = self.procs.get(&pid) {
            return Some(s.clone());
        }
        let session = Arc::new(AgentSession {
            agent: Agent::new(format!("{rule_id}:{}", (self.new_session_id)()), name),
            rule_id: rule_id.to_owned(),
            root_pid: pid,
        });
        self.insert(pid, session.clone()).then_some(session)
    }

    /// Handles an exit; returns the session the process belonged to.
    pub fn on_exit(&mut self, pid: u32) -> Option<Arc<AgentSession>> {
        self.procs.remove(&pid)
    }

    /// Number of tracked processes.
    pub fn tracked(&self) -> usize {
        self.procs.len()
    }

    /// Number of agent descendants that could not be tracked (table full).
    pub fn untracked(&self) -> u64 {
        self.untracked
    }

    /// Distinct sessions currently alive.
    pub fn active_sessions(&self) -> usize {
        let mut ids: Vec<&str> = self.procs.values().map(|s| s.agent.id.as_str()).collect();
        ids.sort_unstable();
        ids.dedup();
        ids.len()
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use proptest::prelude::*;
    use std::sync::atomic::{AtomicU64, Ordering};

    static N: AtomicU64 = AtomicU64::new(0);
    fn sid() -> String {
        format!("s{}", N.fetch_add(1, Ordering::Relaxed))
    }

    fn exec(pid: u32, ppid: Option<u32>, path: &str) -> ExecInfo {
        ExecInfo {
            pid,
            ppid,
            uid: 1000,
            path: path.into(),
            argv: vec![crate::rules::basename(path).into()],
            argv_truncated: false,
            cwd: None,
            cgroup: None,
            preexisting: false,
        }
    }

    fn tracker(max: usize) -> ProcessTracker {
        ProcessTracker::new(RuleSet::with_builtin(vec![], true).unwrap(), max, sid)
    }

    #[test]
    fn descendants_inherit() {
        let mut t = tracker(100);
        assert_eq!(
            t.on_exec(&exec(5, Some(1), "/bin/bash")),
            ExecDecision::Ignore
        );
        let ExecDecision::NewRoot(s) = t.on_exec(&exec(10, Some(5), "/usr/bin/claude")) else {
            panic!("root expected")
        };
        assert!(s.agent.id.starts_with("claude-code:"));
        assert_eq!(s.agent.name, "Claude Code");
        assert!(t.on_fork(10, 11).is_some());
        assert_eq!(
            t.on_exec(&exec(11, Some(10), "/bin/sh")),
            ExecDecision::Descendant(s.clone())
        );
        // exec without fork event but with ppid
        assert_eq!(
            t.on_exec(&exec(12, Some(11), "/usr/bin/git")),
            ExecDecision::Descendant(s.clone())
        );
        // a nested agent stays in the outer session
        assert_eq!(
            t.on_exec(&exec(12, Some(11), "/usr/bin/codex")),
            ExecDecision::Descendant(s.clone())
        );
        assert!(t.on_fork(5, 6).is_none());
        assert_eq!(t.on_exit(11).unwrap(), s);
        assert!(t.session_of(11).is_none());
        assert_eq!(t.tracked(), 2);
        assert_eq!(t.active_sessions(), 1);
    }

    #[test]
    fn bounded() {
        let mut t = tracker(2);
        assert!(matches!(
            t.on_exec(&exec(10, None, "/usr/bin/claude")),
            ExecDecision::NewRoot(_)
        ));
        assert!(t.on_fork(10, 11).is_some());
        assert!(t.on_fork(10, 12).is_none());
        assert_eq!(t.untracked(), 1);
        assert_eq!(t.tracked(), 2);
    }

    #[test]
    fn ignored_pid() {
        let mut t = tracker(10);
        t.ignore_pid(42);
        assert_eq!(
            t.on_exec(&exec(42, None, "/usr/bin/claude")),
            ExecDecision::Ignore
        );
        assert!(matches!(
            t.on_exec(&exec(10, None, "/usr/bin/claude")),
            ExecDecision::NewRoot(_)
        ));
        assert!(t.on_fork(10, 42).is_none());
    }

    #[test]
    fn declare() {
        let mut t = tracker(10);
        let s = t.declare(77, "sdk", "My agent").unwrap();
        assert_eq!(t.declare(77, "x", "y").unwrap(), s);
        assert!(t.on_fork(77, 78).is_some());
    }

    #[derive(Debug, Clone)]
    enum Op {
        Fork(u32, u32),
        ExecAgent(u32),
        ExecOther(u32, u32),
        Exit(u32),
    }

    fn op() -> impl Strategy<Value = Op> {
        prop_oneof![
            (0u32..20, 0u32..20).prop_map(|(a, b)| Op::Fork(a, b)),
            (0u32..20).prop_map(Op::ExecAgent),
            (0u32..20, 0u32..20).prop_map(|(a, b)| Op::ExecOther(a, b)),
            (0u32..20).prop_map(Op::Exit),
        ]
    }

    proptest! {
        /// Model check: a process is tracked iff it is an agent root or was
        /// created/executed by a tracked process, and has not exited.
        #[test]
        fn matches_reference_model(ops in proptest::collection::vec(op(), 0..60)) {
            let mut t = tracker(1000);
            let mut model: HashMap<u32, bool> = HashMap::new();
            for o in ops {
                match o {
                    Op::Fork(p, c) => {
                        t.on_fork(p, c);
                        if model.get(&p).copied().unwrap_or(false) { model.insert(c, true); }
                    }
                    Op::ExecAgent(p) => {
                        t.on_exec(&exec(p, None, "/usr/bin/claude"));
                        model.insert(p, true);
                    }
                    Op::ExecOther(p, pp) => {
                        t.on_exec(&exec(p, Some(pp), "/bin/ls"));
                        let tracked = model.get(&p).copied().unwrap_or(false)
                            || model.get(&pp).copied().unwrap_or(false);
                        model.insert(p, tracked);
                    }
                    Op::Exit(p) => {
                        t.on_exit(p);
                        model.remove(&p);
                    }
                }
                for pid in 0u32..20 {
                    prop_assert_eq!(t.session_of(pid).is_some(), model.get(&pid).copied().unwrap_or(false));
                }
            }
        }
    }
}
