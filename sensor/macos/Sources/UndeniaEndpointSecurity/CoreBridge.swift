// SPDX-License-Identifier: Apache-2.0

import CUndeniaSensor
import Foundation
import UndeniaCore

public enum CoreBridgeError: Error, CustomStringConvertible {
    case start(Int32, String)
    case stopped

    public var description: String {
        switch self {
        case let .start(code, msg): return "core start failed (\(code)): \(msg)"
        case .stopped: return "core stopped"
        }
    }
}

/// The Rust sensor core, running in this process (see core-ffi/src/lib.rs).
/// Thread-safe: `submit` may be called from any Endpoint Security queue.
public final class CoreBridge: @unchecked Sendable {
    private var handle: OpaquePointer?
    private let lock = NSLock()

    public let sensorId: String

    /// Starts the core. `seed` and `journalKey` are 32 bytes; the caller
    /// wipes its copies afterwards.
    public init(configPath: String, seed: Data, journalKey: Data, os: String) throws {
        precondition(seed.count == 32 && journalKey.count == 32)
        var out: OpaquePointer?
        var err = [CChar](repeating: 0, count: 512)
        let rc = seed.withUnsafeBytes { s in
            journalKey.withUnsafeBytes { j in
                undenia_sensor_start(configPath, s.bindMemory(to: UInt8.self).baseAddress,
                                     j.bindMemory(to: UInt8.self).baseAddress, os, &out, &err, err.count)
            }
        }
        guard rc == UNDENIA_OK, let out else {
            throw CoreBridgeError.start(rc, String(cString: err))
        }
        handle = out
        var id = [CChar](repeating: 0, count: 64)
        _ = undenia_sensor_id(out, &id, id.count)
        sensorId = String(cString: id)
    }

    /// Submits one observation. Returns false when it was dropped by the
    /// pre-filter or rejected.
    @discardableResult
    public func submit(_ o: Observation) -> Bool {
        guard let data = try? o.encoded() else { return false }
        lock.lock()
        defer { lock.unlock() }
        guard let h = handle else { return false }
        let rc = data.withUnsafeBytes { undenia_sensor_submit(h, $0.bindMemory(to: UInt8.self).baseAddress, $0.count) }
        return rc == UNDENIA_OK
    }

    /// Reports events lost by Endpoint Security (sequence number gaps).
    public func lost(_ n: UInt64) {
        lock.lock()
        defer { lock.unlock() }
        if let h = handle { undenia_sensor_lost(h, n) }
    }

    public var healthy: Bool {
        lock.lock()
        defer { lock.unlock() }
        return handle.map { undenia_sensor_healthy($0) == 1 } ?? false
    }

    /// Records `sensor.stopped` with `reason` and signs the final checkpoint.
    public func stop(reason: String) {
        lock.lock()
        let h = handle
        handle = nil
        lock.unlock()
        if let h { _ = undenia_sensor_stop(h, reason) }
    }

    /// Base64url public key of a signing seed.
    public static func publicKey(seed: Data) -> String? {
        var out = [CChar](repeating: 0, count: 64)
        let rc = seed.withUnsafeBytes { undenia_sensor_public_key($0.bindMemory(to: UInt8.self).baseAddress, &out, out.count) }
        return rc == UNDENIA_OK ? String(cString: out) : nil
    }

    deinit { stop(reason: "released") }
}
