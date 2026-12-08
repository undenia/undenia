// SPDX-License-Identifier: Apache-2.0

//! Redaction of secrets found in prompts, responses and tool arguments before
//! their bodies are hashed and stored.
//!
//! Matches are replaced by `[REDACTED:<rule>]`. Replacements contain no quote
//! or backslash, so a JSON body stays valid JSON as long as a match does not
//! span two strings, which the built-in rules never do.

use regex::bytes::{Regex, RegexBuilder};
use serde::Deserialize;

use crate::error::ConfigError;

/// Most custom rules.
pub const MAX_RULES: usize = 256;
/// Longest custom pattern.
pub const MAX_PATTERN_BYTES: usize = 1024;
/// Compiled size limit for one pattern.
const REGEX_SIZE_LIMIT: usize = 1 << 20;

/// Redaction settings.
#[derive(Clone, Debug, Deserialize)]
#[serde(deny_unknown_fields, default)]
pub struct RedactionConfig {
    /// Enables redaction. On by default.
    pub enabled: bool,
    /// Uses the built-in rules (cloud keys, tokens, private keys...).
    pub builtin: bool,
    /// Additional rules.
    pub rules: Vec<RuleConfig>,
}

impl Default for RedactionConfig {
    fn default() -> Self {
        Self {
            enabled: true,
            builtin: true,
            rules: Vec::new(),
        }
    }
}

/// A custom rule.
#[derive(Clone, Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct RuleConfig {
    /// Rule name, shown in the replacement.
    pub name: String,
    /// Regular expression (Rust `regex` syntax, linear time).
    pub pattern: String,
}

impl RedactionConfig {
    /// Checks names and compiles every pattern.
    pub fn validate(&self) -> Result<(), ConfigError> {
        if self.rules.len() > MAX_RULES {
            return Err(ConfigError::invalid("recording.redaction: too many rules"));
        }
        for r in &self.rules {
            crate::config::validate_name(&r.name, "recording.redaction.rules[].name")?;
            if r.pattern.is_empty() || r.pattern.len() > MAX_PATTERN_BYTES {
                return Err(ConfigError::invalid(
                    "recording.redaction.rules[].pattern must be 1-1024 bytes",
                ));
            }
            compile(&r.pattern).map_err(|_| {
                ConfigError::invalid(format!(
                    "recording.redaction rule `{}` does not compile",
                    r.name
                ))
            })?;
        }
        Ok(())
    }
}

fn compile(p: &str) -> Result<Regex, regex::Error> {
    RegexBuilder::new(p)
        .size_limit(REGEX_SIZE_LIMIT)
        .dfa_size_limit(REGEX_SIZE_LIMIT)
        .build()
}

/// Built-in rules: well-known credential formats.
const BUILTIN: &[(&str, &str)] = &[
    (
        "private-key",
        r"-----BEGIN [A-Z0-9 ]{0,40}PRIVATE KEY-----[A-Za-z0-9+/=\s\\:,-]*?-----END [A-Z0-9 ]{0,40}PRIVATE KEY-----",
    ),
    ("aws-access-key", r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b"),
    (
        "aws-secret-key",
        r#"(?i)aws_?secret_?access_?key["'\s:=]{1,5}[A-Za-z0-9/+=]{40}"#,
    ),
    (
        "github-token",
        r"\b(?:gh[pousr]_[A-Za-z0-9]{36,255}|github_pat_[A-Za-z0-9_]{22,255})\b",
    ),
    ("gitlab-token", r"\bglpat-[A-Za-z0-9_-]{20,}\b"),
    ("anthropic-key", r"\bsk-ant-[A-Za-z0-9_-]{20,}"),
    (
        "openai-key",
        r"\bsk-(?:proj-|svcacct-|admin-)?[A-Za-z0-9_-]{20,}",
    ),
    ("google-api-key", r"\bAIza[0-9A-Za-z_-]{35}\b"),
    ("slack-token", r"\bxox[abposr]-[A-Za-z0-9-]{10,}"),
    ("stripe-key", r"\b(?:sk|rk)_(?:live|test)_[A-Za-z0-9]{16,}"),
    (
        "undenia-token",
        r"\bugw1\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}",
    ),
    (
        "jwt",
        r"\beyJ[A-Za-z0-9_-]{8,}\.eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}",
    ),
    ("bearer", r"(?i)\bbearer\s+[A-Za-z0-9._~+/-]{20,}=*"),
    (
        "password-assignment",
        r#"(?i)\b(?:password|passwd|pwd|secret|api_?key)(?:\\?["'])?\s*[:=]\s*(?:\\?["'])?[^\s"'\\]{6,}"#,
    ),
];

/// A compiled redactor.
#[derive(Clone, Debug)]
pub struct Redactor {
    rules: Vec<(String, Regex)>,
    literals: Vec<Vec<u8>>,
}

/// Result of a redaction.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Redacted {
    /// The body with secrets replaced.
    pub body: Vec<u8>,
    /// Number of replacements.
    pub count: usize,
}

