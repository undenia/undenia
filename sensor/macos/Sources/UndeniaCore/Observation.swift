// SPDX-License-Identifier: Apache-2.0

import Foundation

/// What a process did to a file.
public enum FileAction: String, Sendable, Equatable {
    case open, write, delete, rename
}

/// One observation of the Endpoint Security client, sent to the Rust core
/// as one JSON object (schema: `sensor/macos/core-ffi/src/observation.rs`).
public enum Observation: Equatable, Sendable {
    case exec(timeNs: UInt64, pid: UInt32, ppid: UInt32?, uid: UInt32, path: String,
              argv: [String], argvTruncated: Bool, cwd: String?, preexisting: Bool)
    case fork(timeNs: UInt64, pid: UInt32, childPid: UInt32)
    case exit(timeNs: UInt64, pid: UInt32, code: Int32?)
    case file(timeNs: UInt64, pid: UInt32, action: FileAction, path: String, newPath: String?)
    case signal(timeNs: UInt64, senderPid: UInt32, targetPid: UInt32, signal: Int32)

    /// JSON encoding understood by the core bridge. Only the members of the
    /// observation's type are written (the core rejects unknown members).
    public func encoded() throws -> Data {
        var o: [String: Any] = [:]
        switch self {
        case let .exec(t, pid, ppid, uid, path, argv, truncated, cwd, preexisting):
            o = ["type": "exec", "time_ns": t, "pid": pid, "uid": uid, "path": path,
                 "argv": argv, "argv_truncated": truncated, "preexisting": preexisting]
            if let ppid { o["ppid"] = ppid }
            if let cwd { o["cwd"] = cwd }
        case let .fork(t, pid, child):
            o = ["type": "fork", "time_ns": t, "pid": pid, "child_pid": child]
        case let .exit(t, pid, code):
            o = ["type": "exit", "time_ns": t, "pid": pid]
            if let code { o["code"] = code }
        case let .file(t, pid, action, path, newPath):
            o = ["type": "file", "time_ns": t, "pid": pid, "action": action.rawValue, "path": path]
            if let newPath { o["new_path"] = newPath }
        case let .signal(t, sender, target, signal):
            o = ["type": "signal", "time_ns": t, "sender_pid": sender, "target_pid": target, "signal": signal]
        }
        return try JSONSerialization.data(withJSONObject: o, options: [.sortedKeys])
    }
}

/// Bounds applied to argument lists before encoding (the core applies the
/// same bounds again).
public enum ArgvBounds {
    public static let maxArgs = 1024
    public static let maxBytes = 64 * 1024

    /// Keeps arguments within the bounds; returns them and whether some were
    /// dropped or cut.
    public static func apply(_ args: [String]) -> ([String], Bool) {
        var out: [String] = []
        var total = 0
        var truncated = false
        for a in args {
            if out.count >= maxArgs || total >= maxBytes {
                truncated = true
                break
            }
            let room = maxBytes - total
            var s = a
            if s.utf8.count > room {
                truncated = true
                s = String(decoding: s.utf8.prefix(room), as: UTF8.self)
                // Decoding may add replacement characters for a cut sequence.
                while s.utf8.count > room { s.removeLast() }
            }
            total += s.utf8.count
            out.append(s)
        }
        return (out, truncated)
    }
}

/// Wall-clock time in Unix nanoseconds from a `timespec`.
public func unixNanos(seconds: Int, nanoseconds: Int) -> UInt64 {
    guard seconds >= 0, nanoseconds >= 0 else { return 0 }
    let (s, o1) = UInt64(seconds).multipliedReportingOverflow(by: 1_000_000_000)
    let (t, o2) = s.addingReportingOverflow(UInt64(nanoseconds))
    return (o1 || o2) ? UInt64.max : t
}
