// SPDX-License-Identifier: Apache-2.0

//! Administration requests: the messages of the control pipe and the command
//! line of `enroll`.
//!
//! The signing key can only be read by SYSTEM ([`crate::security`]), so an
//! administrator's console cannot sign the enrolment proof itself. The
//! `enroll` and `pubkey` commands ask the running service instead, over a
//! named pipe reserved to SYSTEM and Administrators
//! ([`crate::security::SDDL_CONTROL_PIPE`]). The enrolment token crosses that
//! pipe in memory: it is never written to disk, logged or put on a command
//! line. The Windows side is in `windows/control.rs`.

use std::path::PathBuf;

use serde::{Deserialize, Serialize};
use undenia_sensor_core::enroll::{EnrollApi, MAX_TOKEN_BYTES};
use zeroize::Zeroizing;

use crate::error::{Result, WinError};

/// Name of the control pipe.
pub const CONTROL_PIPE_NAME: &str = r"\\.\pipe\undenia-control";
/// Longest request line.
pub const MAX_REQUEST_BYTES: usize = 16 * 1024;
/// Longest response line.
pub const MAX_RESPONSE_BYTES: usize = 16 * 1024;
/// Usage of the `enroll` command.
pub const ENROLL_USAGE: &str = "usage: undenia-sensor.exe enroll --url URL --token-file PATH|- [--ca-file PEM] [--api platform|community] [--force | --if-needed]";

/// Enrolment request format of the service.
#[derive(Clone, Copy, Debug, Default, Deserialize, Serialize, PartialEq, Eq)]
#[serde(rename_all = "lowercase")]
pub enum Api {
    /// The Undenia platform.
    #[default]
    Platform,
    /// The self-hosted community server.
    Community,
}

impl From<Api> for EnrollApi {
    fn from(a: Api) -> Self {
        match a {
            Api::Platform => EnrollApi::Platform,
            Api::Community => EnrollApi::Community,
        }
    }
}

/// A request to the service (one JSON line).
#[derive(Deserialize, Serialize)]
#[serde(tag = "op", rename_all = "lowercase", deny_unknown_fields)]
pub enum Request {
    /// Sensor id and public key.
    Identity,
    /// Obtain the client certificate.
    Enroll(EnrollParams),
}

/// Parameters of [`Request::Enroll`].
#[derive(Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
pub struct EnrollParams {
    /// Service base URL.
    pub url: String,
    /// Single-use token.
    pub token: String,
    /// Request format.
    #[serde(default)]
    pub api: Api,
    /// CA bundle that signs the service certificate (absolute path).
    #[serde(default)]
    pub ca_file: Option<PathBuf>,
    /// Replace an existing client key and certificate.
    #[serde(default)]
    pub force: bool,
    /// Succeed at once when a client key and certificate already exist.
    #[serde(default)]
    pub if_needed: bool,
}

impl Drop for EnrollParams {
    fn drop(&mut self) {
        zeroize::Zeroize::zeroize(&mut self.token);
    }
}

impl std::fmt::Debug for EnrollParams {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("EnrollParams")
            .field("url", &self.url)
            .field("api", &self.api)
            .field("force", &self.force)
            .field("if_needed", &self.if_needed)
            .finish_non_exhaustive()
    }
}

impl std::fmt::Debug for Request {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        match self {
            Request::Identity => f.write_str("Identity"),
            Request::Enroll(p) => p.fmt(f),
        }
    }
}

/// The service's answer (one JSON line).
#[derive(Clone, Debug, Default, Deserialize, Serialize, PartialEq, Eq)]
pub struct Response {
    /// Whether the request succeeded.
    pub ok: bool,
    /// Why it failed.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub error: Option<String>,
    /// Sensor id.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub sensor: Option<String>,
    /// Public key of the checkpoint signing key.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub public_key: Option<String>,
    /// Client private key written by the enrolment.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub key_file: Option<PathBuf>,
    /// Client certificate written by the enrolment.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub cert_file: Option<PathBuf>,
    /// CA to pin for ingestion, when the service returned it.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub ca_file: Option<PathBuf>,
}

impl Response {
    /// A failure.
    pub fn failed(error: impl ToString) -> Self {
        Self {
            error: Some(error.to_string()),
            ..Self::default()
        }
    }
}

/// Parses and checks a request line. Errors never quote the request: it may
/// hold a token.
pub fn parse_request(line: &[u8]) -> Result<Request> {
    let bad = |m: &str| Err(WinError::Service(m.into()));
    if line.len() > MAX_REQUEST_BYTES {
        return bad("control request too large");
    }
    let Ok(req) = serde_json::from_slice::<Request>(line) else {
        return bad("invalid control request");
    };
    if let Request::Enroll(p) = &req {
        if p.token.is_empty()
            || p.token.len() > MAX_TOKEN_BYTES
            || p.token.chars().any(char::is_control)
        {
            return bad("invalid enrolment token");
        }
        if p.force && p.if_needed {
            return bad("force and if_needed exclude each other");
        }
    }
    Ok(req)
}

/// Encodes a request as one line, wiped on drop.
pub fn encode_request(req: &Request) -> Result<Zeroizing<Vec<u8>>> {
    let mut v = Zeroizing::new(
        serde_json::to_vec(req).map_err(|_| WinError::Service("encoding the request".into()))?,
    );
    v.push(b'\n');
    Ok(v)
}

