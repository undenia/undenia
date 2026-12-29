// SPDX-License-Identifier: Apache-2.0

//! The control pipe: server in the service, client in the `enroll` and
//! `pubkey` commands. See [`crate::control`] for the messages.
//!
//! Security:
//!
//! - protected DACL: SYSTEM and Administrators only, network logons denied,
//!   remote clients rejected;
//! - before it sends a token, the client checks that the process serving the
//!   pipe is the one the Service Control Manager runs as `UndeniaSensor`
//!   (`GetNamedPipeServerProcessId`), so another program that took the name
//!   first receives nothing;
//! - one request per connection, one connection at a time, bounded in size
//!   and time.

use std::os::windows::fs::OpenOptionsExt;
use std::os::windows::io::{AsRawHandle, IntoRawHandle};
use std::path::{Path, PathBuf};
use std::sync::Arc;
use std::time::Duration;

use tokio::io::{AsyncBufReadExt, AsyncRead, AsyncReadExt, AsyncWriteExt, BufReader};
use tokio::net::windows::named_pipe::{NamedPipeClient, NamedPipeServer, PipeMode, ServerOptions};
use tokio::sync::watch;
use undenia_sensor_core::enroll::{self as en, EnrollRequest};
use undenia_sensor_core::keys::CheckpointSigner;
use undenia_sensor_core::undenia_format::Uuid7;
use windows_service::service::ServiceAccess;
use windows_service::service_manager::{ServiceManager, ServiceManagerAccess};
use windows_sys::Win32::Storage::FileSystem::{FILE_FLAG_OVERLAPPED, SECURITY_IDENTIFICATION};
use windows_sys::Win32::System::Pipes::GetNamedPipeServerProcessId;
use zeroize::Zeroizing;

use super::acl::{self, SecurityDescriptor};
use crate::control::{
    encode_request, parse_request, EnrollParams, Request, Response, CONTROL_PIPE_NAME,
    MAX_REQUEST_BYTES, MAX_RESPONSE_BYTES,
};
use crate::error::{Result, WinError};
use crate::{security, SERVICE_NAME};

/// Time to receive a request or send a response.
const IO_TIMEOUT: Duration = Duration::from_secs(10);
/// Time for the enrolment service to answer.
const ENROLL_TIMEOUT: Duration = Duration::from_secs(30);

/// What the service needs to answer.
pub struct ControlContext {
    /// Sensor id.
    pub sensor: Uuid7,
    /// Checkpoint signer.
    pub signer: Arc<dyn CheckpointSigner>,
    /// Host name sent to the enrolment service.
    pub host: String,
    /// Directory of the client key and certificate.
    pub tls_dir: PathBuf,
}

/// The first instance of the control pipe.
pub struct BoundControl {
    first: NamedPipeServer,
    sd: SecurityDescriptor,
}

fn create(sd: &SecurityDescriptor, first: bool) -> Result<NamedPipeServer> {
    let mut attrs = sd.attributes();
    let mut opts = ServerOptions::new();
    opts.first_pipe_instance(first)
        .reject_remote_clients(true)
        .pipe_mode(PipeMode::Byte)
        // The one being served and the next one.
        .max_instances(2);
    // SAFETY: `attrs` points to a valid SECURITY_ATTRIBUTES whose descriptor
    // (`sd`) outlives the call.
    unsafe {
        opts.create_with_security_attributes_raw(
            CONTROL_PIPE_NAME,
            (&mut attrs as *mut windows_sys::Win32::Security::SECURITY_ATTRIBUTES).cast(),
        )
    }
    .map_err(|e| WinError::io(format!("creating pipe {CONTROL_PIPE_NAME}"), e))
}

/// Creates the first instance (must run inside a Tokio runtime).
pub fn bind() -> Result<BoundControl> {
    let sd = SecurityDescriptor::from_sddl(security::SDDL_CONTROL_PIPE)?;
    let first = create(&sd, true)?;
    Ok(BoundControl { first, sd })
}

