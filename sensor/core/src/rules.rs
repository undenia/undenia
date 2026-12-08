// SPDX-License-Identifier: Apache-2.0

//! Rules that recognize AI agent processes.
//!
//! A rule matches an `exec` when every non-empty criterion matches:
//!
//! - `exe_names`: glob patterns on the file name of the executed path or of
//!   `argv[0]` (e.g. `claude`, `python3*`);
//! - `exe_paths`: glob patterns on the full executed path;
//! - `argv_contains`: at least one argument (after `argv[0]`) contains one of
//!   these substrings;
//! - `cgroup_contains`: the control group path contains one of these
//!   substrings (e.g. a container id or a Kubernetes pod UID).
//!
//! A rule needs at least one of `exe_names`, `exe_paths` or `cgroup_contains`.
//! Once a process matches, it and every descendant are attributed to the
//! agent (see [`crate::tracker`]).

use serde::Deserialize;

use crate::error::{Result, SensorError};
use crate::model::ExecInfo;

/// Maximum number of rules.
pub const MAX_RULES: usize = 256;
/// Maximum number of patterns per criterion.
pub const MAX_PATTERNS: usize = 64;
/// Maximum length of a pattern or identifier.
pub const MAX_PATTERN_LEN: usize = 256;

/// One agent recognition rule.
#[derive(Clone, Debug, Deserialize, PartialEq, Eq)]
#[serde(deny_unknown_fields)]
pub struct AgentRule {
    /// Stable identifier of the agent family (e.g. `claude-code`). Lowercase
    /// ASCII letters, digits, `-`, `_` and `.`.
    pub id: String,
    /// Display name.
    #[serde(default)]
    pub name: String,
    /// Globs on the executable file name.
    #[serde(default)]
    pub exe_names: Vec<String>,
    /// Globs on the executable path.
    #[serde(default)]
    pub exe_paths: Vec<String>,
    /// Substrings searched in the arguments.
    #[serde(default)]
    pub argv_contains: Vec<String>,
    /// Substrings searched in the control group path.
    #[serde(default)]
    pub cgroup_contains: Vec<String>,
}

impl AgentRule {
    fn validate(&self) -> Result<()> {
        let bad = |m: &str| {
            Err(SensorError::Config(format!(
                "agent rule {:?}: {m}",
                self.id
            )))
        };
        if self.id.is_empty()
            || self.id.len() > 64
            || !self
                .id
                .bytes()
                .all(|b| b.is_ascii_lowercase() || b.is_ascii_digit() || b"-_.".contains(&b))
        {
            return bad("id must be 1-64 chars of [a-z0-9._-]");
        }
        if self.name.len() > MAX_PATTERN_LEN {
            return bad("name too long");
        }
        if self.exe_names.is_empty() && self.exe_paths.is_empty() && self.cgroup_contains.is_empty()
        {
            return bad("needs exe_names, exe_paths or cgroup_contains");
        }
        for list in [
            &self.exe_names,
            &self.exe_paths,
            &self.argv_contains,
            &self.cgroup_contains,
        ] {
            if list.len() > MAX_PATTERNS {
                return bad("too many patterns");
            }
            if list
                .iter()
                .any(|p| p.is_empty() || p.len() > MAX_PATTERN_LEN)
            {
                return bad("patterns must be 1-256 bytes");
            }
        }
        Ok(())
    }

    /// Whether this rule matches an exec.
    pub fn matches(&self, exec: &ExecInfo) -> bool {
        let names_ok = self.exe_names.is_empty() || {
            let file = basename(&exec.path);
            let arg0 = exec.argv.first().map(|a| basename(a));
            self.exe_names.iter().any(|p| {
                glob_match_platform(p, file) || arg0.is_some_and(|a| glob_match_platform(p, a))
            })
        };
        let paths_ok = self.exe_paths.is_empty()
            || self
                .exe_paths
                .iter()
                .any(|p| glob_match_platform(p, &exec.path));
        let argv_ok = self.argv_contains.is_empty()
            || exec
                .argv
                .iter()
                .skip(1)
                .any(|a| self.argv_contains.iter().any(|s| a.contains(s.as_str())));
        let cgroup_ok = self.cgroup_contains.is_empty()
            || exec
                .cgroup
                .as_deref()
                .is_some_and(|c| self.cgroup_contains.iter().any(|s| c.contains(s.as_str())));
        names_ok && paths_ok && argv_ok && cgroup_ok
    }
}

