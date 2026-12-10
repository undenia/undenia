// SPDX-License-Identifier: Apache-2.0

//! Windows configuration.
//!
//! The sensor reads one TOML file (default
//! `%ProgramData%\Undenia\config.toml`). Its sections are those of the core
//! (see `undenia_sensor_core::config`) plus a `[windows]` section described
//! by [`WindowsSection`]. Windows defaults replace the Unix ones (state
//! directory, protected paths) and agent rules matching `.exe` paths are
//! added, because the core's rules match file names with Unix separators.
//!
//! The `[sdk]` section keeps its limits; the SDK endpoint on Windows is a
//! named pipe (`windows.pipe_name`), so `sdk.socket` and `sdk.group` are
//! refused.

use std::path::{Path, PathBuf};

use serde::Deserialize;
use undenia_sensor_core::config::Config;
use undenia_sensor_core::rules::{builtin_rules, AgentRule};

use crate::error::{Result, WinError};

/// Maximum size of the configuration file.
pub const MAX_CONFIG_BYTES: u64 = 1024 * 1024;
/// Default pipe for the SDKs.
pub const DEFAULT_PIPE_NAME: &str = r"\\.\pipe\undenia-sdk";
/// Default ETW session name.
pub const DEFAULT_ETW_SESSION: &str = "Undenia-Sensor";
/// Well-known SID of Authenticated Users.
pub const SID_AUTHENTICATED_USERS: &str = "S-1-5-11";

/// Where the sensor's key is protected.
#[derive(Clone, Copy, Debug, Default, Deserialize, PartialEq, Eq)]
#[serde(rename_all = "lowercase")]
pub enum KeyProtection {
    /// TPM 2.0 when present (Microsoft Platform Crypto Provider), else DPAPI.
    #[default]
    Auto,
    /// TPM 2.0 only: refuse to start without one.
    Tpm,
    /// DPAPI with the machine scope.
    Dpapi,
}

/// `[windows]`
#[derive(Clone, Debug, Deserialize, PartialEq, Eq)]
#[serde(deny_unknown_fields, default)]
pub struct WindowsSection {
    /// ETW real-time session name.
    pub etw_session: String,
    /// Key protection.
    pub key_protection: KeyProtection,
    /// Named pipe for the SDKs.
    pub pipe_name: String,
    /// SIDs allowed to connect to the pipe (SYSTEM and Administrators are
    /// always allowed). Default: Authenticated Users.
    pub pipe_allowed_sids: Vec<String>,
    /// Look for the optional minifilter driver at start and use it when it
    /// is loaded (capture mode `etw+minifilter`); without it the sensor runs
    /// with ETW alone (`etw`), which is the mode of the released installer.
    pub driver: bool,
    /// Refuse to start when the driver is not running. For development with
    /// a test-signed driver only: released installers do not ship it.
    pub driver_required: bool,
    /// Query command line and user of new processes.
    pub process_details: bool,
    /// Open files remembered to attribute writes, deletes and renames.
    pub max_open_files: usize,
    /// A UDP destination is reported once per process in this window.
    pub udp_window_secs: u64,
    /// ETW buffer size in KiB (per buffer).
    pub etw_buffer_kib: u32,
}

impl Default for WindowsSection {
    fn default() -> Self {
        Self {
            etw_session: DEFAULT_ETW_SESSION.into(),
            key_protection: KeyProtection::Auto,
            pipe_name: DEFAULT_PIPE_NAME.into(),
            pipe_allowed_sids: vec![SID_AUTHENTICATED_USERS.into()],
            driver: true,
            driver_required: false,
            process_details: true,
            max_open_files: 65_536,
            udp_window_secs: 60,
            etw_buffer_kib: 256,
        }
    }
}

