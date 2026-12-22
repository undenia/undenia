// SPDX-License-Identifier: Apache-2.0

//! Local socket for application events from the SDKs.
//!
//! The SDKs (Python, TypeScript, agent hooks) report what only the
//! application sees: LLM requests and responses, MCP calls, human approvals.
//! They connect to a Unix domain socket (default `/run/undenia/sdk.sock`,
//! mode 0660, group `undenia-sdk`) and write one JSON object per line:
//!
//! ```json
//! {"kind": "llm.request", "data": {"provider": "anthropic", "model": "…", "request_id": "…", "body_sha256": "…", "tokens_in": 812, "tokens_out": 0}}
//! ```
//!
//! or the SDK envelope `{"v":1,"type":"declared",…}` (see
//! [`parse_message`]). The sensor answers each line with `{"ok":true}` or
//! `{"ok":false,"error":"…"}`; clients may ignore the answers.
//!
//! Security:
//!
//! - the peer is identified by the kernel (`SO_PEERCRED`): its pid, uid and
//!   gid are recorded with the event and drive agent attribution; nothing in
//!   the message can claim another identity;
//! - only `llm.*`, `mcp.*` and `approval.*` kinds are accepted;
//! - lines are bounded, connections are limited in number and rate, idle
//!   connections are closed, floats are converted to strings and long
//!   strings are truncated (SPEC §3).

use std::time::Duration;

use serde_json::{Map, Value};
use undenia_format::Kind;

use crate::error::{Result, SensorError};
use crate::model::{AppEvent, PeerCred};

/// Kind families accepted from SDKs.
pub const ALLOWED_PREFIXES: &[&str] = &["llm.", "mcp.", "approval."];
/// Strings longer than this are truncated (SPEC §3).
pub const MAX_STRING_BYTES: usize = 64 * 1024;
/// Maximum nesting depth of `data`.
pub const MAX_DEPTH: usize = 16;

