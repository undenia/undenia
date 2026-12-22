// SPDX-License-Identifier: Apache-2.0

//! The Undenia verifier for WebAssembly.
//!
//! Everything runs locally in the browser: the export is never uploaded.
//!
//! ```js
//! import init, { verify } from "./undenia_verify_wasm.js";
//! await init();
//! const report = JSON.parse(verify(exportText, keysJsonOrUndefined));
//! ```

#![forbid(unsafe_code)]

use serde_json::{json, Value};
use undenia_format::{verify_export, TrustedKeys, VerifyOptions, MAX_LINE_BYTES};
use wasm_bindgen::prelude::wasm_bindgen;

/// Largest export accepted in the browser (256 MiB).
pub const MAX_EXPORT_BYTES: usize = 256 << 20;

/// Verifies an export given as text. Returns the report as JSON.
///
/// `keys` is the optional keys file
/// (`{"sensors": {"<uuid>": ["<base64url key>"]}}`). On an input error the
/// result is `{"format": …, "status": "error", "error": "…"}`.
#[wasm_bindgen]
pub fn verify(export: &str, keys: Option<String>) -> String {
    verify_json(export.as_bytes(), keys.as_deref())
}

/// Same as [`verify`], for raw bytes (no UTF-8 decoding by the caller).
#[wasm_bindgen(js_name = verifyBytes)]
pub fn verify_bytes(export: &[u8], keys: Option<String>) -> String {
    verify_json(export, keys.as_deref())
}

/// Version of the verifier.
#[wasm_bindgen]
pub fn version() -> String {
    env!("CARGO_PKG_VERSION").to_owned()
}

fn error(msg: &str) -> String {
    json!({
        "format": undenia_format::verify::REPORT_FORMAT,
        "status": "error",
        "error": msg,
    })
    .to_string()
}

/// Platform-independent implementation of [`verify`].
pub fn verify_json(export: &[u8], keys: Option<&str>) -> String {
    if export.len() > MAX_EXPORT_BYTES {
        return error("the export is larger than 256 MiB; use the command-line verifier");
    }
    let trusted_keys = match keys.map(str::trim).filter(|k| !k.is_empty()) {
        None => None,
        Some(k) if k.len() > MAX_LINE_BYTES => return error("the keys file is too large"),
        Some(k) => match TrustedKeys::from_json(k.as_bytes()) {
            Ok(t) => Some(t),
            Err(e) => return error(&format!("invalid keys file: {e}")),
        },
    };
    let opts = VerifyOptions {
        trusted_keys,
        ..VerifyOptions::default()
    };
    match verify_export(export, opts) {
        Ok(report) => match serde_json::to_value(&report) {
            Ok(Value::Object(m)) => Value::Object(m).to_string(),
            _ => error("internal error while encoding the report"),
        },
        Err(e) => error(&e.to_string()),
    }
}

#[cfg(test)]
mod tests {
    #![allow(clippy::unwrap_used)]
    use super::*;

    fn parse(s: &str) -> Value {
        serde_json::from_str(s).unwrap()
    }

    #[test]
    fn empty_export_is_incomplete() {
        let r = parse(&verify("", None));
        assert_eq!(r["status"], "incomplete");
        assert_eq!(r["format"], "undenia-verify-report/1");
    }

    #[test]
    fn bad_keys_is_error() {
        let r = parse(&verify("", Some("{".into())));
        assert_eq!(r["status"], "error");
        let r = parse(&verify_bytes(b"", Some("  ".into())));
        assert_eq!(r["status"], "incomplete");
        assert_eq!(r["key_source"], "embedded");
        let r = parse(&verify_json(b"", Some(r#"{"v":2,"sensors":{}}"#)));
        assert_eq!(r["key_source"], "pinned");
        // Version 1 keys files have no validity periods.
        let r = parse(&verify_json(b"", Some(r#"{"sensors":{}}"#)));
        assert_eq!(r["key_source"], "pinned_legacy");
        assert_eq!(version(), env!("CARGO_PKG_VERSION"));
    }

    #[test]
    fn malformed_is_tampered() {
        let r = parse(&verify("{\"v\":1}\n", None));
        assert_eq!(r["status"], "tampered");
        assert_eq!(r["findings"][0]["code"], "malformed_line");
        assert_eq!(r["findings"][0]["line"], 1);
    }

    /// A version 1 keys file of exactly `len` bytes (inner padding: the
    /// keys text is trimmed before the size check).
    fn keys_of_len(len: usize) -> String {
        let (head, tail) = ("{\"sensors\":", "{}}");
        format!("{head}{}{tail}", " ".repeat(len - head.len() - tail.len()))
    }

    #[test]
    fn keys_size_limit_is_exact() {
        let r = parse(&verify_json(b"", Some(&keys_of_len(MAX_LINE_BYTES))));
        assert_eq!(r["key_source"], "pinned_legacy");
        let r = parse(&verify_json(b"", Some(&keys_of_len(MAX_LINE_BYTES + 1))));
        assert_eq!(r["status"], "error");
        assert_eq!(r["error"], "the keys file is too large");
    }

    #[test]
    fn export_size_limit_is_exact() {
        // Zeroed allocations are not touched until read.
        let over = vec![0u8; MAX_EXPORT_BYTES + 1];
        let r = parse(&verify_json(&over, None));
        assert_eq!(r["status"], "error");
        drop(over);
        // At the limit the export is read: one oversized line.
        let at = vec![0u8; MAX_EXPORT_BYTES];
        let r = parse(&verify_json(&at, None));
        assert_eq!(r["status"], "tampered");
        assert_eq!(r["findings"][0]["code"], "line_too_long");
    }
}
