// SPDX-License-Identifier: Apache-2.0

//! Splitting of a Windows command line into arguments.
//!
//! Windows passes a single command-line string to a new process; each program
//! splits it itself. This module follows the rules of the Microsoft C runtime
//! (`CommandLineToArgvW` and `parse_cmdline` of the UCRT since 2008), which
//! nearly every program uses:
//!
//! - arguments are separated by spaces or tabs outside double quotes;
//! - the first argument (program name) ends at the first space or tab outside
//!   quotes, and backslashes in it are literal;
//! - `2n` backslashes followed by `"` give `n` backslashes and toggle quoting;
//!   `2n+1` backslashes followed by `"` give `n` backslashes and a literal `"`;
//! - inside quotes, `""` gives a literal `"` (and stays in quoted mode).
//!
//! The output is bounded: at most [`MAX_ARGS`] arguments and
//! [`MAX_ARGV_BYTES`] bytes in total; the caller is told when it was cut.

/// Maximum number of arguments kept.
pub const MAX_ARGS: usize = 1024;
/// Maximum total size of the arguments kept, in bytes.
pub const MAX_ARGV_BYTES: usize = 64 * 1024;

/// Result of [`split`].
#[derive(Clone, Debug, Default, PartialEq, Eq)]
pub struct Argv {
    /// The arguments, program name first.
    pub args: Vec<String>,
    /// Whether arguments were dropped or cut to respect the bounds.
    pub truncated: bool,
}

impl Argv {
    fn push(&mut self, arg: String, total: &mut usize) -> bool {
        if self.args.len() >= MAX_ARGS {
            self.truncated = true;
            return false;
        }
        let room = MAX_ARGV_BYTES.saturating_sub(*total);
        if arg.len() > room {
            let mut cut = room;
            while !arg.is_char_boundary(cut) {
                cut -= 1;
            }
            self.args.push(arg[..cut].to_owned());
            self.truncated = true;
            return false;
        }
        *total += arg.len();
        self.args.push(arg);
        true
    }
}

/// Splits a command line.
pub fn split(cmdline: &str) -> Argv {
    let mut out = Argv::default();
    let mut total = 0usize;
    let chars: Vec<char> = cmdline.chars().collect();
    let mut i = 0usize;

    // Program name: quotes toggle, backslashes are literal.
    let mut prog = String::new();
    let mut quoted = false;
    while i < chars.len() {
        let c = chars[i];
        if c == '"' {
            quoted = !quoted;
        } else if !quoted && (c == ' ' || c == '\t') {
            break;
        } else {
            prog.push(c);
        }
        i += 1;
    }
    if cmdline.is_empty() {
        return out;
    }
    if !out.push(prog, &mut total) {
        return out;
    }

    loop {
        while i < chars.len() && (chars[i] == ' ' || chars[i] == '\t') {
            i += 1;
        }
        if i >= chars.len() {
            break;
        }
        let mut arg = String::new();
        let mut quoted = false;
        while i < chars.len() {
            let c = chars[i];
            if c == '\\' {
                let start = i;
                while i < chars.len() && chars[i] == '\\' {
                    i += 1;
                }
                let n = i - start;
                if i < chars.len() && chars[i] == '"' {
                    arg.extend(std::iter::repeat_n('\\', n / 2));
                    if n % 2 == 1 {
                        arg.push('"');
                        i += 1;
                    }
                    // Even count: the quote is handled by the next iteration.
                } else {
                    arg.extend(std::iter::repeat_n('\\', n));
                }
                continue;
            }
            if c == '"' {
                if quoted && chars.get(i + 1) == Some(&'"') {
                    arg.push('"');
                    i += 2;
                    continue;
                }
                quoted = !quoted;
                i += 1;
                continue;
            }
            if !quoted && (c == ' ' || c == '\t') {
                break;
            }
            arg.push(c);
            i += 1;
        }
        if !out.push(arg, &mut total) {
            return out;
        }
    }
    out
}

#[cfg(test)]
mod tests {
    use super::*;
    use proptest::prelude::*;

    fn s(c: &str) -> Vec<String> {
        split(c).args
    }

    #[test]
    fn documented_examples() {
        // Examples from the Microsoft documentation of argument parsing.
        assert_eq!(s(r#"x "abc" d e"#), ["x", "abc", "d", "e"]);
        assert_eq!(s(r#"x a\\\b d"e f"g h"#), ["x", r"a\\\b", "de fg", "h"]);
        assert_eq!(s(r#"x a\\\"b c d"#), ["x", r#"a\"b"#, "c", "d"]);
        assert_eq!(s(r#"x a\\\\"b c" d e"#), ["x", r"a\\b c", "d", "e"]);
        assert_eq!(s(r#"x a"b"" c d"#), ["x", r#"ab" c d"#]);
    }

    #[test]
    fn program_name_rules() {
        assert_eq!(
            s(r#""C:\Program Files\nodejs\node.exe" cli.js --flag"#),
            [r"C:\Program Files\nodejs\node.exe", "cli.js", "--flag"]
        );
        // Backslashes before a quote in the program name stay literal.
        assert_eq!(s(r#""C:\dir\"x y"#), [r"C:\dir\x", "y"]);
        assert_eq!(s("claude.exe\t-p  hi "), ["claude.exe", "-p", "hi"]);
        assert_eq!(s(""), Vec::<String>::new());
        assert_eq!(s(" a"), ["", "a"]);
        assert_eq!(s(r#"x """#), ["x", ""]);
    }

    #[test]
    fn bounded() {
        let many = format!("p{}", " a".repeat(MAX_ARGS + 10));
        let a = split(&many);
        assert_eq!(a.args.len(), MAX_ARGS);
        assert!(a.truncated);
        let big = format!("p {}", "é".repeat(MAX_ARGV_BYTES));
        let a = split(&big);
        assert!(a.truncated);
        assert!(a.args.iter().map(String::len).sum::<usize>() <= MAX_ARGV_BYTES);
        assert!(!split("p a b").truncated);
    }

    /// Quotes an argument the way the Rust standard library does when it
    /// spawns a process on Windows.
    fn quote(a: &str) -> String {
        if !a.is_empty() && !a.contains([' ', '\t', '"']) {
            return a.to_owned();
        }
        let mut out = String::from('"');
        let mut backslashes = 0;
        for c in a.chars() {
            if c == '\\' {
                backslashes += 1;
            } else {
                if c == '"' {
                    out.extend(std::iter::repeat_n('\\', backslashes + 1));
                }
                backslashes = 0;
            }
            out.push(c);
        }
        out.extend(std::iter::repeat_n('\\', backslashes));
        out.push('"');
        out
    }

    proptest! {
        #[test]
        fn roundtrips_std_quoting(args in proptest::collection::vec(r#"[a-z\\" \t]{0,8}"#, 0..8)) {
            let line = std::iter::once("prog".to_owned())
                .chain(args.iter().map(|a| quote(a)))
                .collect::<Vec<_>>()
                .join(" ");
            let mut expected = vec!["prog".to_owned()];
            expected.extend(args.iter().cloned());
            prop_assert_eq!(split(&line).args, expected);
        }

        #[test]
        fn never_panics(line in ".{0,200}") {
            let a = split(&line);
            prop_assert!(a.args.len() <= MAX_ARGS);
        }
    }
}