/// Turns one SDK line into an application event.
///
/// Two forms are accepted:
///
/// - the SDK envelope (`sdks/python/src/undenia/client.py`):
///   `{"v":1,"type":"declared","id":…,"time":…,"kind":…,"agent":{"id":…,"name":…},"data":{…},"sdk":{"name":…,"version":…}}`.
///   `id`, `time`, `agent.id` and `sdk` are what the agent *declares*; they
///   are kept in `data` under `declared_id`, `declared_time`,
///   `declared_agent_id` and `sdk`, never trusted for attribution;
/// - the short form `{"kind":…,"data":{…},"agent_name":…}`.
pub fn parse_message(line: &[u8], peer: PeerCred) -> Result<AppEvent> {
    // Lenient parse (floats allowed, converted below); serde_json bounds the
    // nesting depth.
    let v: Value = serde_json::from_slice(line)
        .map_err(|_| SensorError::AppEvent("not a JSON object".into()))?;
    let Value::Object(mut m) = v else {
        return Err(SensorError::AppEvent("not a JSON object".into()));
    };
    let mut declared = Map::new();
    let mut agent_name = None;
    if m.contains_key("type") {
        match (m.remove("v"), m.remove("type")) {
            (Some(Value::Number(n)), Some(Value::String(t)))
                if n.as_u64() == Some(1) && t == "declared" => {}
            _ => {
                return Err(SensorError::AppEvent(
                    "unsupported envelope (expected v 1, type declared)".into(),
                ))
            }
        }
        let short = |v: Option<Value>, field: &str| -> Result<Option<String>> {
            match v {
                None => Ok(None),
                Some(Value::String(s)) if s.len() <= 256 => Ok(Some(s)),
                Some(_) => Err(SensorError::AppEvent(format!(
                    "{field} must be a short string"
                ))),
            }
        };
        if let Some(id) = short(m.remove("id"), "id")? {
            declared.insert("declared_id".into(), Value::String(id));
        }
        if let Some(t) = short(m.remove("time"), "time")? {
            declared.insert("declared_time".into(), Value::String(t));
        }
        match m.remove("agent") {
            None => {}
            Some(Value::Object(mut a)) => {
                if let Some(id) = short(a.remove("id"), "agent.id")? {
                    declared.insert("declared_agent_id".into(), Value::String(id));
                }
                agent_name = short(a.remove("name"), "agent.name")?;
            }
            Some(_) => return Err(SensorError::AppEvent("agent must be an object".into())),
        }
        match m.remove("sdk") {
            None => {}
            Some(Value::Object(sdk)) => {
                let mut clean = Map::new();
                for k in ["name", "version"] {
                    if let Some(v) = short(sdk.get(k).cloned(), "sdk")? {
                        clean.insert(k.into(), Value::String(v));
                    }
                }
                declared.insert("sdk".into(), Value::Object(clean));
            }
            Some(_) => return Err(SensorError::AppEvent("sdk must be an object".into())),
        }
    } else {
        match m.remove("agent_name") {
            Some(Value::String(n)) => agent_name = Some(n),
            None => {}
            Some(_) => return Err(SensorError::AppEvent("agent_name must be a string".into())),
        }
    }
    let kind = match m.remove("kind") {
        Some(Value::String(k)) => k,
        _ => return Err(SensorError::AppEvent("missing kind".into())),
    };
    if !ALLOWED_PREFIXES.iter().any(|p| kind.starts_with(p)) {
        return Err(SensorError::AppEvent("kind not allowed from SDKs".into()));
    }
    let kind = Kind::parse(&kind).map_err(|_| SensorError::AppEvent("invalid kind".into()))?;
    let data = match m.remove("data") {
        Some(Value::Object(d)) => d,
        None => Map::new(),
        Some(_) => return Err(SensorError::AppEvent("data must be an object".into())),
    };
    if !m.is_empty() {
        return Err(SensorError::AppEvent("unknown member".into()));
    }
    let mut truncated = false;
    let mut data = Value::Object(data);
    sanitize(&mut data, 0, &mut truncated)?;
    let Value::Object(mut data) = data else {
        return Err(SensorError::AppEvent("data must be an object".into()));
    };
    for reserved in [
        "source",
        "peer_pid",
        "peer_uid",
        "declared_id",
        "declared_time",
        "declared_agent_id",
        "sdk",
    ] {
        data.remove(reserved);
    }
    data.extend(declared);
    // Everything received on the SDK socket is the agent's own claim.
    data.insert("source".into(), Value::String("declared".into()));
    if truncated {
        data.insert("truncated".into(), Value::Bool(true));
    }
    Ok(AppEvent {
        peer,
        kind,
        data,
        agent_name: agent_name.map(|n| n.chars().take(256).collect()),
    })
}

fn truncate(s: &mut String) -> bool {
    if s.len() <= MAX_STRING_BYTES {
        return false;
    }
    let mut cut = MAX_STRING_BYTES;
    while !s.is_char_boundary(cut) {
        cut -= 1;
    }
    s.truncate(cut);
    true
}

/// Applies the number and string rules of SPEC §3.
fn sanitize(v: &mut Value, depth: usize, truncated: &mut bool) -> Result<()> {
    if depth > MAX_DEPTH {
        return Err(SensorError::AppEvent("data nested too deeply".into()));
    }
    match v {
        Value::Number(n) => {
            let ok = n
                .as_i64()
                .is_some_and(|i| i.unsigned_abs() <= undenia_format::MAX_SAFE_INTEGER)
                || n.as_u64()
                    .is_some_and(|u| u <= undenia_format::MAX_SAFE_INTEGER);
            if !ok {
                // Floats and out-of-range integers travel as strings.
                *v = Value::String(n.to_string());
            }
        }
        Value::String(s) => *truncated |= truncate(s),
        Value::Array(a) => {
            for x in a {
                sanitize(x, depth + 1, truncated)?;
            }
        }
        Value::Object(o) => {
            let keys: Vec<String> = o.keys().cloned().collect();
            for k in keys {
                if k.len() > 1024 {
                    return Err(SensorError::AppEvent("key too long".into()));
                }
                if let Some(x) = o.get_mut(&k) {
                    sanitize(x, depth + 1, truncated)?;
                }
            }
        }
        Value::Null | Value::Bool(_) => {}
    }
    Ok(())
}

