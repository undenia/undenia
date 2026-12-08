// SPDX-License-Identifier: Apache-2.0

//! Translation of kernel (NT) paths to the Win32 form users know.
//!
//! ETW kernel providers and the minifilter report paths in the NT namespace
//! (`\Device\HarddiskVolume3\Users\me\file.txt`). Events are easier to read
//! and to match against configured prefixes in their Win32 form
//! (`C:\Users\me\file.txt`). The [`DeviceMap`] is built on Windows from
//! `QueryDosDeviceW` for every drive letter; the translation itself is pure
//! and tested here.

/// Maximum length (in bytes) of a path kept in an event. Longer paths are cut
/// at a character boundary (SPEC §3 allows truncation of `data` strings).
pub const MAX_PATH_BYTES: usize = 32 * 1024;

/// Mapping from NT device names to drive letters.
#[derive(Clone, Debug, Default, PartialEq, Eq)]
pub struct DeviceMap {
    /// `(device, drive)` pairs, e.g. `("\Device\HarddiskVolume3", "C:")`.
    /// Longest device names first so that `...Volume10` wins over `...Volume1`.
    entries: Vec<(String, String)>,
    /// `%SystemRoot%` (for `\SystemRoot\` paths), e.g. `C:\Windows`.
    system_root: Option<String>,
}

impl DeviceMap {
    /// Builds a map from `(device, drive)` pairs.
    pub fn new(entries: impl IntoIterator<Item = (String, String)>) -> Self {
        let mut entries: Vec<(String, String)> = entries
            .into_iter()
            .filter(|(d, l)| !d.is_empty() && !l.is_empty())
            .map(|(d, l)| (d.trim_end_matches('\\').to_owned(), l))
            .collect();
        entries.sort_by(|a, b| b.0.len().cmp(&a.0.len()).then_with(|| a.0.cmp(&b.0)));
        entries.dedup_by(|a, b| a.0.eq_ignore_ascii_case(&b.0));
        Self {
            entries,
            system_root: None,
        }
    }

    /// Sets `%SystemRoot%`.
    pub fn with_system_root(mut self, root: impl Into<String>) -> Self {
        let r: String = root.into();
        self.system_root = (!r.is_empty()).then(|| r.trim_end_matches('\\').to_owned());
        self
    }

    /// Number of known devices.
    pub fn len(&self) -> usize {
        self.entries.len()
    }

    /// Whether the map is empty.
    pub fn is_empty(&self) -> bool {
        self.entries.is_empty()
    }

    /// Converts a Win32 path to its NT device form (used to configure the
    /// minifilter). Returns `None` when the drive is unknown.
    pub fn to_device(&self, win32: &str) -> Option<String> {
        let (drive, rest) = split_drive(win32)?;
        self.entries
            .iter()
            .find(|(_, l)| l.eq_ignore_ascii_case(drive))
            .map(|(d, _)| format!("{d}{rest}"))
    }

    /// Converts a kernel path to Win32 form. Unknown devices are kept as they
    /// are (named pipes, consoles, mailslots…).
    pub fn to_win32(&self, path: &str) -> String {
        for unc in [r"\??\UNC\", r"\\?\UNC\"] {
            if let Some(rest) = strip_prefix_ci(path, unc) {
                return bound(format!(r"\\{rest}"));
            }
        }
        let p = strip_prefixes(path);
        if let Some(rest) = strip_prefix_ci(p, r"\Device\Mup\") {
            return bound(format!(r"\\{rest}"));
        }
        if let Some(rest) = strip_prefix_ci(p, r"\Device\LanmanRedirector\") {
            // `\Device\LanmanRedirector\;Z:0000…\server\share\…`
            let rest = match rest.strip_prefix(';') {
                Some(r) => r.split_once('\\').map_or("", |(_, after)| after),
                None => rest,
            };
            return bound(format!(r"\\{rest}"));
        }
        if let (Some(root), Some(rest)) = (&self.system_root, strip_prefix_ci(p, r"\SystemRoot")) {
            if rest.is_empty() || rest.starts_with('\\') {
                return bound(format!("{root}{rest}"));
            }
        }
        for (dev, letter) in &self.entries {
            if let Some(rest) = strip_prefix_ci(p, dev) {
                if rest.is_empty() {
                    return bound(format!("{letter}\\"));
                }
                if rest.starts_with('\\') {
                    return bound(format!("{letter}{rest}"));
                }
            }
        }
        bound(p.to_owned())
    }
}

/// Removes the `\??\`, `\\?\` and `\\.\` Win32 namespace prefixes in front
/// of a drive letter.
fn strip_prefixes(p: &str) -> &str {
    for pre in [r"\??\", r"\\?\", r"\\.\"] {
        if let Some(r) = p.strip_prefix(pre) {
            if split_drive(r).is_some() {
                return r;
            }
        }
    }
    p
}

/// Splits `C:\x` into `("C:", "\x")`.
fn split_drive(p: &str) -> Option<(&str, &str)> {
    let b = p.as_bytes();
    if b.len() >= 2 && b[0].is_ascii_alphabetic() && b[1] == b':' {
        Some((&p[..2], &p[2..]))
    } else {
        None
    }
}

