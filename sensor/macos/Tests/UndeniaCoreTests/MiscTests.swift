// SPDX-License-Identifier: Apache-2.0

import XCTest
@testable import UndeniaCore

final class MiscTests: XCTestCase {
    func testActivationTransitions() {
        var s = ActivationState.idle
        s = s.next(.needsUserApproval)
        XCTAssertEqual(s, .idle, "ignored out of order")
        s = s.next(.submit)
        XCTAssertEqual(s, .requested)
        s = s.next(.needsUserApproval)
        XCTAssertEqual(s, .awaitingUserApproval)
        s = s.next(.completed(rebootRequired: false))
        XCTAssertEqual(s, .activated)
        XCTAssertEqual(s.summaryKey, "status.activated")
        XCTAssertEqual(ActivationState.requested.next(.completed(rebootRequired: true)), .willCompleteAfterReboot)
        let f = ActivationState.requested.next(.failed("denied"))
        XCTAssertEqual(f.failureDetail, "denied")
        XCTAssertEqual(f.next(.submit), .requested)
    }

    func testReplacement() {
        XCTAssertTrue(shouldReplace(existing: "0.1.0", new: "0.2.0"))
        XCTAssertTrue(shouldReplace(existing: "1.9", new: "1.10"))
        XCTAssertFalse(shouldReplace(existing: "1.0.0", new: "1.0"))
        XCTAssertFalse(shouldReplace(existing: "2.0.0", new: "1.9.9"))
    }

    func testProcArgs() {
        var d = Data()
        var argc: Int32 = 2
        d.append(Data(bytes: &argc, count: 4))
        d.append(Data("/usr/local/bin/claude\0\0\0\0claude\0-p\0HOME=/Users/a\0".utf8))
        let parsed = ProcArgs.parse(d)
        XCTAssertEqual(parsed?.executable, "/usr/local/bin/claude")
        XCTAssertEqual(parsed?.argv, ["claude", "-p"])
        XCTAssertNil(ProcArgs.parse(Data([1, 2])))
        var bad = Data()
        var neg: Int32 = -1
        bad.append(Data(bytes: &neg, count: 4))
        XCTAssertNil(ProcArgs.parse(bad))
        var unterminated = Data()
        var one: Int32 = 1
        unterminated.append(Data(bytes: &one, count: 4))
        unterminated.append(Data("/bin/x".utf8))
        XCTAssertNil(ProcArgs.parse(unterminated))
    }

    func testSettings() {
        let s = ExtensionSettings(dictionary: [
            "RequireSecureEnclave": true,
            "ConfigPath": "relative.toml",
            "MutedPathPrefixes": ["/opt/", "bad"],
            "AdditionalProtectedPrefixes": ["/opt/undenia/"],
        ])
        XCTAssertTrue(s.requireSecureEnclave)
        XCTAssertEqual(s.configPath, ExtensionSettings().configPath, "relative paths are ignored")
        XCTAssertEqual(s.mutedPathPrefixes, ["/opt/"])
        XCTAssertTrue(s.protectedPrefixes.contains("/opt/undenia/"))
    }
}