/// An ordered set of rules; the first match wins.
#[derive(Clone, Debug, Default, PartialEq, Eq)]
pub struct RuleSet {
    rules: Vec<AgentRule>,
}

impl RuleSet {
    /// Builds a rule set from validated rules.
    pub fn new(rules: Vec<AgentRule>) -> Result<Self> {
        if rules.len() > MAX_RULES {
            return Err(SensorError::Config(format!(
                "at most {MAX_RULES} agent rules"
            )));
        }
        for r in &rules {
            r.validate()?;
        }
        Ok(Self { rules })
    }

    /// User rules first, then the built-in rules when `builtin` is set.
    pub fn with_builtin(user: Vec<AgentRule>, builtin: bool) -> Result<Self> {
        let mut rules = user;
        if builtin {
            rules.extend(builtin_rules());
        }
        Self::new(rules)
    }

    /// The first rule matching `exec`.
    pub fn find(&self, exec: &ExecInfo) -> Option<&AgentRule> {
        self.rules.iter().find(|r| r.matches(exec))
    }

    /// Whether any rule looks at control groups (the capture layer then reads
    /// them for every exec).
    pub fn needs_cgroup(&self) -> bool {
        self.rules.iter().any(|r| !r.cgroup_contains.is_empty())
    }

    /// Number of rules.
    pub fn len(&self) -> usize {
        self.rules.len()
    }

    /// Whether the set is empty.
    pub fn is_empty(&self) -> bool {
        self.rules.is_empty()
    }
}

fn rule(id: &str, name: &str, exe_names: &[&str], argv_contains: &[&str]) -> AgentRule {
    AgentRule {
        id: id.into(),
        name: name.into(),
        exe_names: exe_names.iter().map(|s| (*s).into()).collect(),
        exe_paths: Vec::new(),
        argv_contains: argv_contains.iter().map(|s| (*s).into()).collect(),
        cgroup_contains: Vec::new(),
    }
}

/// Built-in rules for well-known coding agents and agent frameworks.
///
/// These are heuristics on names and arguments. An agent renamed on purpose
/// escapes them: deployments that need certainty should run agents under a
/// dedicated user, container or cgroup and add a `cgroup_contains` rule, or
/// declare the agent through the SDK.
pub fn builtin_rules() -> Vec<AgentRule> {
    const NODE: &[&str] = &["node", "nodejs", "bun", "deno"];
    const PYTHON: &[&str] = &["python", "python3", "python3.*", "pypy3"];
    vec![
        rule("claude-code", "Claude Code", &["claude"], &[]),
        rule(
            "claude-code",
            "Claude Code",
            NODE,
            &["@anthropic-ai/claude-code", "claude-code/cli"],
        ),
        rule("codex", "OpenAI Codex CLI", &["codex"], &[]),
        rule("codex", "OpenAI Codex CLI", NODE, &["@openai/codex"]),
        rule("cursor-agent", "Cursor Agent", &["cursor-agent"], &[]),
        rule("gemini-cli", "Gemini CLI", &["gemini"], &[]),
        rule("gemini-cli", "Gemini CLI", NODE, &["@google/gemini-cli"]),
        rule("aider", "Aider", &["aider"], &[]),
        rule("aider", "Aider", PYTHON, &["aider"]),
        rule("openhands", "OpenHands", &["openhands"], &[]),
        rule("openhands", "OpenHands", PYTHON, &["openhands"]),
        rule(
            "python-agent",
            "Python agent framework",
            PYTHON,
            &[
                "crewai",
                "autogen",
                "langgraph",
                "langchain",
                "smolagents",
                "openai_agents",
                "agents_sdk",
                "claude_agent_sdk",
                "pydantic_ai",
                "llama_index",
            ],
        ),
    ]
}

