// SPDX-License-Identifier: Apache-2.0

import XCTest
@testable import UndeniaCore

final class ProtectionPolicyTests: XCTestCase {
    let policy = ProtectionPolicy(
        protectedPrefixes: ["/Library/Application Support/Undenia/", "/Applications/Undenia.app/"],
        sensorPid: 500)
    let agent = ProtectionPolicy.Requester(pid: 42, isPlatformBinary: false, signingId: "bad")
    let sensor = ProtectionPolicy.Requester(pid: 500, isPlatformBinary: false, signingId: "com.undenia.sensor.extension")
    let installer = ProtectionPolicy.Requester(pid: 77, isPlatformBinary: true, signingId: "com.apple.installd")
    let fakeInstaller = ProtectionPolicy.Requester(pid: 78, isPlatformBinary: false, signingId: "com.apple.installd")

    func testProtectedPaths() {
        XCTAssertTrue(policy.isProtected("/Library/Application Support/Undenia/state/keys/sensor.key.sealed"))
        XCTAssertTrue(policy.isProtected("/Library/Application Support/Undenia"))
        XCTAssertTrue(policy.isProtected("/library/application support/UNDENIA/config.toml"))
        XCTAssertFalse(policy.isProtected("/Library/Application Support/UndeniaX/a"))
        XCTAssertFalse(policy.isProtected("/tmp/x"))
    }

    func testModifications() {
        let key = "/Library/Application Support/Undenia/state/keys/sensor.key.sealed"
        XCTAssertEqual(policy.modification(of: [key], by: agent), .deny)
        XCTAssertEqual(policy.modification(of: [key], by: sensor), .allow)
        XCTAssertEqual(policy.modification(of: ["/tmp/a", key], by: agent), .deny, "rename onto a protected file")
        XCTAssertEqual(policy.modification(of: ["/tmp/a", "/tmp/b"], by: agent), .allow)
        // Apple installers may update the app bundle, never the data folder.
        XCTAssertEqual(policy.modification(of: ["/Applications/Undenia.app/Contents/Info.plist"], by: installer), .allow)
        XCTAssertEqual(policy.modification(of: [key], by: installer), .deny)
        XCTAssertEqual(policy.modification(of: ["/Applications/Undenia.app/Contents/Info.plist"], by: fakeInstaller), .deny)
    }

    func testOpenFlags() {
        let cfg = "/Library/Application Support/Undenia/config.toml"
        let w = UInt32(FWRITE_FLAG)
        XCTAssertEqual(policy.openFlags(path: cfg, requested: 0x1, by: agent), UInt32.max, "read is allowed")
        XCTAssertEqual(policy.openFlags(path: cfg, requested: w | 0x1, by: agent) & w, 0)
        XCTAssertEqual(policy.openFlags(path: cfg, requested: w, by: sensor), UInt32.max)
        XCTAssertEqual(policy.openFlags(path: "/tmp/x", requested: w, by: agent), UInt32.max)
        XCTAssertEqual(policy.openFlags(path: cfg, requested: UInt32(O_TRUNC_FLAG), by: agent) & UInt32(O_TRUNC_FLAG), 0)
    }

    func testSignals() {
        XCTAssertEqual(policy.signal(9, from: 42, to: 500), .deny)
        XCTAssertEqual(policy.signal(15, from: 42, to: 500), .deny)
        XCTAssertEqual(policy.signal(15, from: 1, to: 500), .allow, "launchd stops the extension")
        XCTAssertEqual(policy.signal(15, from: 500, to: 500), .allow)
        XCTAssertEqual(policy.signal(0, from: 42, to: 500), .allow, "existence probe")
        XCTAssertEqual(policy.signal(9, from: 42, to: 43), .allow)
    }
}
