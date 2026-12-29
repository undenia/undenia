// SPDX-License-Identifier: Apache-2.0

//! `undenia-sensor.exe`: the Undenia sensor for Windows.
//!
//! ```text
//! undenia-sensor.exe service              run under the Service Control Manager
//! undenia-sensor.exe run [--config PATH]  run in the console (diagnostics)
//! undenia-sensor.exe check [--config PATH]
//! undenia-sensor.exe pubkey [--config PATH]
//! undenia-sensor.exe enroll --url URL --token-file PATH|-  (administrator)
//! ```

#![cfg_attr(not(windows), forbid(unsafe_code))]

#[cfg(windows)]
fn main() -> std::process::ExitCode {
    undenia_sensor_windows::windows::cli::main()
}

#[cfg(not(windows))]
fn main() -> std::process::ExitCode {
    eprintln!("undenia-sensor (Windows build) only runs on Windows");
    std::process::ExitCode::FAILURE
}
