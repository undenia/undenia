// SPDX-License-Identifier: Apache-2.0

//! The verifier must never panic, whatever the input.

#![no_main]

use libfuzzer_sys::fuzz_target;
use undenia_format::{verify_export, VerifyOptions};

fuzz_target!(|data: &[u8]| {
    let report = verify_export(data, VerifyOptions::default()).expect("in-memory input cannot fail");
    let _ = report.exit_code();
});
