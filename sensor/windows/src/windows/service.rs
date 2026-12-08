// SPDX-License-Identifier: Apache-2.0

//! Windows service entry point.
//!
//! The service is installed by the MSI (see `packaging/msi`) as
//! `UndeniaSensor`, running as LocalSystem with:
//!
//! - a service SID (`SERVICE_SID_TYPE_UNRESTRICTED`), so that resources can
//!   be granted to `NT SERVICE\UndeniaSensor` alone;
//! - a restricted list of privileges (`SeChangeNotifyPrivilege`,
//!   `SeImpersonatePrivilege`, `SeSystemProfilePrivilege`,
//!   `SeAuditPrivilege`);
//! - automatic restart on failure (5 s, 5 s, 30 s; counter reset daily),
//!   also when it exits with an error code (`failureflag`);
//! - a service DACL ([`crate::security::SDDL_SERVICE`]) that lets
//!   administrators stop it but not reconfigure it through the service
//!   object;
//! - delayed automatic start and preshutdown notification, so that the
//!   final checkpoint is signed before the machine stops.
//!
//! Every stop is recorded: `sensor.stopped` in the chain with the reason,
//! and an entry in the Application event log.

use std::ffi::OsString;
use std::time::Duration;

use tokio::sync::watch;
use windows_service::service::{
    ServiceControl, ServiceControlAccept, ServiceExitCode, ServiceState, ServiceStatus, ServiceType,
};
use windows_service::service_control_handler::{
    self, ServiceControlHandlerResult, ServiceStatusHandle,
};
use windows_service::{define_windows_service, service_dispatcher};

use super::eventlog::{self, EventLog};
use super::run::{run, StopReason};
use crate::error::{Result, WinError};
use crate::SERVICE_NAME;

define_windows_service!(ffi_service_main, service_main);

/// Hands the process over to the Service Control Manager.
pub fn dispatch() -> Result<()> {
    service_dispatcher::start(SERVICE_NAME, ffi_service_main)
        .map_err(|e| WinError::Service(e.to_string()))
}

fn set(
    h: &ServiceStatusHandle,
    state: ServiceState,
    accept: ServiceControlAccept,
    exit: u32,
    wait: Duration,
) {
    let st = ServiceStatus {
        service_type: ServiceType::OWN_PROCESS,
        current_state: state,
        controls_accepted: accept,
        exit_code: if exit == 0 {
            ServiceExitCode::Win32(0)
        } else {
            ServiceExitCode::ServiceSpecific(exit)
        },
        checkpoint: 0,
        wait_hint: wait,
        process_id: None,
    };
    if let Err(e) = h.set_service_status(st) {
        tracing::warn!(error = %e, "set_service_status");
    }
}

fn service_main(_args: Vec<OsString>) {
    if let Err(e) = run_service() {
        if let Ok(l) = EventLog::open() {
            l.error(eventlog::ID_ERROR, &format!("Undenia sensor failed: {e}"));
        }
    }
}

fn run_service() -> Result<()> {
    let (tx, rx) = watch::channel(None::<StopReason>);
    let handler = move |c: ServiceControl| -> ServiceControlHandlerResult {
        match c {
            ServiceControl::Stop => {
                let _ = tx.send(Some(StopReason::ServiceStop));
                ServiceControlHandlerResult::NoError
            }
            ServiceControl::Preshutdown | ServiceControl::Shutdown => {
                let _ = tx.send(Some(StopReason::Shutdown));
                ServiceControlHandlerResult::NoError
            }
            ServiceControl::Interrogate => ServiceControlHandlerResult::NoError,
            _ => ServiceControlHandlerResult::NotImplemented,
        }
    };
    let h = service_control_handler::register(SERVICE_NAME, handler)
        .map_err(|e| WinError::Service(e.to_string()))?;
    set(
        &h,
        ServiceState::StartPending,
        ServiceControlAccept::empty(),
        0,
        Duration::from_secs(60),
    );

    let rt = tokio::runtime::Builder::new_multi_thread()
        .worker_threads(2)
        .enable_all()
        .build()
        .map_err(|e| WinError::io("starting the runtime", e))?;
    let result = rt.block_on(run(None, rx, || {
        set(
            &h,
            ServiceState::Running,
            ServiceControlAccept::STOP | ServiceControlAccept::PRESHUTDOWN,
            0,
            Duration::default(),
        );
    }));
    set(
        &h,
        ServiceState::StopPending,
        ServiceControlAccept::empty(),
        0,
        Duration::from_secs(30),
    );
    rt.shutdown_timeout(Duration::from_secs(10));
    // A non-zero exit code makes the SCM apply the recovery actions.
    let code = if result.is_ok() { 0 } else { 1 };
    set(
        &h,
        ServiceState::Stopped,
        ServiceControlAccept::empty(),
        code,
        Duration::default(),
    );
    result
}