/// ASCII case-insensitive prefix removal (Windows paths are case-insensitive;
/// device names are ASCII).
pub fn strip_prefix_ci<'a>(s: &'a str, prefix: &str) -> Option<&'a str> {
    if s.len() >= prefix.len()
        && s.is_char_boundary(prefix.len())
        && s[..prefix.len()].eq_ignore_ascii_case(prefix)
    {
        Some(&s[prefix.len()..])
    } else {
        None
    }
}

/// Whether `path` is under `prefix`, ignoring ASCII case.
pub fn starts_with_ci(path: &str, prefix: &str) -> bool {
    strip_prefix_ci(path, prefix).is_some()
}

/// File name part of a Windows or Unix path.
pub fn file_name(path: &str) -> &str {
    path.rsplit(['\\', '/']).next().unwrap_or(path)
}

/// Cuts a string to [`MAX_PATH_BYTES`] at a character boundary.
pub fn bound(mut s: String) -> String {
    if s.len() > MAX_PATH_BYTES {
        let mut cut = MAX_PATH_BYTES;
        while !s.is_char_boundary(cut) {
            cut -= 1;
        }
        s.truncate(cut);
    }
    s
}

#[cfg(test)]
mod tests {
    use super::*;
    use proptest::prelude::*;

    fn map() -> DeviceMap {
        DeviceMap::new([
            (r"\Device\HarddiskVolume1".into(), "D:".into()),
            (r"\Device\HarddiskVolume10".into(), "E:".into()),
            (r"\Device\HarddiskVolume3\".into(), "C:".into()),
        ])
        .with_system_root(r"C:\Windows")
    }

    #[test]
    fn translates_volumes() {
        let m = map();
        assert_eq!(
            m.to_win32(r"\Device\HarddiskVolume3\Users\a\x.txt"),
            r"C:\Users\a\x.txt"
        );
        assert_eq!(m.to_win32(r"\device\harddiskvolume3\x"), r"C:\x");
        assert_eq!(m.to_win32(r"\Device\HarddiskVolume10\y"), r"E:\y");
        assert_eq!(m.to_win32(r"\Device\HarddiskVolume1\y"), r"D:\y");
        assert_eq!(m.to_win32(r"\Device\HarddiskVolume3"), r"C:\");
        // Not a path boundary: left alone.
        assert_eq!(
            m.to_win32(r"\Device\HarddiskVolume100\z"),
            r"\Device\HarddiskVolume100\z"
        );
    }

    #[test]
    fn translates_special_prefixes() {
        let m = map();
        assert_eq!(m.to_win32(r"\??\C:\x"), r"C:\x");
        assert_eq!(m.to_win32(r"\\?\C:\x"), r"C:\x");
        assert_eq!(
            m.to_win32(r"\SystemRoot\System32\a.dll"),
            r"C:\Windows\System32\a.dll"
        );
        assert_eq!(m.to_win32(r"\SystemRootX\a"), r"\SystemRootX\a");
        assert_eq!(m.to_win32(r"\Device\Mup\srv\share\f"), r"\\srv\share\f");
        assert_eq!(
            m.to_win32(r"\Device\LanmanRedirector\;Z:000000000001a2b3\srv\share\f"),
            r"\\srv\share\f"
        );
        assert_eq!(m.to_win32(r"\Device\NamedPipe\x"), r"\Device\NamedPipe\x");
        assert_eq!(m.to_win32(r"\??\UNC\srv\share\f"), r"\\srv\share\f");
    }

    #[test]
    fn reverse_translation() {
        let m = map();
        assert_eq!(
            m.to_device(r"C:\ProgramData\Undenia\"),
            Some(r"\Device\HarddiskVolume3\ProgramData\Undenia\".into())
        );
        assert_eq!(
            m.to_device(r"c:\x"),
            Some(r"\Device\HarddiskVolume3\x".into())
        );
        assert_eq!(m.to_device(r"Q:\x"), None);
        assert_eq!(m.to_device(r"relative"), None);
    }

    #[test]
    fn helpers() {
        assert_eq!(file_name(r"C:\a\b\claude.exe"), "claude.exe");
        assert_eq!(file_name("/usr/bin/x"), "x");
        assert_eq!(file_name("x"), "x");
        assert!(starts_with_ci(
            r"C:\PROGRAMDATA\undenia\k",
            r"c:\ProgramData\Undenia\"
        ));
        assert!(!starts_with_ci("é", "e"));
        let long = "é".repeat(MAX_PATH_BYTES);
        assert!(bound(long).len() <= MAX_PATH_BYTES);
    }

    proptest! {
        #[test]
        fn never_panics_and_bounded(s in ".{0,300}") {
            let m = map();
            let out = m.to_win32(&s);
            prop_assert!(out.len() <= MAX_PATH_BYTES);
            let _ = m.to_device(&s);
        }

        #[test]
        fn roundtrip(rest in r"(\\[A-Za-z0-9 ._-]{1,12}){0,6}") {
            let m = map();
            let dev = m.to_device(&format!("C:{rest}")).unwrap();
            let back = m.to_win32(&dev);
            let expected = if rest.is_empty() { r"C:\".to_owned() } else { format!("C:{rest}") };
            prop_assert_eq!(back, expected);
        }
    }
}
