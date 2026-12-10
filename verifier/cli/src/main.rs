// SPDX-License-Identifier: Apache-2.0

//! `undenia-verify`: checks an Undenia export offline.
//!
//! Exit codes: 0 intact, 1 incomplete, 2 tampered, 3 input error.

#![forbid(unsafe_code)]

use std::fmt::Write as _;
use std::fs::File;
use std::io::{self, BufReader, Read, Write};
use std::path::PathBuf;
use std::process::ExitCode;

use clap::Parser;
use undenia_format::verify::{GapKind, DEFAULT_MAX_FINDINGS};
use undenia_format::{
    verify_reader, PublicKey, Receipts, Report, Severity, Status, TrustedKeys, VerifyOptions,
    MAX_LINE_BYTES,
};

const EXIT_INPUT_ERROR: u8 = 3;

/// Verify an Undenia evidence export (JSON Lines) without trusting anyone.
#[derive(Debug, Parser)]
#[command(name = "undenia-verify", version, about, long_about = None)]
struct Cli {
    /// Export to verify (JSON Lines). Use `-` for standard input.
    export: PathBuf,

    /// Registered sensor keys with their validity periods:
    /// {"v": 2, "sensors": {"<sensor uuid>": [{"key": "<base64url>", "from_seq": 0, "until_seq": null}, ...]}}
    /// (version 1, {"sensors": {"<uuid>": ["<key>", ...]}}, is still read).
    /// Without it, signatures are only checked against the keys embedded in the export.
    #[arg(long, value_name = "KEYS_JSON")]
    keys: Option<PathBuf>,

    /// Print the report as JSON.
    #[arg(long)]
    json: bool,

    /// Maximum number of findings listed (all are counted).
    #[arg(long, value_name = "N", default_value_t = DEFAULT_MAX_FINDINGS)]
    max_findings: usize,

    /// Platform receipts (JSON Lines, SPEC §7): an export that ends before
    /// what a receipt says was stored is tampered. Requires --platform-key.
    #[arg(long, value_name = "RECEIPTS_JSONL", requires = "platform_key")]
    receipts: Option<PathBuf>,

    /// The platform's Ed25519 public key (base64url), obtained out of band,
    /// that must have signed every receipt.
    #[arg(long, value_name = "BASE64URL", requires = "receipts")]
    platform_key: Option<String>,
}

/// Largest receipts file read.
const MAX_RECEIPTS_BYTES: u64 = 64 << 20;

fn read_receipts(cli: &Cli) -> Result<Option<Receipts>, String> {
    let (Some(path), Some(key)) = (&cli.receipts, &cli.platform_key) else {
        return Ok(None);
    };
    let key =
        PublicKey::from_b64(key.trim()).map_err(|e| format!("invalid --platform-key: {e}"))?;
    let file = File::open(path)
        .map_err(|e| format!("cannot open receipts file {}: {e}", path.display()))?;
    let mut buf = Vec::new();
    file.take(MAX_RECEIPTS_BYTES + 1)
        .read_to_end(&mut buf)
        .map_err(|e| format!("cannot read receipts file {}: {e}", path.display()))?;
    if buf.len() as u64 > MAX_RECEIPTS_BYTES {
        return Err(format!(
            "receipts file {} is larger than {MAX_RECEIPTS_BYTES} bytes",
            path.display()
        ));
    }
    Receipts::from_jsonl(&buf, key)
        .map(Some)
        .map_err(|e| format!("invalid receipts file {}: {e}", path.display()))
}

fn main() -> ExitCode {
    let cli = match Cli::try_parse() {
        Ok(c) => c,
        Err(e) => {
            let code = if e.use_stderr() { EXIT_INPUT_ERROR } else { 0 };
            // Printing help or an error can only fail if stdout/stderr is closed.
            let _ = e.print();
            return ExitCode::from(code);
        }
    };
    match run(&cli) {
        Ok(code) => ExitCode::from(code),
        Err(msg) => {
            let _ = writeln!(io::stderr(), "undenia-verify: error: {msg}");
            ExitCode::from(EXIT_INPUT_ERROR)
        }
    }
}

fn read_keys(path: &PathBuf) -> Result<TrustedKeys, String> {
    let file =
        File::open(path).map_err(|e| format!("cannot open keys file {}: {e}", path.display()))?;
    let mut buf = Vec::new();
    let limit = u64::try_from(MAX_LINE_BYTES).unwrap_or(u64::MAX) + 1;
    file.take(limit)
        .read_to_end(&mut buf)
        .map_err(|e| format!("cannot read keys file {}: {e}", path.display()))?;
    if buf.len() > MAX_LINE_BYTES {
        return Err(format!(
            "keys file {} is larger than {MAX_LINE_BYTES} bytes",
            path.display()
        ));
    }
    TrustedKeys::from_json(&buf).map_err(|e| format!("invalid keys file {}: {e}", path.display()))
}