/// Whether names and paths compare case-insensitively on this platform
/// (Windows and macOS file systems are case-insensitive by default).
pub const CASE_INSENSITIVE: bool = cfg!(any(windows, target_os = "macos"));

/// File name part of a path. On Windows, `\\` also separates components and
/// a trailing `.exe` is removed so that `claude.exe` matches `claude`.
pub fn basename(path: &str) -> &str {
    let name = if cfg!(windows) {
        path.rsplit(['/', '\\']).next().unwrap_or(path)
    } else {
        path.rsplit('/').next().unwrap_or(path)
    };
    if cfg!(windows) {
        let n = name.len();
        if n > 4 && name.is_char_boundary(n - 4) && name[n - 4..].eq_ignore_ascii_case(".exe") {
            return &name[..n - 4];
        }
    }
    name
}

/// [`glob_match`] with the platform's case rule.
pub fn glob_match_platform(pattern: &str, text: &str) -> bool {
    if CASE_INSENSITIVE {
        glob_match(&pattern.to_lowercase(), &text.to_lowercase())
    } else {
        glob_match(pattern, text)
    }
}

/// Glob matching with `*` (any run of characters, `/` included) and `?` (one
/// character). Linear time, no backtracking blow-up.
pub fn glob_match(pattern: &str, text: &str) -> bool {
    let p: Vec<char> = pattern.chars().collect();
    let t: Vec<char> = text.chars().collect();
    let (mut pi, mut ti) = (0usize, 0usize);
    let mut star: Option<usize> = None;
    let mut mark = 0usize;
    while ti < t.len() {
        if pi < p.len() && (p[pi] == '?' || p[pi] == t[ti]) {
            pi += 1;
            ti += 1;
        } else if pi < p.len() && p[pi] == '*' {
            star = Some(pi);
            mark = ti;
            pi += 1;
        } else if let Some(s) = star {
            pi = s + 1;
            mark += 1;
            ti = mark;
        } else {
            return false;
        }
    }
    while pi < p.len() && p[pi] == '*' {
        pi += 1;
    }
    pi == p.len()
}

#[cfg(test)]
mod tests {
    use super::*;
    use proptest::prelude::*;

    fn exec(path: &str, argv: &[&str]) -> ExecInfo {
        ExecInfo {
            pid: 10,
            ppid: Some(1),
            uid: 1000,
            path: path.into(),
            argv: argv.iter().map(|s| (*s).into()).collect(),
            argv_truncated: false,
            cwd: None,
            cgroup: None,
            preexisting: false,
        }
    }

    #[test]
    fn glob() {
        assert!(glob_match("claude", "claude"));
        assert!(!glob_match("claude", "claude2"));
        assert!(glob_match("python3*", "python3.12"));
        assert!(glob_match("/opt/*/bin/agent", "/opt/x/y/bin/agent"));
        assert!(glob_match("a?c", "abc"));
        assert!(!glob_match("a?c", "ac"));
        assert!(glob_match("*", ""));
        assert!(glob_match("**a*", "bab"));
    }

