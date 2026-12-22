# SPDX-License-Identifier: Apache-2.0
# macOS sensor: user-space daemon, Rust core library, Swift package, Xcode
# project.

ROOT := $(abspath ../..)
CARGO_TARGET ?= $(ROOT)/target
LIB := libundenia_sensor_macos.a

BIN := undenia-sensor-macos

.PHONY: daemon rust test build project clean

# Universal binary of the user-space sensor daemon (the released sensor),
# installed by the package as /Library/Application Support/Undenia/bin/undenia-sensor.
daemon:
	cargo build --manifest-path $(ROOT)/Cargo.toml --locked --release -p undenia-sensor-macos --bin $(BIN) --target aarch64-apple-darwin
	cargo build --manifest-path $(ROOT)/Cargo.toml --locked --release -p undenia-sensor-macos --bin $(BIN) --target x86_64-apple-darwin
	mkdir -p build/daemon
	lipo -create -output build/daemon/undenia-sensor \
		$(CARGO_TARGET)/aarch64-apple-darwin/release/$(BIN) \
		$(CARGO_TARGET)/x86_64-apple-darwin/release/$(BIN)

# Universal static library of the core bridge (Endpoint Security extension,
# not shipped).
rust:
	cargo build --manifest-path $(ROOT)/Cargo.toml --locked --release -p undenia-sensor-macos --lib --target aarch64-apple-darwin
	cargo build --manifest-path $(ROOT)/Cargo.toml --locked --release -p undenia-sensor-macos --lib --target x86_64-apple-darwin
	mkdir -p build/rust
	lipo -create -output build/rust/$(LIB) \
		$(CARGO_TARGET)/aarch64-apple-darwin/release/$(LIB) \
		$(CARGO_TARGET)/x86_64-apple-darwin/release/$(LIB)

test:
	swift test

build: rust
	swift build -c release

project:
	xcodegen generate

clean:
	rm -rf build .build Undenia.xcodeproj