/// Serves requests one at a time until `shutdown` becomes true.
pub async fn serve(bound: BoundControl, ctx: ControlContext, mut shutdown: watch::Receiver<bool>) {
    let BoundControl { first, sd } = bound;
    let mut server = first;
    loop {
        tokio::select! {
            r = server.connect() => {
                if let Err(e) = r {
                    tracing::warn!(error = %e, "control pipe connect failed");
                    tokio::time::sleep(Duration::from_millis(100)).await;
                }
                // Created before this client is served, so that the name is
                // never released.
                let next = loop {
                    match create(&sd, false) {
                        Ok(n) => break n,
                        Err(e) => {
                            tracing::warn!(error = %e, "creating control pipe instance");
                            tokio::time::sleep(Duration::from_secs(1)).await;
                        }
                    }
                };
                let client = std::mem::replace(&mut server, next);
                tokio::select! {
                    r = connection(client, &ctx) => {
                        if let Err(e) = r {
                            tracing::debug!(error = %e, "control connection closed");
                        }
                    }
                    _ = shutdown.changed() => break,
                }
            }
            _ = shutdown.changed() => break,
        }
    }
}

async fn read_line<R: AsyncRead + Unpin>(r: R, max: usize) -> Result<Zeroizing<Vec<u8>>> {
    // Full capacity from the start: no reallocation leaves a copy behind.
    let mut line = Zeroizing::new(Vec::with_capacity(max + 2));
    let mut r = BufReader::new(r.take(max as u64 + 1));
    r.read_until(b'\n', &mut line)
        .await
        .map_err(|e| WinError::io("reading the control pipe", e))?;
    if line.pop() != Some(b'\n') {
        return Err(WinError::Service(
            "control message incomplete or too large".into(),
        ));
    }
    Ok(line)
}

fn timed_out(_: tokio::time::error::Elapsed) -> WinError {
    WinError::Service("control pipe timeout".into())
}

async fn connection(mut pipe: NamedPipeServer, ctx: &ControlContext) -> Result<()> {
    let line = tokio::time::timeout(IO_TIMEOUT, read_line(&mut pipe, MAX_REQUEST_BYTES))
        .await
        .map_err(timed_out)??;
    let resp = match parse_request(&line) {
        Ok(Request::Identity) => identity(ctx),
        Ok(Request::Enroll(p)) => match enroll(&p, ctx).await {
            Ok(r) => {
                tracing::info!(url = %p.url, "enrolment succeeded");
                r
            }
            Err(e) => {
                tracing::warn!(url = %p.url, error = %e, "enrolment failed");
                Response::failed(e)
            }
        },
        Err(e) => Response::failed(e),
    };
    drop(line);
    let mut out =
        serde_json::to_vec(&resp).map_err(|_| WinError::Service("encoding the response".into()))?;
    out.push(b'\n');
    tokio::time::timeout(IO_TIMEOUT, async {
        pipe.write_all(&out).await?;
        // Closing a pipe discards what the client has not read: wait for the
        // client to close first.
        let mut b = [0u8; 1];
        let _ = pipe.read(&mut b).await;
        Ok(())
    })
    .await
    .map_err(timed_out)?
    .map_err(|e: std::io::Error| WinError::io("writing the control pipe", e))
}

fn identity(ctx: &ControlContext) -> Response {
    Response {
        ok: true,
        sensor: Some(ctx.sensor.to_string()),
        public_key: Some(ctx.signer.public_key().to_b64()),
        ..Response::default()
    }
}