/// Server settings.
#[derive(Clone, Debug)]
pub struct SdkSettings {
    /// Socket path.
    pub path: std::path::PathBuf,
    /// Group owning the socket.
    pub gid: Option<u32>,
    /// Allowed user ids (empty: any).
    pub allowed_uids: Vec<u32>,
    /// Maximum line size.
    pub max_message_bytes: usize,
    /// Maximum concurrent connections.
    pub max_connections: usize,
    /// Rate limit per connection.
    pub max_messages_per_sec: u32,
    /// Idle timeout.
    pub idle_timeout: Duration,
}

/// Resolves a group name or number using `/etc/group`.
pub fn resolve_group(group: &str) -> Option<u32> {
    if let Ok(n) = group.parse::<u32>() {
        return Some(n);
    }
    let text = std::fs::read_to_string("/etc/group").ok()?;
    text.lines().find_map(|l| {
        let mut f = l.split(':');
        let name = f.next()?;
        let _ = f.next();
        let gid = f.next()?;
        (name == group).then(|| gid.parse().ok()).flatten()
    })
}

#[cfg(unix)]
pub use server::{bind, serve};

#[cfg(unix)]
mod server {
    use super::*;
    use crate::model::{Capture, Observed};
    use crate::pipeline::CaptureSender;
    use std::sync::Arc;
    use undenia_format::Timestamp;

    /// Token bucket.
    #[derive(Debug)]
    struct Bucket {
        tokens: f64,
        rate: f64,
        last: tokio::time::Instant,
    }

    impl Bucket {
        fn new(rate: u32) -> Self {
            Self {
                tokens: f64::from(rate),
                rate: f64::from(rate),
                last: tokio::time::Instant::now(),
            }
        }

        fn take(&mut self) -> bool {
            let now = tokio::time::Instant::now();
            let dt = now.duration_since(self.last).as_secs_f64();
            self.last = now;
            self.tokens = (self.tokens + dt * self.rate).min(self.rate);
            if self.tokens >= 1.0 {
                self.tokens -= 1.0;
                true
            } else {
                false
            }
        }
    }

    use crate::stats::Stats;
    use std::os::unix::fs::{FileTypeExt, PermissionsExt};
    use tokio::io::{AsyncBufReadExt, AsyncWriteExt, BufReader};
    use tokio::net::{UnixListener, UnixStream};
    use tokio::sync::{watch, Semaphore};

    fn now() -> Timestamp {
        crate::ids::now()
    }

    /// Binds the socket with mode 0660 and the configured group. Call it
    /// before dropping privileges.
    pub fn bind(s: &SdkSettings) -> Result<std::os::unix::net::UnixListener> {
        if let Some(dir) = s.path.parent() {
            if !dir.exists() {
                std::fs::create_dir_all(dir)
                    .map_err(|e| SensorError::io(format!("creating {}", dir.display()), e))?;
                std::fs::set_permissions(dir, std::fs::Permissions::from_mode(0o755))
                    .map_err(|e| SensorError::io("setting socket directory mode", e))?;
            }
        }
        // Remove a stale socket left by a previous run, but never anything
        // else.
        match std::fs::symlink_metadata(&s.path) {
            Ok(m) if m.file_type().is_socket() => {
                std::fs::remove_file(&s.path)
                    .map_err(|e| SensorError::io("removing stale socket", e))?;
            }
            Ok(_) => {
                return Err(SensorError::Config(format!(
                    "{} exists and is not a socket",
                    s.path.display()
                )))
            }
            Err(_) => {}
        }
        let listener = std::os::unix::net::UnixListener::bind(&s.path)
            .map_err(|e| SensorError::io(format!("binding {}", s.path.display()), e))?;
        // Restrict before anyone can connect through a permissive umask.
        std::fs::set_permissions(&s.path, std::fs::Permissions::from_mode(0o600))
            .map_err(|e| SensorError::io("setting socket mode", e))?;
        if let Some(gid) = s.gid {
            rustix::fs::chown(&s.path, None, Some(rustix::fs::Gid::from_raw(gid)))
                .map_err(|e| SensorError::io("setting socket group", e.into()))?;
        }
        std::fs::set_permissions(&s.path, std::fs::Permissions::from_mode(0o660))
            .map_err(|e| SensorError::io("setting socket mode", e))?;
        listener
            .set_nonblocking(true)
            .map_err(|e| SensorError::io("socket mode", e))?;
        Ok(listener)
    }

