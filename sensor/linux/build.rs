// SPDX-License-Identifier: Apache-2.0

//! With the `embed-bpf` feature, copies the eBPF object named by
//! `UNDENIA_EBPF_OBJECT` into the build so that the binary carries it (and
//! its signature covers it). Build the object with `scripts/build-ebpf.sh`.

use std::path::PathBuf;

fn main() -> Result<(), Box<dyn std::error::Error>> {
    println!("cargo:rerun-if-env-changed=UNDENIA_EBPF_OBJECT");
    println!("cargo::rustc-check-cfg=cfg(undenia_embedded_bpf)");
    if std::env::var_os("CARGO_FEATURE_EMBED_BPF").is_none() {
        return Ok(());
    }
    let Some(src) = std::env::var_os("UNDENIA_EBPF_OBJECT").map(PathBuf::from) else {
        // `cargo build --all-features` (CI) without an object: build a
        // binary that loads the object from disk, and say so.
        println!(
            "cargo:warning=embed-bpf: UNDENIA_EBPF_OBJECT not set, the binary will load the eBPF object from [platform] bpf_object"
        );
        return Ok(());
    };
    println!("cargo:rerun-if-changed={}", src.display());
    let out =
        PathBuf::from(std::env::var_os("OUT_DIR").ok_or("OUT_DIR")?).join("undenia-sensor.bpf.o");
    std::fs::copy(&src, &out)?;
    println!("cargo:rustc-cfg=undenia_embedded_bpf");
    Ok(())
}