impl WindowsSection {
    /// Checks bounds and formats.
    pub fn validate(&self) -> Result<()> {
        let bad = |m: String| Err(WinError::Config(m));
        if self.etw_session.is_empty()
            || self.etw_session.len() > 128
            || !self
                .etw_session
                .chars()
                .all(|c| c.is_ascii_alphanumeric() || c == '-' || c == '_')
        {
            return bad("windows.etw_session must be 1-128 chars of [A-Za-z0-9_-]".into());
        }
        let Some(name) = self.pipe_name.strip_prefix(r"\\.\pipe\") else {
            return bad(r"windows.pipe_name must start with \\.\pipe\".into());
        };
        if name.is_empty() || name.len() > 200 || name.contains(['\\', '/']) {
            return bad("windows.pipe_name: invalid pipe name".into());
        }
        if self.pipe_allowed_sids.len() > 64 {
            return bad("windows.pipe_allowed_sids: at most 64 entries".into());
        }
        for s in &self.pipe_allowed_sids {
            if !is_sid_string(s) {
                return bad(format!(
                    "windows.pipe_allowed_sids: {s:?} is not a SID (S-1-…)"
                ));
            }
        }
        if !(1024..=1 << 22).contains(&self.max_open_files) {
            return bad("windows.max_open_files must be between 1024 and 4194304".into());
        }
        if !(1..=3600).contains(&self.udp_window_secs) {
            return bad("windows.udp_window_secs must be between 1 and 3600".into());
        }
        if !(4..=16_384).contains(&self.etw_buffer_kib) {
            return bad("windows.etw_buffer_kib must be between 4 and 16384".into());
        }
        Ok(())
    }
}

/// Whether `s` is a SID in string form (`S-1-5-21-…`).
pub fn is_sid_string(s: &str) -> bool {
    let mut parts = s.split('-');
    if parts.next() != Some("S") || parts.next() != Some("1") {
        return false;
    }
    let rest: Vec<&str> = parts.collect();
    !rest.is_empty()
        && rest.len() <= 16
        && rest
            .iter()
            .all(|p| !p.is_empty() && p.len() <= 12 && p.bytes().all(|b| b.is_ascii_digit()))
}

/// Folders of the machine that the defaults depend on.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Folders {
    /// `%ProgramData%`.
    pub program_data: PathBuf,
    /// `%ProgramFiles%`.
    pub program_files: PathBuf,
}

impl Folders {
    /// Reads the folders from the environment, with the standard fallbacks.
    pub fn from_env() -> Self {
        let get = |k: &str, d: &str| {
            std::env::var_os(k)
                .map(PathBuf::from)
                .filter(|p| p.is_absolute())
                .unwrap_or_else(|| PathBuf::from(d))
        };
        Self {
            program_data: get("ProgramData", r"C:\ProgramData"),
            program_files: get("ProgramFiles", r"C:\Program Files"),
        }
    }

    /// `%ProgramData%\Undenia`.
    pub fn data_dir(&self) -> PathBuf {
        self.program_data.join("Undenia")
    }

    /// `%ProgramFiles%\Undenia`.
    pub fn install_dir(&self) -> PathBuf {
        self.program_files.join("Undenia")
    }

    /// Default configuration file.
    pub fn config_file(&self) -> PathBuf {
        self.data_dir().join("config.toml")
    }
}

/// The complete Windows configuration.
#[derive(Clone, Debug, PartialEq)]
pub struct WinConfig {
    /// Core configuration (validated).
    pub core: Config,
    /// Windows section (validated).
    pub windows: WindowsSection,
    /// SDK limits read from `[sdk]` (the core's own SDK socket is disabled).
    pub sdk_enabled: bool,
}

fn with_sep(p: &Path) -> String {
    let mut s = p.display().to_string();
    if !s.ends_with('\\') {
        s.push('\\');
    }
    s
}

fn variants(name: &str) -> Vec<String> {
    let mut cap = String::new();
    let mut chars = name.chars();
    if let Some(c) = chars.next() {
        cap.extend(c.to_uppercase());
        cap.push_str(chars.as_str());
    }
    let mut v = vec![
        name.to_owned(),
        name.to_lowercase(),
        cap,
        name.to_uppercase(),
    ];
    v.sort();
    v.dedup();
    v
}

/// Agent rules for Windows executables, derived from the core's built-in
/// rules: `claude` becomes `*\claude.exe` (and its common capitalizations,
/// as the core's glob matching is case-sensitive), and argument substrings
/// with `/` get a `\` variant (`@openai\codex`).
pub fn windows_rules() -> Vec<AgentRule> {
    builtin_rules()
        .into_iter()
        .map(|mut r| {
            let mut paths: Vec<String> = Vec::new();
            for n in &r.exe_names {
                for v in variants(n) {
                    paths.push(format!(r"*\{v}.exe"));
                }
            }
            if r.exe_names.iter().any(|n| n.starts_with("python")) {
                for extra in ["py", "pythonw"] {
                    for v in variants(extra) {
                        paths.push(format!(r"*\{v}.exe"));
                    }
                }
            }
            paths.sort();
            paths.dedup();
            // npm package paths use backslashes on Windows.
            let extra: Vec<String> = r
                .argv_contains
                .iter()
                .filter(|a| a.contains('/'))
                .map(|a| a.replace('/', "\\"))
                .collect();
            r.argv_contains.extend(extra);
            paths.truncate(undenia_sensor_core::rules::MAX_PATTERNS);
            r.exe_names.clear();
            r.exe_paths = paths;
            r
        })
        .collect()
}