impl Redactor {
    /// A redactor that changes nothing.
    pub fn disabled() -> Self {
        Self {
            rules: Vec::new(),
            literals: Vec::new(),
        }
    }

    /// Builds a redactor. `literals` are exact secrets (for example the real
    /// provider keys) that are always removed, even when rules are disabled.
    pub fn new(cfg: &RedactionConfig, literals: Vec<Vec<u8>>) -> Result<Self, ConfigError> {
        let mut rules = Vec::new();
        if cfg.enabled {
            if cfg.builtin {
                for (name, p) in BUILTIN {
                    let re = compile(p)
                        .map_err(|_| ConfigError::invalid(format!("built-in rule {name}")))?;
                    rules.push(((*name).to_owned(), re));
                }
            }
            for r in &cfg.rules {
                let re = compile(&r.pattern).map_err(|_| {
                    ConfigError::invalid(format!("redaction rule `{}` does not compile", r.name))
                })?;
                rules.push((r.name.clone(), re));
            }
        }
        let literals = literals.into_iter().filter(|l| l.len() >= 8).collect();
        Ok(Self { rules, literals })
    }

    /// Replaces every match.
    pub fn redact(&self, input: &[u8]) -> Redacted {
        let mut body = input.to_vec();
        let mut count = 0usize;
        for lit in &self.literals {
            let (b, n) = replace_literal(&body, lit, b"[REDACTED:provider-key]");
            body = b;
            count += n;
        }
        for (name, re) in &self.rules {
            let mut n = 0usize;
            let replacement = format!("[REDACTED:{name}]");
            let out = re.replace_all(&body, |_: &regex::bytes::Captures<'_>| {
                n += 1;
                replacement.as_bytes().to_vec()
            });
            if n > 0 {
                body = out.into_owned();
                count += n;
            }
        }
        Redacted { body, count }
    }
}

fn replace_literal(hay: &[u8], needle: &[u8], with: &[u8]) -> (Vec<u8>, usize) {
    if needle.is_empty() || hay.len() < needle.len() {
        return (hay.to_vec(), 0);
    }
    let mut out = Vec::with_capacity(hay.len());
    let mut i = 0;
    let mut n = 0;
    while i < hay.len() {
        if hay[i..].starts_with(needle) {
            out.extend_from_slice(with);
            i += needle.len();
            n += 1;
        } else {
            out.push(hay[i]);
            i += 1;
        }
    }
    (out, n)
}

#[cfg(test)]
mod tests {
    use super::*;
    use proptest::prelude::*;

    fn default_redactor() -> Redactor {
        Redactor::new(
            &RedactionConfig::default(),
            vec![b"literal-provider-key-123".to_vec()],
        )
        .unwrap()
    }

