// SPDX-License-Identifier: Apache-2.0

//! Per-tool MCP policy: `allow`, `deny` or `require_approval`.
//!
//! ```yaml
//! version: 1
//! default: allow
//! servers:
//!   github:
//!     default: require_approval
//!     tools:
//!       get_issue: allow
//!       "delete_*": deny
//! ```
//!
//! Resolution order for a call to `tool` on `server`: exact tool name, then
//! the longest matching `prefix*` pattern, then the server default, then the
//! global default.

use std::collections::BTreeMap;
use std::path::Path;

use serde::{Deserialize, Serialize};

use crate::config::{is_valid_name, parse_yaml, read_bounded};
use crate::error::ConfigError;

/// Most rules accepted in one policy.
pub const MAX_RULES: usize = 10_000;

/// What happens to a tool call.
#[derive(Clone, Copy, Debug, Deserialize, Serialize, PartialEq, Eq)]
#[serde(rename_all = "snake_case")]
pub enum Action {
    /// Forward the call.
    Allow,
    /// Refuse the call.
    Deny,
    /// Hold the call until a human decides; refuse it on timeout.
    RequireApproval,
}

impl Action {
    /// Name recorded in events.
    pub fn as_str(self) -> &'static str {
        match self {
            Self::Allow => "allow",
            Self::Deny => "deny",
            Self::RequireApproval => "require_approval",
        }
    }
}

/// Policy file.
#[derive(Clone, Debug, Deserialize, PartialEq, Eq)]
#[serde(deny_unknown_fields)]
pub struct PolicyFile {
    /// Must be 1.
    pub version: u32,
    /// Action for servers and tools without a rule.
    pub default: Action,
    /// Rules per server.
    #[serde(default)]
    pub servers: BTreeMap<String, ServerPolicy>,
}

/// Rules for one server.
#[derive(Clone, Debug, Deserialize, PartialEq, Eq)]
#[serde(deny_unknown_fields)]
pub struct ServerPolicy {
    /// Action for tools of this server without a rule.
    #[serde(default)]
    pub default: Option<Action>,
    /// Tool name or `prefix*` pattern to action.
    #[serde(default)]
    pub tools: BTreeMap<String, Action>,
}

impl Default for PolicyFile {
    /// Records everything and blocks nothing.
    fn default() -> Self {
        Self {
            version: 1,
            default: Action::Allow,
            servers: BTreeMap::new(),
        }
    }
}

impl PolicyFile {
    /// Reads and validates a policy file.
    pub fn load(path: &Path) -> Result<Self, ConfigError> {
        let text = read_bounded(path)?;
        let p: Self = parse_yaml(&text, path)?;
        p.validate()?;
        Ok(p)
    }

    /// Parses and validates a policy from text.
    pub fn from_yaml(text: &str) -> Result<Self, ConfigError> {
        let p: Self = parse_yaml(text, Path::new("<inline policy>"))?;
        p.validate()?;
        Ok(p)
    }

    /// Checks names, patterns and size.
    pub fn validate(&self) -> Result<(), ConfigError> {
        if self.version != 1 {
            return Err(ConfigError::invalid("policy version must be 1"));
        }
        let mut count = 0usize;
        for (server, sp) in &self.servers {
            if !is_valid_name(server) {
                return Err(ConfigError::invalid(format!(
                    "policy: invalid server name `{}`",
                    crate::util::sanitize(server, 64)
                )));
            }
            for pattern in sp.tools.keys() {
                count += 1;
                if !valid_tool_pattern(pattern) {
                    return Err(ConfigError::invalid(format!(
                        "policy: invalid tool pattern `{}` for server `{server}`: use a tool \
                         name or `prefix*` (letters, digits, '_', '-', '.', '/')",
                        crate::util::sanitize(pattern, 64)
                    )));
                }
            }
        }
        if count > MAX_RULES {
            return Err(ConfigError::invalid("policy: too many rules"));
        }
        Ok(())
    }

