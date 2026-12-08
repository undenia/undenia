// SPDX-License-Identifier: Apache-2.0

//! Masking of secrets in captured command lines.
//!
//! Agents often pass credentials on the command line (`--api-key sk-…`,
//! `curl -H "Authorization: Bearer …"`). The sensor masks them before they are
//! chained: a chained value can never be erased afterwards.

/// Replacement for masked values.
pub const MASK: &str = "[REDACTED]";

/// Flags whose value is a secret (`--flag value` or `--flag=value`).
const SECRET_FLAGS: &[&str] = &[
    "--api-key",
    "--apikey",
    "--api_key",
    "--token",
    "--access-token",
    "--auth-token",
    "--password",
    "--passwd",
    "--secret",
    "--client-secret",
    "--private-key",
    "-p",
];

/// Prefixes of well-known credential formats.
const SECRET_PREFIXES: &[&str] = &[
    "sk-",
    "sk_live_",
    "sk_test_",
    "rk_live_",
    "ghp_",
    "gho_",
    "ghu_",
    "ghs_",
    "ghr_",
    "github_pat_",
    "glpat-",
    "xoxb-",
    "xoxp-",
    "xoxa-",
    "AKIA",
    "ASIA",
    "AIza",
    "hf_",
    "npm_",
    "pypi-",
];

/// Substrings (case-insensitive) that mark `NAME=value` or header values as
/// secrets.
const SECRET_WORDS: &[&str] = &[
    "password",
    "passwd",
    "secret",
    "token",
    "api_key",
    "apikey",
    "api-key",
    "authorization",
    "private_key",
    "credential",
];

fn looks_like_credential(v: &str) -> bool {
    let v = v.trim_matches(|c| c == '"' || c == '\'');
    SECRET_PREFIXES
        .iter()
        .any(|p| v.starts_with(p) && v.len() >= p.len() + 8)
        || v.contains("-----BEGIN") && v.contains("PRIVATE KEY")
}

fn has_secret_word(s: &str) -> bool {
    let l = s.to_ascii_lowercase();
    SECRET_WORDS.iter().any(|w| l.contains(w))
}

fn mask_value_after(arg: &str, sep: char) -> Option<String> {
    let (k, _) = arg.split_once(sep)?;
    Some(format!("{k}{sep}{MASK}"))
}

/// Masks one argument on its own (no context). Returns `None` when the
/// argument is kept as is.
fn mask_single(arg: &str) -> Option<String> {
    // --flag=value
    if let Some((flag, _)) = arg.split_once('=') {
        if flag.starts_with('-') && (SECRET_FLAGS.contains(&flag) || has_secret_word(flag)) {
            return mask_value_after(arg, '=');
        }
        // NAME=value (environment-style assignment)
        if !flag.is_empty()
            && flag.bytes().all(|b| b.is_ascii_alphanumeric() || b == b'_')
            && has_secret_word(flag)
        {
            return mask_value_after(arg, '=');
        }
    }
    // Header-like "Authorization: Bearer xyz" / "X-Api-Key: xyz"
    if let Some((name, _)) = arg.split_once(':') {
        if !name.contains('/') && has_secret_word(name) {
            return mask_value_after(arg, ':');
        }
    }
    // URLs with credentials: scheme://user:pass@host
    if let Some(i) = arg.find("://") {
        let rest = &arg[i + 3..];
        let auth_end = rest.find('/').unwrap_or(rest.len());
        if let Some(at) = rest[..auth_end].rfind('@') {
            if rest[..at].contains(':') {
                return Some(format!("{}{MASK}@{}", &arg[..i + 3], &rest[at + 1..]));
            }
        }
    }
    if looks_like_credential(arg) {
        return Some(MASK.into());
    }
    // A credential embedded after "Bearer " or similar.
    if arg.split_whitespace().any(looks_like_credential) {
        return Some(
            arg.split_whitespace()
                .map(|w| if looks_like_credential(w) { MASK } else { w })
                .collect::<Vec<_>>()
                .join(" "),
        );
    }
    None
}

