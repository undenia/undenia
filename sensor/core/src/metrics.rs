// SPDX-License-Identifier: Apache-2.0

//! Optional Prometheus endpoint.
//!
//! Disabled by default: the sensor has no listening port unless
//! `metrics.listen` is set, and then only on loopback unless explicitly
//! allowed. The server answers `GET /metrics` with the text exposition format
//! plus `/healthz` (pipeline live) and `/readyz` (live and chain started);
//! requests are bounded in size and time.

use std::net::SocketAddr;
use std::sync::Arc;
use std::time::Duration;

use tokio::io::{AsyncReadExt, AsyncWriteExt};
use tokio::net::TcpListener;
use tokio::sync::{watch, Semaphore};

use crate::error::{Result, SensorError};
use crate::stats::Stats;

const MAX_REQUEST: usize = 8192;
const TIMEOUT: Duration = Duration::from_secs(5);
const MAX_CONNECTIONS: usize = 8;
/// The pipeline must have run its housekeeping this recently to be live.
pub const LIVE_MS: u64 = 10_000;

/// Builds the HTTP response for a request head.
pub fn respond(request: &[u8], stats: &Stats) -> Vec<u8> {
    let line = request.split(|&b| b == b'\n').next().unwrap_or(&[]);
    let line = String::from_utf8_lossy(line);
    let mut parts = line.split_whitespace();
    let (method, path) = (parts.next().unwrap_or(""), parts.next().unwrap_or(""));
    let (status, ctype, body) = match (method, path) {
        ("GET", "/metrics") => (
            "200 OK",
            "text/plain; version=0.0.4",
            stats.render_prometheus(),
        ),
        ("GET", "/healthz") if stats.is_live(crate::ids::unix_ms(), LIVE_MS) => {
            ("200 OK", "text/plain", "ok\n".into())
        }
        ("GET", "/readyz") if stats.is_ready(crate::ids::unix_ms(), LIVE_MS) => {
            ("200 OK", "text/plain", "ready\n".into())
        }
        ("GET", "/healthz" | "/readyz") => (
            "503 Service Unavailable",
            "text/plain",
            "unavailable\n".into(),
        ),
        ("GET", _) => ("404 Not Found", "text/plain", "not found\n".into()),
        _ => (
            "405 Method Not Allowed",
            "text/plain",
            "method not allowed\n".into(),
        ),
    };
    format!(
        "HTTP/1.1 {status}\r\nContent-Type: {ctype}\r\nContent-Length: {}\r\nConnection: close\r\nCache-Control: no-store\r\n\r\n{body}",
        body.len()
    )
    .into_bytes()
}

/// Binds the endpoint (before dropping privileges).
pub fn bind(addr: SocketAddr) -> Result<std::net::TcpListener> {
    let l = std::net::TcpListener::bind(addr)
        .map_err(|e| SensorError::io(format!("binding metrics on {addr}"), e))?;
    l.set_nonblocking(true)
        .map_err(|e| SensorError::io("metrics socket", e))?;
    Ok(l)
}

/// Serves `/metrics` on a bound listener until `shutdown`.
pub async fn serve(
    listener: std::net::TcpListener,
    stats: Arc<Stats>,
    mut shutdown: watch::Receiver<bool>,
) -> Result<()> {
    let listener =
        TcpListener::from_std(listener).map_err(|e| SensorError::io("metrics socket", e))?;
    let limit = Arc::new(Semaphore::new(MAX_CONNECTIONS));
    loop {
        tokio::select! {
            r = listener.accept() => {
                let Ok((mut sock, _)) = r else { continue };
                let Ok(permit) = limit.clone().try_acquire_owned() else { continue };
                let stats = stats.clone();
                tokio::spawn(async move {
                    let _permit = permit;
                    let mut buf = vec![0u8; MAX_REQUEST];
                    let mut n = 0;
                    let read = tokio::time::timeout(TIMEOUT, async {
                        while n < buf.len() {
                            let k = sock.read(&mut buf[n..]).await?;
                            if k == 0 { break; }
                            n += k;
                            if buf[..n].windows(4).any(|w| w == b"\r\n\r\n") { break; }
                        }
                        Ok::<_, std::io::Error>(())
                    }).await;
                    if matches!(read, Ok(Ok(()))) {
                        let resp = respond(&buf[..n], &stats);
                        let _ = tokio::time::timeout(TIMEOUT, sock.write_all(&resp)).await;
                    }
                });
            }
            _ = shutdown.changed() => return Ok(()),
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn routes() {
        let s = Stats::new();
        let r = String::from_utf8(respond(b"GET /metrics HTTP/1.1\r\n\r\n", &s)).unwrap();
        assert!(r.starts_with("HTTP/1.1 200 OK"));
        assert!(r.contains("undenia_sensor_recorded 0"));
        let r = String::from_utf8(respond(b"GET / HTTP/1.1\r\n\r\n", &s)).unwrap();
        assert!(r.starts_with("HTTP/1.1 404"));
        let r = String::from_utf8(respond(b"GET /healthz HTTP/1.1\r\n\r\n", &s)).unwrap();
        assert!(r.starts_with("HTTP/1.1 503"));
        Stats::set(&s.last_tick_ms, crate::ids::unix_ms());
        Stats::set(&s.head_seq, 0);
        let r = String::from_utf8(respond(b"GET /healthz HTTP/1.1\r\n\r\n", &s)).unwrap();
        assert!(r.starts_with("HTTP/1.1 200"));
        let r = String::from_utf8(respond(b"GET /readyz HTTP/1.1\r\n\r\n", &s)).unwrap();
        assert!(r.starts_with("HTTP/1.1 200"));
        let r = String::from_utf8(respond(b"POST /metrics HTTP/1.1\r\n\r\n", &s)).unwrap();
        assert!(r.starts_with("HTTP/1.1 405"));
    }

    #[tokio::test]
    async fn serves_loopback() {
        let stats = Arc::new(Stats::new());
        let l = bind("127.0.0.1:0".parse().unwrap()).unwrap();
        let addr = l.local_addr().unwrap();
        let (tx, rx) = watch::channel(false);
        let h = tokio::spawn(serve(l, stats, rx));
        let mut c = tokio::net::TcpStream::connect(addr).await.unwrap();
        c.write_all(b"GET /metrics HTTP/1.1\r\nHost: x\r\n\r\n")
            .await
            .unwrap();
        let mut out = String::new();
        c.read_to_string(&mut out).await.unwrap();
        assert!(out.contains("undenia_sensor_observed"));
        tx.send(true).unwrap();
        h.await.unwrap().unwrap();
    }
}