    /// Decides what to do with a call.
    pub fn decide(&self, server: &str, tool: &str) -> Action {
        let Some(sp) = self.servers.get(server) else {
            return self.default;
        };
        if let Some(a) = sp.tools.get(tool) {
            return *a;
        }
        let mut best: Option<(usize, Action)> = None;
        for (pattern, action) in &sp.tools {
            if let Some(prefix) = pattern.strip_suffix('*') {
                if tool.starts_with(prefix) && best.is_none_or(|(len, _)| prefix.len() > len) {
                    best = Some((prefix.len(), *action));
                }
            }
        }
        if let Some((_, a)) = best {
            return a;
        }
        sp.default.unwrap_or(self.default)
    }
}

fn valid_tool_pattern(p: &str) -> bool {
    let body = p.strip_suffix('*').unwrap_or(p);
    p.len() <= 128
        && !p.is_empty()
        && body
            .bytes()
            .all(|b| b.is_ascii_alphanumeric() || matches!(b, b'_' | b'-' | b'.' | b'/'))
}

#[cfg(test)]
mod tests {
    use super::*;
    use proptest::prelude::*;

    const SAMPLE: &str = r#"
version: 1
default: allow
servers:
  github:
    default: require_approval
    tools:
      get_issue: allow
      "delete_*": deny
      "delete_draft*": allow
  fs:
    tools:
      "*": deny
      read_file: allow
"#;

    #[test]
    fn resolution_order() {
        let p = PolicyFile::from_yaml(SAMPLE).unwrap();
        assert_eq!(p.decide("github", "get_issue"), Action::Allow);
        assert_eq!(p.decide("github", "delete_repo"), Action::Deny);
        assert_eq!(p.decide("github", "delete_draft_pr"), Action::Allow);
        assert_eq!(p.decide("github", "create_issue"), Action::RequireApproval);
        assert_eq!(p.decide("fs", "read_file"), Action::Allow);
        assert_eq!(p.decide("fs", "write_file"), Action::Deny);
        assert_eq!(p.decide("other", "anything"), Action::Allow);
    }

    #[test]
    fn rejects_invalid() {
        assert!(PolicyFile::from_yaml("version: 2\ndefault: allow\n").is_err());
        assert!(PolicyFile::from_yaml("version: 1\ndefault: maybe\n").is_err());
        assert!(PolicyFile::from_yaml("version: 1\ndefault: allow\nextra: 1\n").is_err());
        assert!(PolicyFile::from_yaml(
            "version: 1\ndefault: allow\nservers:\n  Bad Name:\n    tools: {}\n"
        )
        .is_err());
        assert!(PolicyFile::from_yaml(
            "version: 1\ndefault: allow\nservers:\n  s:\n    tools:\n      \"a*b\": deny\n"
        )
        .is_err());
        assert!(PolicyFile::from_yaml(
            "version: 1\ndefault: allow\nservers:\n  s:\n    tools:\n      x: forbid\n"
        )
        .is_err());
    }

    proptest! {
        #[test]
        fn deny_all_server_denies_every_tool(tool in "[a-z_]{1,20}") {
            let p = PolicyFile::from_yaml(
                "version: 1\ndefault: allow\nservers:\n  s:\n    default: deny\n",
            ).unwrap();
            prop_assert_eq!(p.decide("s", &tool), Action::Deny);
        }

        #[test]
        fn exact_rule_wins_over_patterns(tool in "[a-z]{1,10}") {
            let y = format!(
                "version: 1\ndefault: deny\nservers:\n  s:\n    tools:\n      \"*\": deny\n      \"{tool}\": allow\n"
            );
            let p = PolicyFile::from_yaml(&y).unwrap();
            prop_assert_eq!(p.decide("s", &tool), Action::Allow);
        }

        #[test]
        fn arbitrary_yaml_never_panics(s in ".{0,200}") {
            let _ = PolicyFile::from_yaml(&s);
        }
    }
}