    /// Serves a bound socket until `shutdown` becomes true.
    pub async fn serve(
        listener: std::os::unix::net::UnixListener,
        s: SdkSettings,
        sender: CaptureSender,
        stats: Arc<Stats>,
        mut shutdown: watch::Receiver<bool>,
    ) -> Result<()> {
        let listener =
            UnixListener::from_std(listener).map_err(|e| SensorError::io("sdk socket", e))?;
        let limit = Arc::new(Semaphore::new(s.max_connections));
        let s = Arc::new(s);
        loop {
            tokio::select! {
                r = listener.accept() => {
                    let (stream, _) = match r {
                        Ok(x) => x,
                        Err(e) => {
                            tracing::warn!(error = %e, "sdk accept failed");
                            tokio::time::sleep(Duration::from_millis(100)).await;
                            continue;
                        }
                    };
                    let Ok(permit) = limit.clone().try_acquire_owned() else {
                        Stats::add(&stats.sdk_rejected, 1);
                        continue;
                    };
                    let (s, sender, stats) = (s.clone(), sender.clone(), stats.clone());
                    tokio::spawn(async move {
                        let _permit = permit;
                        if let Err(e) = connection(stream, &s, &sender, &stats).await {
                            tracing::debug!(error = %e, "sdk connection closed");
                        }
                    });
                }
                _ = shutdown.changed() => break,
            }
        }
        let _ = std::fs::remove_file(&s.path);
        Ok(())
    }

    async fn connection(
        stream: UnixStream,
        s: &SdkSettings,
        sender: &CaptureSender,
        stats: &Stats,
    ) -> Result<()> {
        let peer = peer_cred(&stream)?;
        if !s.allowed_uids.is_empty() && !s.allowed_uids.contains(&peer.uid) {
            Stats::add(&stats.sdk_rejected, 1);
            return Err(SensorError::AppEvent("uid not allowed".into()));
        }
        let (rd, mut wr) = stream.into_split();
        let mut rd = BufReader::new(rd);
        let mut bucket = Bucket::new(s.max_messages_per_sec);
        let mut replies = true;
        let mut line = Vec::new();
        loop {
            line.clear();
            let n = tokio::time::timeout(
                s.idle_timeout,
                read_line_bounded(&mut rd, &mut line, s.max_message_bytes),
            )
            .await
            .map_err(|_| SensorError::AppEvent("idle".into()))??;
            if n == 0 {
                return Ok(());
            }
            let reply = if !bucket.take() {
                Stats::add(&stats.sdk_rejected, 1);
                r#"{"ok":false,"error":"rate limited"}"#.to_owned()
            } else if line.len() > s.max_message_bytes {
                Stats::add(&stats.sdk_rejected, 1);
                // The rest of the oversized line was discarded.
                r#"{"ok":false,"error":"message too large"}"#.to_owned()
            } else {
                match parse_message(&line, peer) {
                    Ok(app) => {
                        if !sender.send(Observed {
                            time: now(),
                            capture: Capture::App(app),
                        }) {
                            return Ok(());
                        }
                        r#"{"ok":true}"#.to_owned()
                    }
                    Err(e) => {
                        Stats::add(&stats.sdk_rejected, 1);
                        serde_json::json!({"ok": false, "error": e.to_string()}).to_string()
                    }
                }
            };
            // Replies are a courtesy: the SDKs write and close without
            // reading, so a failed reply must not drop the lines still
            // buffered from that client.
            if replies {
                let mut out = reply.into_bytes();
                out.push(b'\n');
                if wr.write_all(&out).await.is_err() {
                    replies = false;
                }
            }
        }
    }