async fn enroll(p: &EnrollParams, ctx: &ControlContext) -> Result<Response> {
    let (key, cert) = (
        ctx.tls_dir.join(en::KEY_FILE),
        ctx.tls_dir.join(en::CERT_FILE),
    );
    if p.if_needed && key.exists() && cert.exists() {
        let ca = ctx.tls_dir.join(en::CA_FILE);
        return Ok(Response {
            key_file: Some(key),
            cert_file: Some(cert),
            ca_file: ca.exists().then_some(ca),
            ..identity(ctx)
        });
    }
    // SYSTEM only; the files created in it inherit this DACL.
    acl::ensure_dir(&ctx.tls_dir, security::SDDL_PRIVATE)?;
    let req = EnrollRequest {
        url: p.url.clone(),
        api: p.api.into(),
        ca_file: p.ca_file.clone(),
        tls_dir: ctx.tls_dir.clone(),
        force: p.force,
        host: ctx.host.clone(),
        os: "windows".into(),
        timeout: ENROLL_TIMEOUT,
    };
    let out = en::enroll(&req, &p.token, &ctx.sensor, ctx.signer.as_ref()).await?;
    Ok(Response {
        key_file: Some(out.key_file),
        cert_file: Some(out.cert_file),
        ca_file: out.ca_file,
        ..identity(ctx)
    })
}

/// Process id of the running service, from the Service Control Manager.
pub fn service_pid() -> Result<u32> {
    let e = |e: windows_service::Error| WinError::Service(format!("{SERVICE_NAME}: {e}"));
    let scm =
        ServiceManager::local_computer(None::<&str>, ServiceManagerAccess::CONNECT).map_err(e)?;
    let svc = scm
        .open_service(SERVICE_NAME, ServiceAccess::QUERY_STATUS)
        .map_err(e)?;
    svc.query_status()
        .map_err(e)?
        .process_id
        .filter(|p| *p != 0)
        .ok_or_else(|| {
            WinError::Service(format!(
                "{SERVICE_NAME} is not running: start it with Start-Service {SERVICE_NAME}"
            ))
        })
}

/// Opens the control pipe with exactly the rights its DACL grants to
/// administrators. `ClientOptions` asks for `GENERIC_WRITE`, which includes
/// the right to create pipe instances and is refused.
fn connect() -> std::io::Result<NamedPipeClient> {
    let file = std::fs::OpenOptions::new()
        .access_mode(security::PIPE_CLIENT_RIGHTS)
        .custom_flags(FILE_FLAG_OVERLAPPED)
        // The service may identify the caller, not act on its behalf.
        .security_qos_flags(SECURITY_IDENTIFICATION)
        .open(CONTROL_PIPE_NAME)?;
    // SAFETY: the handle is an overlapped pipe handle whose ownership moves
    // from `file` to the client.
    unsafe { NamedPipeClient::from_raw_handle(file.into_raw_handle()) }
}

/// Sends one request to the service and returns its answer.
pub async fn call(req: &Request) -> Result<Response> {
    let expected = service_pid()?;
    let mut pipe = connect().map_err(|e| {
        WinError::io(
            "connecting to the sensor service (run this command as an administrator)",
            e,
        )
    })?;
    let mut pid = 0u32;
    // SAFETY: the handle is a connected pipe owned by `pipe`; `pid` is a
    // valid out pointer.
    let ok = unsafe { GetNamedPipeServerProcessId(pipe.as_raw_handle().cast(), &mut pid) };
    if ok == 0 || pid != expected {
        return Err(WinError::Service(format!(
            "{CONTROL_PIPE_NAME} is not served by {SERVICE_NAME}: nothing was sent"
        )));
    }
    let line = encode_request(req)?;
    let answer = tokio::time::timeout(ENROLL_TIMEOUT + 2 * IO_TIMEOUT, async {
        pipe.write_all(&line)
            .await
            .map_err(|e| WinError::io("writing the control pipe", e))?;
        read_line(&mut pipe, MAX_RESPONSE_BYTES).await
    })
    .await
    .map_err(timed_out)??;
    let resp: Response = serde_json::from_slice(&answer)
        .map_err(|_| WinError::Service("invalid answer of the service".into()))?;
    if !resp.ok {
        return Err(WinError::Service(
            resp.error.unwrap_or_else(|| "request refused".into()),
        ));
    }
    Ok(resp)
}

/// Absolute form of a path given on the command line: the service has
/// another current directory.
pub fn absolute(p: &Path) -> Result<PathBuf> {
    std::path::absolute(p).map_err(|e| WinError::io(format!("resolving {}", p.display()), e))
}