/// Parses the configuration text with Windows defaults.
pub fn parse(text: &str, folders: &Folders) -> Result<WinConfig> {
    let mut table: toml::Table = text
        .parse()
        .map_err(|e: toml::de::Error| WinError::Config(e.to_string()))?;

    let windows: WindowsSection = match table.remove("windows") {
        Some(v) => v
            .try_into()
            .map_err(|e: toml::de::Error| WinError::Config(format!("[windows]: {e}")))?,
        None => WindowsSection::default(),
    };
    windows.validate()?;

    let data = folders.data_dir();
    let state_dir = data.join("state");

    // [sensor]: Windows state directory unless set.
    let sensor = entry_table(&mut table, "sensor")?;
    sensor
        .entry("state_dir")
        .or_insert_with(|| toml::Value::String(state_dir.display().to_string()));

    // [sdk]: the pipe replaces the socket.
    let sdk = entry_table(&mut table, "sdk")?;
    for k in ["socket", "group", "allowed_uids"] {
        if sdk.contains_key(k) {
            return Err(WinError::Config(format!(
                "sdk.{k} is not used on Windows: see windows.pipe_name and windows.pipe_allowed_sids"
            )));
        }
    }
    let sdk_enabled = match sdk.get("enabled") {
        Some(toml::Value::Boolean(b)) => *b,
        Some(_) => return Err(WinError::Config("sdk.enabled must be a boolean".into())),
        None => true,
    };
    sdk.insert("enabled".into(), toml::Value::Boolean(false));

    // [capture]: Windows protected paths unless set.
    let capture = entry_table(&mut table, "capture")?;
    capture.entry("protected_paths").or_insert_with(|| {
        toml::Value::Array(vec![
            toml::Value::String(with_sep(&data)),
            toml::Value::String(with_sep(&folders.install_dir())),
        ])
    });
    capture
        .entry("exclude_path_prefixes")
        .or_insert_with(|| toml::Value::Array(Vec::new()));

    let mut core: Config = toml::Value::Table(table)
        .try_into()
        .map_err(|e: toml::de::Error| WinError::Config(e.to_string()))?;
    // Validate with the pipe settings in place of the socket: the core only
    // checks the limits when the SDK is enabled.
    core.sdk.enabled = sdk_enabled;
    core.sdk.socket = state_dir.join("sdk.sock");
    if core.agents.builtin_rules {
        let room = undenia_sensor_core::rules::MAX_RULES.saturating_sub(core.agents.rules.len());
        core.agents
            .rules
            .extend(windows_rules().into_iter().take(room));
    }
    validate_core(&core)?;
    core.sdk.enabled = false;
    Ok(WinConfig {
        core,
        windows,
        sdk_enabled,
    })
}

#[cfg(windows)]
fn validate_core(c: &Config) -> Result<()> {
    Ok(c.validate()?)
}

/// Off Windows (tests), Windows paths are not absolute for `std::path`: check
/// the configuration with the paths replaced by Unix ones.
#[cfg(not(windows))]
fn validate_core(c: &Config) -> Result<()> {
    let mut c = c.clone();
    c.sensor.state_dir = PathBuf::from("/state");
    c.sdk.socket = PathBuf::from("/state/sdk.sock");
    if c.upload.dir.is_some() {
        c.upload.dir = Some(PathBuf::from("/upload"));
    }
    Ok(c.validate()?)
}

fn entry_table<'a>(t: &'a mut toml::Table, key: &str) -> Result<&'a mut toml::Table> {
    match t
        .entry(key)
        .or_insert_with(|| toml::Value::Table(toml::Table::new()))
    {
        toml::Value::Table(x) => Ok(x),
        _ => Err(WinError::Config(format!("[{key}] must be a table"))),
    }
}

/// Reads and parses the configuration file.
pub fn load(path: &Path, folders: &Folders) -> Result<WinConfig> {
    use std::io::Read;
    let f = std::fs::File::open(path)
        .map_err(|e| WinError::io(format!("opening {}", path.display()), e))?;
    let mut text = String::new();
    f.take(MAX_CONFIG_BYTES + 1)
        .read_to_string(&mut text)
        .map_err(|e| WinError::io(format!("reading {}", path.display()), e))?;
    if text.len() as u64 > MAX_CONFIG_BYTES {
        return Err(WinError::Config("configuration file too large".into()));
    }
    parse(&text, folders)
}

#[cfg(test)]
mod tests {
    use super::*;
    use undenia_sensor_core::model::ExecInfo;

    fn folders() -> Folders {
        Folders {
            program_data: PathBuf::from(r"C:\ProgramData"),
            program_files: PathBuf::from(r"C:\Program Files"),
        }
    }

    const MIN: &str = "[upload]\nmode = \"none\"\n";