    // Credentials below are assembled at run time so that no string in the
    // source looks like a real secret to scanners.
    fn fake(prefix: &str, n: usize) -> String {
        format!("{prefix}{}", "A1b2C3d4".repeat(n / 8 + 1).get(..n).unwrap())
    }

    #[test]
    fn redacts_known_formats() {
        let r = default_redactor();
        for secret in [
            fake("AKIA", 16).to_uppercase(),
            fake("ghp_", 36),
            fake("sk-proj-", 40),
            fake("sk-ant-api03-", 40),
            fake("xoxb-", 24),
            fake("AIza", 35),
            format!("{}.{}.{}", fake("eyJ", 12), fake("eyJ", 12), fake("", 12)),
        ] {
            let body = format!(r#"{{"messages":[{{"content":"use {secret} please"}}]}}"#);
            let out = r.redact(body.as_bytes());
            assert!(out.count >= 1, "{secret}");
            let text = String::from_utf8(out.body).unwrap();
            assert!(!text.contains(&secret), "{secret} survived: {text}");
            serde_json::from_str::<serde_json::Value>(&text).unwrap();
        }
    }

    #[test]
    fn redacts_private_key_in_json_string() {
        let r = default_redactor();
        let body = format!(
            r#"{{"content":"-----BEGIN OPENSSH PRIVATE KEY-----\n{}\n-----END OPENSSH PRIVATE KEY-----"}}"#,
            fake("b3Bl", 64)
        );
        let out = r.redact(body.as_bytes());
        assert_eq!(out.count, 1);
        let text = String::from_utf8(out.body).unwrap();
        assert!(text.contains("[REDACTED:private-key]"));
        serde_json::from_str::<serde_json::Value>(&text).unwrap();
    }

    #[test]
    fn redacts_literals_even_when_disabled() {
        let cfg = RedactionConfig {
            enabled: false,
            ..Default::default()
        };
        let r = Redactor::new(&cfg, vec![b"literal-provider-key-123".to_vec()]).unwrap();
        let out = r.redact(b"x literal-provider-key-123 y");
        assert_eq!(out.body, b"x [REDACTED:provider-key] y");
    }

    #[test]
    fn custom_rules() {
        let cfg = RedactionConfig {
            rules: vec![RuleConfig {
                name: "employee-id".into(),
                pattern: r"EMP-\d{6}".into(),
            }],
            ..Default::default()
        };
        let r = Redactor::new(&cfg, vec![]).unwrap();
        assert_eq!(r.redact(b"EMP-123456").body, b"[REDACTED:employee-id]");
        let bad = RedactionConfig {
            rules: vec![RuleConfig {
                name: "bad".into(),
                pattern: "(".into(),
            }],
            ..Default::default()
        };
        assert!(bad.validate().is_err());
    }

    #[test]
    fn plain_text_is_unchanged() {
        let r = default_redactor();
        let body = br#"{"model":"gpt-4o","messages":[{"role":"user","content":"hello world"}]}"#;
        let out = r.redact(body);
        assert_eq!(out.count, 0);
        assert_eq!(out.body, body);
    }

    proptest! {
        #[test]
        fn never_panics_and_is_idempotent(input in proptest::collection::vec(any::<u8>(), 0..512)) {
            let r = default_redactor();
            let once = r.redact(&input);
            let twice = r.redact(&once.body);
            prop_assert_eq!(twice.count, 0);
            prop_assert_eq!(twice.body, once.body);
        }

        #[test]
        fn embedded_github_token_is_removed(prefix in "[a-z ]{0,20}", suffix in "[a-z ]{0,20}") {
            let r = default_redactor();
            let token = fake("ghp_", 36);
            let input = format!("{prefix} {token} {suffix}");
            let out = r.redact(input.as_bytes());
            let text = String::from_utf8(out.body).unwrap();
            prop_assert!(!text.contains(&token));
        }
    }
}