    #[test]
    fn builtin_matches_known_agents() {
        let rs = RuleSet::with_builtin(vec![], true).unwrap();
        let cases = [
            (
                exec("/usr/local/bin/claude", &["claude", "-p", "fix"]),
                "claude-code",
            ),
            (
                exec(
                    "/usr/bin/node",
                    &[
                        "node",
                        "/usr/lib/node_modules/@anthropic-ai/claude-code/cli.js",
                    ],
                ),
                "claude-code",
            ),
            (
                exec("/home/u/.local/bin/codex", &["codex", "exec"]),
                "codex",
            ),
            (
                exec("/usr/bin/cursor-agent", &["cursor-agent"]),
                "cursor-agent",
            ),
            (exec("/usr/bin/gemini", &["gemini"]), "gemini-cli"),
            (
                exec("/usr/bin/python3.12", &["python3", "-m", "aider"]),
                "aider",
            ),
            (
                exec("/usr/bin/python3", &["python3", "-m", "openhands.core"]),
                "openhands",
            ),
            (
                exec("/usr/bin/python3", &["python3", "crew.py", "--crewai"]),
                "python-agent",
            ),
        ];
        for (e, id) in cases {
            assert_eq!(rs.find(&e).map(|r| r.id.as_str()), Some(id), "{e:?}");
        }
        assert!(rs.find(&exec("/usr/bin/ls", &["ls", "claude"])).is_none());
        assert!(rs
            .find(&exec("/usr/bin/python3", &["python3", "x.py"]))
            .is_none());
        assert!(rs
            .find(&exec("/usr/bin/node", &["node", "server.js"]))
            .is_none());
    }

    #[test]
    fn argv0_name_matches() {
        let rs = RuleSet::with_builtin(vec![], true).unwrap();
        // Shebang scripts are reported with the script path, but argv[0]
        // may also carry the name.
        assert!(rs.find(&exec("/usr/bin/env", &["claude"])).is_some());
    }

    #[test]
    fn basename_per_platform() {
        assert_eq!(basename("/usr/bin/claude"), "claude");
        if cfg!(windows) {
            assert_eq!(basename(r"C:\Users\u\AppData\claude.EXE"), "claude");
        } else {
            assert_eq!(basename(r"dir\claude.exe"), r"dir\claude.exe");
        }
        assert_eq!(glob_match_platform("Claude", "claude"), CASE_INSENSITIVE);
    }

    #[test]
    fn cgroup_rule() {
        let r = AgentRule {
            id: "sandbox".into(),
            name: String::new(),
            exe_names: vec![],
            exe_paths: vec![],
            argv_contains: vec![],
            cgroup_contains: vec!["agent-sandbox.slice".into()],
        };
        let rs = RuleSet::new(vec![r]).unwrap();
        assert!(rs.needs_cgroup());
        let mut e = exec("/bin/sh", &["sh"]);
        assert!(rs.find(&e).is_none());
        e.cgroup = Some("/agent-sandbox.slice/run-1.scope".into());
        assert!(rs.find(&e).is_some());
    }

    #[test]
    fn validation() {
        let mut r = rule("Bad Id", "", &["x"], &[]);
        assert!(RuleSet::new(vec![r.clone()]).is_err());
        r.id = "ok".into();
        assert!(RuleSet::new(vec![r.clone()]).is_ok());
        r.exe_names.clear();
        assert!(RuleSet::new(vec![r.clone()]).is_err());
        r.exe_names = vec![String::new()];
        assert!(RuleSet::new(vec![r]).is_err());
    }

    fn naive(p: &[char], t: &[char]) -> bool {
        match (p.first(), t.first()) {
            (None, None) => true,
            (Some('*'), _) => naive(&p[1..], t) || (!t.is_empty() && naive(p, &t[1..])),
            (Some('?'), Some(_)) => naive(&p[1..], &t[1..]),
            (Some(a), Some(b)) if a == b => naive(&p[1..], &t[1..]),
            _ => false,
        }
    }

    proptest! {
        #[test]
        fn glob_agrees_with_naive(p in "[ab*?]{0,8}", t in "[ab]{0,10}") {
            let pc: Vec<char> = p.chars().collect();
            let tc: Vec<char> = t.chars().collect();
            prop_assert_eq!(glob_match(&p, &t), naive(&pc, &tc));
        }

        #[test]
        fn literal_pattern_matches_itself(s in "[a-z0-9./_-]{0,40}") {
            prop_assert!(glob_match(&s, &s));
        }
    }
}
