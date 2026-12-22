// swift-tools-version:5.9
// SPDX-License-Identifier: Apache-2.0
//
// Swift side of the Undenia sensor for macOS.
//
// - UndeniaCore: platform-independent logic (observation encoding,
//   protection policy, sealed secrets, activation state), unit-tested.
// - UndeniaEndpointSecurity: the Endpoint Security client and the bridge to
//   the Rust core (libundenia_sensor_macos.a, built by `make rust`).
// - The app bundle (host app + system extension) is described in
//   project.yml (XcodeGen) and uses these libraries.

import PackageDescription

let package = Package(
    name: "UndeniaSensor",
    platforms: [.macOS(.v13)],
    products: [
        .library(name: "UndeniaCore", targets: ["UndeniaCore"]),
        .library(name: "UndeniaEndpointSecurity", targets: ["UndeniaEndpointSecurity"]),
    ],
    targets: [
        .target(
            name: "UndeniaCore",
            path: "Sources/UndeniaCore"
        ),
        .systemLibrary(
            name: "CUndeniaSensor",
            path: "Sources/CUndeniaSensor"
        ),
        .target(
            name: "UndeniaEndpointSecurity",
            dependencies: ["UndeniaCore", "CUndeniaSensor"],
            path: "Sources/UndeniaEndpointSecurity",
            linkerSettings: [
                .linkedLibrary("EndpointSecurity"),
                // Universal static library produced by `make rust`.
                .unsafeFlags(["-L", "build/rust"]),
            ]
        ),
        .testTarget(
            name: "UndeniaCoreTests",
            dependencies: ["UndeniaCore"],
            path: "Tests/UndeniaCoreTests"
        ),
    ]
)