    #[test]
    fn windows_defaults() {
        let c = parse(MIN, &folders()).unwrap();
        assert_eq!(
            c.core.sensor.state_dir,
            PathBuf::from(r"C:\ProgramData")
                .join("Undenia")
                .join("state")
        );
        assert!(c.sdk_enabled);
        assert!(!c.core.sdk.enabled);
        assert_eq!(c.windows, WindowsSection::default());
        assert!(c.core.capture.protected_paths[0].ends_with("Undenia\\"));
        assert!(c.core.capture.exclude_path_prefixes.is_empty());
        assert!(c
            .core
            .agents
            .rules
            .iter()
            .any(|r| r.exe_paths.contains(&r"*\claude.exe".to_owned())));
    }

    #[test]
    fn windows_rules_match_exe_paths() {
        let rs = undenia_sensor_core::rules::RuleSet::new(windows_rules()).unwrap();
        let exec = |path: &str, argv: &[&str]| ExecInfo {
            pid: 1,
            ppid: None,
            uid: 0,
            path: path.into(),
            argv: argv.iter().map(|s| (*s).into()).collect(),
            argv_truncated: false,
            cwd: None,
            cgroup: None,
            preexisting: false,
        };
        assert!(rs
            .find(&exec(r"C:\Users\a\.local\bin\claude.exe", &["claude"]))
            .is_some());
        assert!(rs.find(&exec(r"C:\x\Claude.exe", &[])).is_some());
        assert!(rs
            .find(&exec(
                r"C:\Program Files\nodejs\node.exe",
                &["node", r"C:\npm\node_modules\@openai\codex\bin\codex.js"]
            ))
            .is_some());
        assert!(rs
            .find(&exec(
                r"C:\Program Files\nodejs\node.exe",
                &["node", "@openai/codex"]
            ))
            .is_some());
        assert!(rs
            .find(&exec(
                r"C:\Python312\python.exe",
                &["python", "-m", "aider"]
            ))
            .is_some());
        assert!(rs
            .find(&exec(r"C:\Windows\py.exe", &["py", "crewai"]))
            .is_some());
        assert!(rs.find(&exec(r"C:\Windows\notepad.exe", &[])).is_none());
    }

    #[test]
    fn windows_section() {
        let c = parse(
            &format!(
                "{MIN}[windows]\nkey_protection = \"tpm\"\npipe_name = '\\\\.\\pipe\\x'\npipe_allowed_sids = [\"S-1-5-32-545\"]\ndriver_required = true\n"
            ),
            &folders(),
        )
        .unwrap();
        assert_eq!(c.windows.key_protection, KeyProtection::Tpm);
        assert_eq!(c.windows.pipe_name, r"\\.\pipe\x");
        assert!(c.windows.driver_required);
    }

    #[test]
    fn refusals() {
        for bad in [
            "[windows]\nunknown = 1\n",
            "[windows]\npipe_name = 'x'\n",
            "[windows]\npipe_name = '\\\\.\\pipe\\a\\b'\n",
            "[windows]\npipe_allowed_sids = ['BU']\n",
            "[windows]\npipe_allowed_sids = ['S-1-']\n",
            "[windows]\netw_session = 'a b'\n",
            "[windows]\nmax_open_files = 1\n",
            "[windows]\nudp_window_secs = 0\n",
            "[windows]\netw_buffer_kib = 1\n",
            "[windows]\nkey_protection = 'none'\n",
            "[sdk]\nsocket = '/x'\n",
            "[sdk]\ngroup = 'x'\n",
            "[sdk]\nenabled = 1\n",
            "[sdk]\nmax_connections = 0\n",
            "sensor = 1\n",
            "[upload]\nmode = \"platform\"\n",
            "not toml",
        ] {
            assert!(
                parse(&format!("{MIN}{bad}"), &folders()).is_err()
                    || parse(bad, &folders()).is_err(),
                "{bad}"
            );
        }
    }

    #[test]
    fn user_overrides_and_rules() {
        let text = format!(
            "{MIN}[sdk]\nenabled = false\n[capture]\nprotected_paths = ['D:\\Undenia\\']\n[agents]\nbuiltin_rules = false\n[[agents.rules]]\nid = 'mine'\nexe_paths = ['*\\bot.exe']\n"
        );
        let c = parse(&text, &folders()).unwrap();
        assert!(!c.sdk_enabled);
        assert_eq!(c.core.capture.protected_paths, [r"D:\Undenia\"]);
        assert_eq!(c.core.agents.rules.len(), 1);
    }

    #[test]
    fn sid_strings() {
        assert!(is_sid_string("S-1-5-11"));
        assert!(is_sid_string(
            "S-1-5-21-3623811015-3361044348-30300820-1013"
        ));
        assert!(!is_sid_string("S-1"));
        assert!(!is_sid_string("S-2-5"));
        assert!(!is_sid_string("S-1-5-x"));
        assert!(!is_sid_string("AU"));
    }

    #[test]
    fn folders_paths() {
        let f = folders();
        assert!(f.config_file().ends_with("config.toml"));
        let _ = Folders::from_env();
    }
}