/// Command line of `enroll`.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct EnrollArgs {
    /// Service base URL.
    pub url: String,
    /// File holding the token, or `-` for standard input.
    pub token_file: PathBuf,
    /// CA bundle.
    pub ca_file: Option<PathBuf>,
    /// Request format.
    pub api: Api,
    /// Replace an existing key and certificate.
    pub force: bool,
    /// Do nothing when already enrolled.
    pub if_needed: bool,
}

/// Parses the arguments after `enroll`.
pub fn parse_enroll_args(args: &[String]) -> Result<EnrollArgs> {
    let usage = || WinError::Config(ENROLL_USAGE.into());
    let (mut url, mut token_file, mut ca_file, mut api) = (None, None, None, None);
    let (mut force, mut if_needed) = (false, false);
    let mut it = args.iter();
    while let Some(a) = it.next() {
        match a.as_str() {
            "--force" if !force => force = true,
            "--if-needed" if !if_needed => if_needed = true,
            "--url" | "--token-file" | "--ca-file" | "--api" => {
                let v = it.next().ok_or_else(usage)?;
                let slot = match a.as_str() {
                    "--url" => &mut url,
                    "--token-file" => &mut token_file,
                    "--ca-file" => &mut ca_file,
                    _ => &mut api,
                };
                if slot.replace(v.clone()).is_some() {
                    return Err(usage());
                }
            }
            _ => return Err(usage()),
        }
    }
    if force && if_needed {
        return Err(usage());
    }
    Ok(EnrollArgs {
        url: url.ok_or_else(usage)?,
        token_file: token_file.ok_or_else(usage)?.into(),
        ca_file: ca_file.map(PathBuf::from),
        api: match api.as_deref() {
            None | Some("platform") => Api::Platform,
            Some("community") => Api::Community,
            Some(_) => return Err(usage()),
        },
        force,
        if_needed,
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    fn args(s: &str) -> Vec<String> {
        s.split_whitespace().map(str::to_owned).collect()
    }

    #[test]
    fn enroll_arguments() {
        let a = parse_enroll_args(&args("--url https://api.undenia.com --token-file -")).unwrap();
        assert_eq!(a.url, "https://api.undenia.com");
        assert_eq!(a.token_file, PathBuf::from("-"));
        assert_eq!(a.api, Api::Platform);
        assert!(!a.force && !a.if_needed && a.ca_file.is_none());
        let a = parse_enroll_args(&args(
            "--api community --ca-file ca.pem --force --token-file t --url https://h:8443",
        ))
        .unwrap();
        assert_eq!(a.api, Api::Community);
        assert_eq!(a.ca_file, Some(PathBuf::from("ca.pem")));
        assert!(a.force);
        for bad in [
            "",
            "--url https://h",
            "--token-file t",
            "--url",
            "--url a --url b --token-file t",
            "--url a --token-file t --api other",
            "--url a --token-file t --force --if-needed",
            "--url a --token-file t --force --force",
            // The token is never an argument.
            "--url a --token und_enr_x",
        ] {
            assert!(parse_enroll_args(&args(bad)).is_err(), "{bad}");
        }
    }

    fn enroll(token: &str) -> Request {
        Request::Enroll(EnrollParams {
            url: "https://h".into(),
            token: token.into(),
            api: Api::Community,
            ca_file: None,
            force: false,
            if_needed: true,
        })
    }

    #[test]
    fn requests_round_trip() {
        let line = encode_request(&enroll("und_enr_secret")).unwrap();
        assert_eq!(line.last(), Some(&b'\n'));
        let Request::Enroll(p) = parse_request(&line[..line.len() - 1]).unwrap() else {
            panic!("not an enrolment");
        };
        assert_eq!(p.token, "und_enr_secret");
        assert_eq!(p.api, Api::Community);
        assert!(p.if_needed);
        assert!(matches!(
            parse_request(br#"{"op":"identity"}"#).unwrap(),
            Request::Identity
        ));
    }

    #[test]
    fn refusals_and_logs_never_show_the_token() {
        assert!(!format!("{:?}", enroll("und_enr_secret")).contains("secret"));
        for bad in [
            r#"{"op":"enroll","url":"u","token":"und_enr_secret","x":1}"#,
            r#"{"op":"enroll","url":"u","token":"und_enr_secret\u0007"}"#,
            r#"{"op":"enroll","url":"u","token":""}"#,
            r#"{"op":"enroll","url":"u","token":"und_enr_secret","force":true,"if_needed":true}"#,
            r#"{"op":"other"}"#,
            "und_enr_secret",
        ] {
            let e = parse_request(bad.as_bytes()).unwrap_err().to_string();
            assert!(!e.contains("secret"), "{e}");
        }
        assert!(parse_request(&vec![b' '; MAX_REQUEST_BYTES + 1]).is_err());
    }

    #[test]
    fn responses() {
        let r = Response::failed("no");
        let s = serde_json::to_string(&r).unwrap();
        assert_eq!(s, r#"{"ok":false,"error":"no"}"#);
        assert_eq!(serde_json::from_str::<Response>(&s).unwrap(), r);
    }
}
