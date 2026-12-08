// SPDX-License-Identifier: Apache-2.0

//! Generates the gRPC transport code from `spec/proto` with a pure-Rust
//! protobuf compiler, so that building the sensor needs no `protoc`.

fn main() -> Result<(), Box<dyn std::error::Error>> {
    let proto_root = "../../spec/proto";
    let proto = "../../spec/proto/undenia/v1/event.proto";
    println!("cargo:rerun-if-changed={proto}");
    let fds = protox::compile([proto], [proto_root])?;
    tonic_prost_build::configure()
        .build_client(true)
        // The server side is only used by tests and by local ingestion
        // endpoints (community mode); it is cheap to generate.
        .build_server(true)
        .compile_fds(fds)?;
    Ok(())
}
