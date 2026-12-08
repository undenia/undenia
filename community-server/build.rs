// SPDX-License-Identifier: Apache-2.0

//! Build script:
//! - generates the gRPC transport code from `spec/proto` with a pure-Rust
//!   protobuf compiler, so building needs no `protoc` binary;
//! - stages the web interface (`web/dist`, built with `npm run build`) for
//!   embedding, or a placeholder page when it has not been built.

use std::fs;
use std::path::{Path, PathBuf};

fn copy_dir(from: &Path, to: &Path) -> std::io::Result<()> {
    fs::create_dir_all(to)?;
    for entry in fs::read_dir(from)? {
        let entry = entry?;
        let target = to.join(entry.file_name());
        if entry.file_type()?.is_dir() {
            copy_dir(&entry.path(), &target)?;
        } else {
            fs::copy(entry.path(), target)?;
        }
    }
    Ok(())
}

fn main() -> Result<(), Box<dyn std::error::Error>> {
    let proto_root = "../spec/proto";
    let file = "undenia/v1/event.proto";
    println!("cargo:rerun-if-changed={proto_root}/{file}");
    let fds = protox::compile([file], [proto_root])?;
    tonic_prost_build::configure()
        .build_server(true)
        .build_client(true)
        .build_transport(false)
        .compile_fds(fds)?;

    let out = PathBuf::from(std::env::var("OUT_DIR")?).join("web");
    let dist = Path::new("web/dist");
    println!("cargo:rerun-if-changed=web/dist");
    if out.exists() {
        fs::remove_dir_all(&out)?;
    }
    if dist.join("index.html").exists() {
        copy_dir(dist, &out)?;
    } else {
        println!("cargo:warning=web/dist is missing: run `npm ci && npm run build` in community-server/web to embed the interface");
        fs::create_dir_all(&out)?;
        fs::write(
            out.join("index.html"),
            "<!doctype html><html lang=\"en\"><head><meta charset=\"utf-8\"><title>Undenia</title></head>\
             <body><p>The web interface was not built into this binary. The API is available under /v1.</p></body></html>\n",
        )?;
    }
    Ok(())
}
