// SPDX-License-Identifier: Apache-2.0

//! Gateway tokens kept in a file, for long-running MCP clients.
//!
//! A gateway token expires (at most `auth.max_token_ttl_secs`). A client that
//! runs for days cannot keep the token it was started with, so a rotation job
//! on a trusted host (the one that holds the token key) writes a fresh token
//! to a file with `undenia-gateway token --out <file>`, and the client side
//! reads that file again whenever it needs the token:
//!
//! - `undenia-gateway mcp-stdio --token-file <file>` reads it before every
//!   call it reports to the gateway;
//! - `undenia-gateway mcp-headers --token-file <file>` prints the
//!   `Authorization` header as JSON, for clients that run a headers helper
//!   at each connection (Claude Code `headersHelper`, Codex
//!   `http_headers_helper`).
//!
//! The token never appears in a command line, a URL or a client
//! configuration file.

use std::path::{Path, PathBuf};

use base64::engine::general_purpose::URL_SAFE_NO_PAD;
use base64::Engine;

use crate::secret::Secret;
use crate::token::{MAX_TOKEN_BYTES, PREFIX};

/// Why a token could not be read.
#[derive(Debug, thiserror::Error, PartialEq, Eq)]
pub enum TokenFileError {
    /// The environment variable is not set.
    #[error("environment variable {0} is not set")]
    MissingEnv(String),
    /// The file cannot be read.
    #[error("cannot read the token file {0}")]
    Unreadable(String),
    /// The file does not hold a gateway token.
    #[error("the token file {0} does not hold a gateway token")]
    Malformed(String),
    /// The token has expired.
    #[error("the gateway token in {path} expired at {exp} (Unix time)")]
    Expired {
        /// File path.
        path: String,
        /// Expiry, Unix seconds.
        exp: u64,
    },
    /// The file cannot be written.
    #[error("cannot write the token file {0}: {1}")]
    Write(String, String),
}

/// Where the stdio wrapper gets the agent's gateway token.
#[derive(Clone, Debug)]
pub enum TokenSource {
    /// A fixed value, read once at start (from an environment variable).
    Value(Secret),
    /// A file read again at each use, so that a rotated token is picked up
    /// without restarting the client.
    File(PathBuf),
}

impl TokenSource {
    /// The current token.
    pub fn load(&self) -> Result<Secret, TokenFileError> {
        match self {
            Self::Value(s) => Ok(s.clone()),
            Self::File(p) => read_token_file(p),
        }
    }
}

/// Reads a token file: one gateway token, surrounding whitespace ignored.
pub fn read_token_file(path: &Path) -> Result<Secret, TokenFileError> {
    let shown = path.display().to_string();
    let meta = std::fs::metadata(path).map_err(|_| TokenFileError::Unreadable(shown.clone()))?;
    if meta.len() > (MAX_TOKEN_BYTES as u64) + 64 {
        return Err(TokenFileError::Malformed(shown));
    }
    let raw = zeroize::Zeroizing::new(
        std::fs::read_to_string(path).map_err(|_| TokenFileError::Unreadable(shown.clone()))?,
    );
    let t = raw.trim();
    if t.is_empty()
        || t.len() > MAX_TOKEN_BYTES
        || !t.starts_with(&format!("{PREFIX}."))
        || t.bytes().any(|b| !b.is_ascii_graphic())
    {
        return Err(TokenFileError::Malformed(shown));
    }
    Ok(Secret::new(t))
}

/// Expiry (`exp`, Unix seconds) read from a token's claims, without checking
/// its signature: only the gateway can do that. Used to fail early, with a
/// clear message, when the rotation job has stopped.
pub fn token_expiry(token: &str) -> Option<u64> {
    let mut parts = token.split('.');
    if parts.next()? != PREFIX {
        return None;
    }
    let claims = URL_SAFE_NO_PAD.decode(parts.next()?).ok()?;
    let v: serde_json::Value = serde_json::from_slice(&claims).ok()?;
    v.get("exp")?.as_u64()
}

/// Reads a token file and refuses an expired token.
pub fn read_fresh_token_file(path: &Path, now: u64) -> Result<Secret, TokenFileError> {
    let t = read_token_file(path)?;
    match token_expiry(t.expose()) {
        Some(exp) if exp > now => Ok(t),
        Some(exp) => Err(TokenFileError::Expired {
            path: path.display().to_string(),
            exp,
        }),
        None => Err(TokenFileError::Malformed(path.display().to_string())),
    }
}

/// `{"Authorization":"Bearer <token>"}`: the output expected from a headers
/// helper by Claude Code (`headersHelper`) and Codex (`http_headers_helper`).
pub fn authorization_header_json(token: &Secret) -> String {
    serde_json::json!({ "Authorization": format!("Bearer {}", token.expose()) }).to_string()
}

