# SPDX-License-Identifier: Apache-2.0
# macOS sensor: Rust core library, Swift package, Xcode project.

ROOT := $(abspath ../..)
CARGO_TARGET ?= $(ROOT)/target
LIB := libundenia_sensor_macos.a

.PHONY: rust test build project clean

# Universal static library of the core bridge.
rust:
	cargo build --manifest-path $(ROOT)/Cargo.toml --locked --release -p undenia-sensor-macos --target aarch64-apple-darwin
	cargo build --manifest-path $(ROOT)/Cargo.toml --locked --release -p undenia-sensor-macos --target x86_64-apple-darwin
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