    /// Identifies the peer from the kernel's view of the socket.
    fn peer_cred(stream: &UnixStream) -> Result<PeerCred> {
        match stream.peer_cred() {
            Ok(cred) => Ok(PeerCred {
                pid: cred.pid().and_then(|p| u32::try_from(p).ok()),
                uid: cred.uid(),
                gid: cred.gid(),
            }),
            // On macOS the peer's pid (LOCAL_PEEREPID) is only available
            // while the peer is still connected, and the SDKs write their
            // batch and close at once. Its uid and gid, recorded by the
            // kernel at connect time, remain available through getpeereid:
            // the lines are kept, without a pid.
            #[cfg(target_os = "macos")]
            Err(e) => {
                let (uid, gid) = nix::unistd::getpeereid(stream).map_err(|errno| {
                    SensorError::io(
                        format!("LOCAL_PEEREPID ({e}), getpeereid"),
                        std::io::Error::from(errno),
                    )
                })?;
                Ok(PeerCred {
                    pid: None,
                    uid: uid.as_raw(),
                    gid: gid.as_raw(),
                })
            }
            #[cfg(not(target_os = "macos"))]
            Err(e) => Err(SensorError::io("SO_PEERCRED", e)),
        }
    }

    /// Reads one line, keeping at most `max + 1` bytes (the rest of an
    /// oversized line is consumed and discarded). Returns bytes consumed.
    async fn read_line_bounded<R: AsyncBufReadExt + Unpin>(
        r: &mut R,
        out: &mut Vec<u8>,
        max: usize,
    ) -> Result<usize> {
        let mut total = 0usize;
        loop {
            let buf = r
                .fill_buf()
                .await
                .map_err(|e| SensorError::io("sdk read", e))?;
            if buf.is_empty() {
                return Ok(total);
            }
            let (chunk, done) = match buf.iter().position(|&b| b == b'\n') {
                Some(i) => (&buf[..i], Some(i + 1)),
                None => (buf, None),
            };
            if out.len() <= max {
                let room = max + 1 - out.len();
                out.extend_from_slice(&chunk[..chunk.len().min(room)]);
            }
            let used = done.unwrap_or(buf.len());
            total += used;
            r.consume(used);
            if done.is_some() {
                return Ok(total);
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use proptest::prelude::*;
    use undenia_format::Timestamp;

    fn peer() -> PeerCred {
        PeerCred {
            pid: Some(42),
            uid: 1000,
            gid: 1000,
        }
    }

    #[test]
    fn accepts_llm_events() {
        let e = parse_message(
            br#"{"kind":"llm.request","data":{"provider":"anthropic","model":"m","tokens_in":12,"temperature":0.5,"peer_uid":0,"source":"observed"},"agent_name":"bot"}"#,
            peer(),
        )
        .unwrap();
        assert_eq!(e.kind.as_str(), "llm.request");
        assert_eq!(e.data["temperature"], Value::String("0.5".into()));
        assert_eq!(e.data["tokens_in"], Value::from(12));
        assert!(!e.data.contains_key("peer_uid"));
        // An SDK cannot pass its claim off as an observation.
        assert_eq!(e.data["source"], "declared");
        assert_eq!(e.agent_name.as_deref(), Some("bot"));
    }

    #[test]
    fn accepts_sdk_envelope() {
        let line = br#"{"agent":{"id":"agent-7","name":"Bot"},"data":{"model":"m","prompt_sha256":"x","temperature":"0.7"},"id":"0190a5d8-0000-7000-8000-000000000000","kind":"llm.request","sdk":{"name":"undenia-python","version":"0.1.0","extra":"x"},"time":"2026-12-08T16:21:00.000000000Z","type":"declared","v":1}"#;
        let e = parse_message(line, peer()).unwrap();
        assert_eq!(e.kind.as_str(), "llm.request");
        assert_eq!(e.agent_name.as_deref(), Some("Bot"));
        assert_eq!(e.data["declared_agent_id"], "agent-7");
        assert_eq!(
            e.data["declared_id"],
            "0190a5d8-0000-7000-8000-000000000000"
        );
        assert_eq!(e.data["sdk"]["name"], "undenia-python");
        assert!(e.data["sdk"].get("extra").is_none());
        assert_eq!(e.data["model"], "m");
        for bad in [
            &br#"{"v":2,"type":"declared","kind":"llm.request","data":{}}"#[..],
            br#"{"v":1,"type":"observed","kind":"llm.request","data":{}}"#,
            br#"{"v":1,"type":"declared","kind":"process.exec","data":{}}"#,
            br#"{"v":1,"type":"declared","kind":"llm.request","agent":"x"}"#,
        ] {
            assert!(parse_message(bad, peer()).is_err());
        }
    }

    #[test]
    fn rejects_other_kinds_and_shapes() {
        for bad in [
            &br#"{"kind":"process.exec","data":{}}"#[..],
            br#"{"kind":"sensor.gap","data":{}}"#,
            br#"{"kind":"llm.","data":{}}"#,
            br#"{"data":{}}"#,
            br#"{"kind":"llm.request","data":[]}"#,
            br#"{"kind":"llm.request","extra":1}"#,
            br#"[1]"#,
            b"not json",
        ] {
            assert!(
                parse_message(bad, peer()).is_err(),
                "{}",
                String::from_utf8_lossy(bad)
            );
        }
    }

    #[test]
    fn truncates_long_strings() {
        let long = "é".repeat(MAX_STRING_BYTES);
        let msg = serde_json::json!({"kind": "mcp.call", "data": {"tool": long}}).to_string();
        let e = parse_message(msg.as_bytes(), peer()).unwrap();
        assert!(e.data["tool"].as_str().unwrap().len() <= MAX_STRING_BYTES);
        assert_eq!(e.data["truncated"], Value::Bool(true));
    }

    #[test]
    fn group_numeric() {
        assert_eq!(resolve_group("1234"), Some(1234));
        // The group with id 0 is "root" on Linux and "wheel" on macOS and BSDs.
        #[cfg(target_os = "linux")]
        assert_eq!(resolve_group("root"), Some(0));
        #[cfg(all(unix, not(target_os = "linux")))]
        assert_eq!(resolve_group("wheel"), Some(0));
        // No /etc/group elsewhere: only numeric groups resolve.
        #[cfg(not(unix))]
        assert_eq!(resolve_group("root"), None);
    }

    proptest! {
        #[test]
        fn sanitized_data_is_valid_event_payload(v in proptest::arbitrary::any::<i64>(), f in proptest::num::f64::NORMAL, s in ".{0,40}") {
            let msg = serde_json::json!({"kind": "approval.decided", "data": {"a": v, "b": f, "c": [s, {"d": f}]}}).to_string();
            let e = parse_message(msg.as_bytes(), peer()).unwrap();
            let ev = undenia_format::ChainWriter::new(undenia_format::Uuid7::from_parts(1, [1; 10]))
                .append(undenia_format::EventDraft {
                    id: undenia_format::Uuid7::from_parts(2, [2; 10]),
                    time: Timestamp::from_unix_nanos(0).unwrap(),
                    kind: e.kind,
                    agent: undenia_format::Agent::new("a", ""),
                    data: e.data,
                });
            prop_assert!(ev.is_ok());
        }
    }
}
