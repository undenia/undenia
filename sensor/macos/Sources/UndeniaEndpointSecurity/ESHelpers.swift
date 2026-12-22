// SPDX-License-Identifier: Apache-2.0

import EndpointSecurity
import Foundation
import UndeniaCore

extension es_string_token_t {
    /// The token as a string (bounded by `length`, never NUL-terminated).
    var string: String {
        guard length > 0, let data else { return "" }
        return data.withMemoryRebound(to: UInt8.self, capacity: length) {
            String(decoding: UnsafeBufferPointer(start: $0, count: length), as: UTF8.self)
        }
    }
}

extension audit_token_t {
    // Layout of audit_token_t (bsm/libbsm.h): val[1] euid, val[3] ruid,
    // val[5] pid. Read directly to avoid linking libbsm.
    var pid: UInt32 { val.5 }
    var ruid: UInt32 { val.3 }
}

extension es_process_t {
    var pid: UInt32 { audit_token.pid }
    var path: String { executable.pointee.path.string }
    var requester: ProtectionPolicy.Requester {
        ProtectionPolicy.Requester(pid: pid, isPlatformBinary: is_platform_binary, signingId: signing_id.string)
    }
}

extension es_file_t {
    var pathString: String { path.string }
}

extension UnsafePointer where Pointee == es_message_t {
    var timeNs: UInt64 { unixNanos(seconds: pointee.time.tv_sec, nanoseconds: pointee.time.tv_nsec) }
    var process: es_process_t { pointee.process.pointee }
}

/// Joins a directory and a file name from a `new_path` destination.
func join(_ dir: UnsafeMutablePointer<es_file_t>, _ name: es_string_token_t) -> String {
    let d = dir.pointee.pathString
    return d.hasSuffix("/") ? d + name.string : d + "/" + name.string
}
