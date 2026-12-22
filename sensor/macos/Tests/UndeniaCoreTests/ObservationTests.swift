// SPDX-License-Identifier: Apache-2.0

import XCTest
@testable import UndeniaCore

final class ObservationTests: XCTestCase {
    private func json(_ o: Observation) throws -> [String: Any] {
        try XCTUnwrap(JSONSerialization.jsonObject(with: o.encoded()) as? [String: Any])
    }

    func testExecMatchesCoreSchema() throws {
        let j = try json(.exec(timeNs: 5, pid: 10, ppid: 1, uid: 501, path: "/usr/local/bin/claude",
                               argv: ["claude", "-p"], argvTruncated: false, cwd: "/Users/a", preexisting: false))
        XCTAssertEqual(j["type"] as? String, "exec")
        XCTAssertEqual(j["time_ns"] as? UInt64, 5)
        XCTAssertEqual(j["ppid"] as? UInt32, 1)
        XCTAssertEqual(j["argv"] as? [String], ["claude", "-p"])
        XCTAssertEqual(Set(j.keys), ["type", "time_ns", "pid", "ppid", "uid", "path", "argv", "argv_truncated", "cwd", "preexisting"])
        let k = try json(.exec(timeNs: 5, pid: 10, ppid: nil, uid: 0, path: "/x", argv: [], argvTruncated: false, cwd: nil, preexisting: true))
        XCTAssertNil(k["ppid"])
        XCTAssertNil(k["cwd"])
    }

    func testOtherTypes() throws {
        XCTAssertEqual(Set(try json(.fork(timeNs: 1, pid: 2, childPid: 3)).keys), ["type", "time_ns", "pid", "child_pid"])
        XCTAssertNil(try json(.exit(timeNs: 1, pid: 2, code: nil))["code"])
        XCTAssertEqual(try json(.exit(timeNs: 1, pid: 2, code: 7))["code"] as? Int32, 7)
        let r = try json(.file(timeNs: 1, pid: 2, action: .rename, path: "/a", newPath: "/b"))
        XCTAssertEqual(r["action"] as? String, "rename")
        XCTAssertEqual(r["new_path"] as? String, "/b")
        XCTAssertNil(try json(.file(timeNs: 1, pid: 2, action: .open, path: "/a", newPath: nil))["new_path"])
        XCTAssertEqual(Set(try json(.signal(timeNs: 1, senderPid: 2, targetPid: 3, signal: 9)).keys),
                       ["type", "time_ns", "sender_pid", "target_pid", "signal"])
    }

    func testArgvBounds() {
        let (a, t) = ArgvBounds.apply(Array(repeating: "x", count: ArgvBounds.maxArgs + 5))
        XCTAssertEqual(a.count, ArgvBounds.maxArgs)
        XCTAssertTrue(t)
        let (b, u) = ArgvBounds.apply([String(repeating: "é", count: ArgvBounds.maxBytes)])
        XCTAssertTrue(u)
        XCTAssertLessThanOrEqual(b.reduce(0) { $0 + $1.utf8.count }, ArgvBounds.maxBytes)
        XCTAssertFalse(ArgvBounds.apply(["a", "b"]).1)
    }

    func testUnixNanos() {
        XCTAssertEqual(unixNanos(seconds: 2, nanoseconds: 5), 2_000_000_005)
        XCTAssertEqual(unixNanos(seconds: -1, nanoseconds: 0), 0)
        XCTAssertEqual(unixNanos(seconds: Int.max, nanoseconds: 0), UInt64.max)
    }
}