fn run(cli: &Cli) -> Result<u8, String> {
    let trusted_keys = cli.keys.as_ref().map(read_keys).transpose()?;
    let receipts = read_receipts(cli)?;
    let opts = VerifyOptions {
        trusted_keys,
        max_findings: cli.max_findings,
        receipts,
    };
    let report = if cli.export.as_os_str() == "-" {
        verify_reader(io::stdin().lock(), opts)
    } else {
        let f = File::open(&cli.export)
            .map_err(|e| format!("cannot open {}: {e}", cli.export.display()))?;
        if f.metadata().map(|m| m.is_dir()).unwrap_or(false) {
            return Err(format!("{} is a directory", cli.export.display()));
        }
        verify_reader(BufReader::with_capacity(1 << 16, f), opts)
    }
    .map_err(|e| e.to_string())?;

    if report.events == 0 && report.checkpoints == 0 && report.tampered_findings == 0 {
        return Err("the export contains no events or checkpoints".into());
    }

    let out = if cli.json {
        let mut s = serde_json::to_string_pretty(&report).map_err(|e| e.to_string())?;
        s.push('\n');
        s
    } else {
        human(&report, cli.keys.is_some())
    };
    io::stdout()
        .lock()
        .write_all(out.as_bytes())
        .map_err(|e| format!("cannot write output: {e}"))?;
    // exit_code() is always 0, 1 or 2.
    Ok(u8::try_from(report.exit_code()).unwrap_or(EXIT_INPUT_ERROR))
}

fn range(from: u64, to: u64) -> String {
    if from == to {
        format!("{from}")
    } else {
        format!("{from} to {to}")
    }
}

/// Human-readable report. Every string from the export was sanitized by the
/// library, so it cannot inject terminal control sequences.
fn human(r: &Report, pinned: bool) -> String {
    let mut s = String::new();
    let verdict = match r.status {
        Status::Intact => "INTACT: every event is present, linked and signed",
        Status::Incomplete => {
            "INCOMPLETE: nothing was forged, but some evidence is missing or unsigned"
        }
        Status::Tampered => "TAMPERED: the export was modified",
    };
    let _ = writeln!(s, "{verdict}");
    if let Some(f) = r.first_tampered() {
        let _ = writeln!(s, "First problem: {}", f.message);
    }
    let _ = writeln!(
        s,
        "\nRead {} lines: {} events, {} checkpoints, {} sensor(s).",
        r.lines,
        r.events,
        r.checkpoints,
        r.sensors.len()
    );
    for sr in &r.sensors {
        let _ = writeln!(s, "\nSensor {}", sr.sensor);
        match (sr.first_seq, sr.last_seq) {
            (Some(a), Some(b)) => {
                let _ = writeln!(s, "  events:      {} (seq {})", sr.events, range(a, b));
                if a > 0 && !sr.gaps.iter().any(|g| g.from == 0) {
                    let _ = writeln!(
                        s,
                        "  starts at:   seq {a}, anchored by a checkpoint (earlier events are not in this export)"
                    );
                }
            }
            _ => {
                let _ = writeln!(s, "  events:      none");
            }
        }
        let _ = writeln!(
            s,
            "  signed up to: {}",
            sr.last_signed_seq
                .map_or("nothing".to_string(), |x| format!("seq {x}"))
        );
        let _ = writeln!(s, "  checkpoints: {}", sr.checkpoints);
        for k in &sr.keys {
            let _ = writeln!(s, "  key:         {k}");
        }
        for g in &sr.gaps {
            let kind = match g.kind {
                GapKind::Anchored => "REMOVED between signed segments (unexplained deletion)",
                GapKind::Declared => "lost, declared by the sensor",
                GapKind::Undeclared => "DELETED (not declared)",
            };
            let _ = writeln!(s, "  gap:         seq {} {kind}", range(g.from, g.to));
        }
        for d in &sr.declared_gaps {
            let _ = writeln!(
                s,
                "  sensor.gap:  seq {} lost ({}){}",
                range(d.from, d.to),
                d.reason,
                if d.signed {
                    ""
                } else {
                    ", declaration not signed"
                }
            );
        }
        for u in &sr.unsigned {
            let _ = writeln!(s, "  unsigned:    seq {}", range(u.from, u.to));
        }
        if sr.best_effort_events > 0 {
            let _ = writeln!(
                s,
                "  capture:     PARTIAL: {} event(s) from a best-effort capture that can miss events",
                sr.best_effort_events
            );
        }
    }
    if !r.findings.is_empty() {
        let _ = writeln!(s, "\nFindings:");
        for f in &r.findings {
            let sev = match f.severity {
                Severity::Tampered => "tampered",
                Severity::Incomplete => "incomplete",
                Severity::Info => "info",
            };
            let line = f.line.map_or(String::new(), |l| format!("line {l}: "));
            let code = serde_json::to_value(f.code)
                .ok()
                .and_then(|v| v.as_str().map(str::to_owned))
                .unwrap_or_default();
            let _ = writeln!(s, "  [{sev}] {line}{code}: {}", f.message);
        }
        if r.findings_omitted > 0 {
            let _ = writeln!(s, "  … and {} more", r.findings_omitted);
        }
    }
    if r.sensors.iter().any(|x| x.best_effort_events > 0) {
        let _ = writeln!(
            s,
            "\nNote: some events come from a best-effort capture (for example the macOS \
             sensor without Endpoint Security). They are authentic, but the sensor may have \
             missed other activity without recording a gap: do not read this export as a \
             complete record of that activity."
        );
    }
    if r.key_source == "pinned_legacy" {
        let _ = writeln!(
            s,
            "\nNote: the keys file (version 1) has no validity periods: a key retired by a \
             rotation that is not in this export would still be accepted. Use a version 2 \
             keys file."
        );
    }
    if !pinned {
        let _ = writeln!(
            s,
            "\nNote: signatures were checked against the keys embedded in the export. \
             Pass --keys with the sensors' registered keys to prove who signed them."
        );
    }
    s
}