/// Masks secrets in an argument vector. Returns the masked vector and the
/// number of masked arguments.
pub fn redact_argv(argv: &[String]) -> (Vec<String>, usize) {
    let mut out = Vec::with_capacity(argv.len());
    let mut masked = 0usize;
    let mut next_is_secret = false;
    for (i, arg) in argv.iter().enumerate() {
        if next_is_secret {
            out.push(MASK.to_owned());
            masked += 1;
            next_is_secret = false;
            continue;
        }
        if i > 0 && arg.starts_with('-') && !arg.contains('=') {
            let lower = arg.to_ascii_lowercase();
            // `-p` is a secret only for a few well-known tools (mysql); keep
            // it generic but limited to the exact flag.
            if SECRET_FLAGS.contains(&lower.as_str())
                || (lower.starts_with("--") && has_secret_word(&lower))
            {
                if lower == "-p" && !is_password_p_tool(argv) {
                    out.push(arg.clone());
                    continue;
                }
                out.push(arg.clone());
                next_is_secret = true;
                continue;
            }
        }
        // `-H "Authorization: …"` is handled by the header rule.
        match mask_single(arg) {
            Some(m) => {
                masked += 1;
                out.push(m);
            }
            None => out.push(arg.clone()),
        }
    }
    (out, masked)
}

fn is_password_p_tool(argv: &[String]) -> bool {
    argv.first()
        .map(|a| crate::rules::basename(a))
        .is_some_and(|n| matches!(n, "mysql" | "mysqldump" | "mariadb" | "sshpass"))
}

#[cfg(test)]
mod tests {
    use super::*;
    use proptest::prelude::*;

    fn r(args: &[&str]) -> Vec<String> {
        redact_argv(&args.iter().map(|s| (*s).to_string()).collect::<Vec<_>>()).0
    }

    #[test]
    fn masks_common_secrets() {
        assert_eq!(
            r(&["tool", "--api-key", "abcdef", "--x", "y"]),
            ["tool", "--api-key", MASK, "--x", "y"]
        );
        assert_eq!(r(&["tool", "--token=abc"]), ["tool", "--token=[REDACTED]"]);
        assert_eq!(
            r(&["env", "OPENAI_API_KEY=sk-abcdefghijkl", "x"]),
            ["env", "OPENAI_API_KEY=[REDACTED]", "x"]
        );
        assert_eq!(
            r(&["curl", "-H", "Authorization: Bearer abc.def"]),
            ["curl", "-H", "Authorization:[REDACTED]"]
        );
        assert_eq!(
            r(&["git", "clone", "https://user:pw@example.com/r.git"]),
            ["git", "clone", "https://[REDACTED]@example.com/r.git"]
        );
        assert_eq!(r(&["x", "ghp_0123456789abcdef"]), ["x", MASK]);
        assert_eq!(r(&["mysql", "-p", "pw"]), ["mysql", "-p", MASK]);
        assert_eq!(r(&["grep", "-p", "pat"]), ["grep", "-p", "pat"]);
        assert_eq!(
            r(&["echo", "x sk-abcdefghijklmnop y"]),
            ["echo", "x [REDACTED] y"]
        );
    }

    #[test]
    fn keeps_ordinary_arguments() {
        let args = ["git", "commit", "-m", "fix: token parsing", "src/main.rs"];
        // "fix: token parsing" has a secret word before ':' ? no: "fix" is the name.
        assert_eq!(r(&args), args);
        assert_eq!(r(&["ls", "-la", "/tmp"]), ["ls", "-la", "/tmp"]);
        assert_eq!(r(&["sk-short"]), ["sk-short"]);
    }

    proptest! {
        #[test]
        fn never_grows_count_and_keeps_len(args in proptest::collection::vec("[ -~]{0,30}", 0..12)) {
            let (out, masked) = redact_argv(&args);
            prop_assert_eq!(out.len(), args.len());
            prop_assert!(masked <= args.len());
        }

        #[test]
        fn secret_values_never_survive(secret in "[A-Za-z0-9]{12,30}") {
            let args = vec!["tool".to_string(), "--password".to_string(), secret.clone()];
            let (out, _) = redact_argv(&args);
            prop_assert!(!out.iter().any(|a| a.contains(&secret)));
            let k = format!("ghp_{secret}");
            let (out, _) = redact_argv(&["x".to_string(), k.clone()]);
            prop_assert!(!out.iter().any(|a| a.contains(&k)));
        }
    }
}