/// Writes a token file atomically (temporary file in the same directory, then
/// rename), readable by its owner only on Unix, so that a reader never sees a
/// partial token.
pub fn write_token_file(path: &Path, token: &str) -> Result<(), TokenFileError> {
    let shown = path.display().to_string();
    let err = |e: std::io::Error| TokenFileError::Write(shown.clone(), e.to_string());
    let dir = match path.parent() {
        Some(d) if !d.as_os_str().is_empty() => d.to_path_buf(),
        _ => PathBuf::from("."),
    };
    let name = path
        .file_name()
        .ok_or_else(|| TokenFileError::Write(shown.clone(), "not a file path".into()))?;
    let suffix = crate::secret::random_bytes::<6>()
        .map(|b| URL_SAFE_NO_PAD.encode(b))
        .map_err(err)?;
    let tmp = dir.join(format!(".{}.{suffix}.tmp", name.to_string_lossy()));
    let mut opts = std::fs::OpenOptions::new();
    opts.write(true).create_new(true);
    #[cfg(unix)]
    {
        use std::os::unix::fs::OpenOptionsExt;
        opts.mode(0o600);
    }
    let res = (|| {
        use std::io::Write;
        let mut f = opts.open(&tmp)?;
        f.write_all(token.as_bytes())?;
        f.write_all(b"\n")?;
        f.sync_all()?;
        std::fs::rename(&tmp, path)
    })();
    if res.is_err() {
        let _ = std::fs::remove_file(&tmp);
    }
    res.map_err(err)
}

/// How `undenia-gateway token` prints a new token.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum TokenFormat {
    /// The token alone.
    Raw,
    /// `NAME=<token>`, for an environment file (`--env-file`, systemd
    /// `EnvironmentFile=`, `.env`).
    Env,
    /// `{"Authorization":"Bearer <token>"}`.
    HeaderJson,
}

/// Formats a token for output.
pub fn format_token(token: &str, format: TokenFormat, env_name: &str) -> String {
    match format {
        TokenFormat::Raw => token.to_owned(),
        TokenFormat::Env => format!("{env_name}={token}"),
        TokenFormat::HeaderJson => authorization_header_json(&Secret::new(token)),
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::token::TokenAuthority;

    fn token(ttl: u64, now: u64) -> String {
        let key = zeroize::Zeroizing::new([7u8; 32]);
        TokenAuthority::new(key, None, 86_400)
            .issue("agent-1", "Agent", ttl, now)
            .unwrap()
    }

    #[test]
    fn round_trip_and_expiry() {
        let dir = tempfile::tempdir().unwrap();
        let p = dir.path().join("token");
        let t = token(600, 1_000);
        write_token_file(&p, &t).unwrap();
        assert_eq!(read_token_file(&p).unwrap().expose(), t);
        assert_eq!(token_expiry(&t), Some(1_600));
        assert!(read_fresh_token_file(&p, 1_599).is_ok());
        assert_eq!(
            read_fresh_token_file(&p, 1_600).unwrap_err(),
            TokenFileError::Expired {
                path: p.display().to_string(),
                exp: 1_600
            }
        );
        #[cfg(unix)]
        {
            use std::os::unix::fs::PermissionsExt;
            let mode = std::fs::metadata(&p).unwrap().permissions().mode();
            assert_eq!(mode & 0o777, 0o600);
        }
        // Rewriting replaces the token atomically; no temporary file is left.
        let t2 = token(600, 2_000);
        write_token_file(&p, &t2).unwrap();
        assert_eq!(read_token_file(&p).unwrap().expose(), t2);
        assert_eq!(std::fs::read_dir(dir.path()).unwrap().count(), 1);
    }

    #[test]
    fn source_reads_the_file_again() {
        let dir = tempfile::tempdir().unwrap();
        let p = dir.path().join("token");
        let src = TokenSource::File(p.clone());
        assert!(matches!(src.load(), Err(TokenFileError::Unreadable(_))));
        let t1 = token(600, 1_000);
        write_token_file(&p, &t1).unwrap();
        assert_eq!(src.load().unwrap().expose(), t1);
        let t2 = token(600, 1_100);
        write_token_file(&p, &t2).unwrap();
        assert_eq!(src.load().unwrap().expose(), t2);
        let v = TokenSource::Value(Secret::new("x"));
        assert_eq!(v.load().unwrap().expose(), "x");
    }

    #[test]
    fn malformed_files_are_refused() {
        let dir = tempfile::tempdir().unwrap();
        let p = dir.path().join("token");
        for bad in [
            "",
            "   \n",
            "not-a-token",
            "ugw1.a b.c",
            &"ugw1.".repeat(1000),
        ] {
            std::fs::write(&p, bad).unwrap();
            assert!(
                matches!(read_token_file(&p), Err(TokenFileError::Malformed(_))),
                "{bad:?}"
            );
        }
        std::fs::write(&p, "ugw1.!!!.x").unwrap();
        assert!(matches!(
            read_fresh_token_file(&p, 0),
            Err(TokenFileError::Malformed(_))
        ));
        assert_eq!(token_expiry("other.e30.x"), None);
        assert_eq!(token_expiry("ugw1"), None);
    }

    #[test]
    fn formats() {
        let t = "ugw1.abc.def";
        assert_eq!(format_token(t, TokenFormat::Raw, "X"), t);
        assert_eq!(
            format_token(t, TokenFormat::Env, "UNDENIA_GATEWAY_TOKEN"),
            "UNDENIA_GATEWAY_TOKEN=ugw1.abc.def"
        );
        let h: serde_json::Value =
            serde_json::from_str(&format_token(t, TokenFormat::HeaderJson, "X")).unwrap();
        assert_eq!(h["Authorization"], "Bearer ugw1.abc.def");
    }

    #[test]
    fn write_errors_are_reported() {
        let dir = tempfile::tempdir().unwrap();
        let p = dir.path().join("missing-dir").join("token");
        assert!(matches!(
            write_token_file(&p, "ugw1.a.b"),
            Err(TokenFileError::Write(..))
        ));
        assert!(matches!(
            write_token_file(Path::new("/"), "ugw1.a.b"),
            Err(TokenFileError::Write(..))
        ));
    }
}
