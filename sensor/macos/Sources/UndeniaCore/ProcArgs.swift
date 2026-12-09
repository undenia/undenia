// SPDX-License-Identifier: Apache-2.0

import Foundation

/// Parser of the `KERN_PROCARGS2` sysctl buffer, used by the start-up scan
/// of processes that were running before the extension started.
///
/// Layout: `argc` (Int32, host order) | executable path, NUL | padding NULs |
/// `argc` arguments, each NUL-terminated | environment (ignored).
public enum ProcArgs {
    public static func parse(_ data: Data) -> (executable: String, argv: [String])? {
        let b = [UInt8](data)
        guard b.count >= 4 else { return nil }
        let argc = Int(Int32(littleEndian: b.withUnsafeBytes { $0.loadUnaligned(as: Int32.self) }))
        guard argc >= 0, argc <= 65_536 else { return nil }
        var i = 4
        func cstring() -> String? {
            guard i < b.count else { return nil }
            let start = i
            while i < b.count && b[i] != 0 { i += 1 }
            guard i < b.count else { return nil }
            let s = String(decoding: b[start..<i], as: UTF8.self)
            i += 1
            return s
        }
        guard let exe = cstring() else { return nil }
        while i < b.count && b[i] == 0 { i += 1 }
        var argv: [String] = []
        for _ in 0..<argc {
            guard let a = cstring() else { break }
            argv.append(a)
        }
        return (exe, argv)
    }
}
