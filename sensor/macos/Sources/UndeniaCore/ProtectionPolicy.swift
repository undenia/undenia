// SPDX-License-Identifier: Apache-2.0

import Foundation

/// Decisions of the Endpoint Security AUTH events that protect the sensor.
///
/// The policy is evaluated synchronously in the AUTH handler, before the
/// message deadline: it only compares strings and integers.
public struct ProtectionPolicy: Sendable, Equatable {
    /// Protected path prefixes. A prefix ending in `/` protects the directory
    /// itself and everything below it.
    public var protectedPrefixes: [String]
    /// Process id of the extension (the sensor).
    public var sensorPid: UInt32
    /// Signing identifiers of Apple platform binaries allowed to modify the
    /// application bundle (package installs and updates). They never get
    /// access to the data folder.
    public var installerSigningIds: Set<String>
    /// Prefixes the installers may modify.
    public var installerPrefixes: [String]

    public init(protectedPrefixes: [String], sensorPid: UInt32,
                installerSigningIds: Set<String> = ProtectionPolicy.defaultInstallers,
                installerPrefixes: [String] = ["/Applications/Undenia.app/"]) {
        self.protectedPrefixes = protectedPrefixes
        self.sensorPid = sensorPid
        self.installerSigningIds = installerSigningIds
        self.installerPrefixes = installerPrefixes
    }

    public static let defaultInstallers: Set<String> = [
        "com.apple.installd",
        "com.apple.system_installd",
        "com.apple.PackageKit.package_script_service",
    ]

    /// The requesting process, as reported by Endpoint Security.
    public struct Requester: Sendable, Equatable {
        public var pid: UInt32
        public var isPlatformBinary: Bool
        public var signingId: String
        public init(pid: UInt32, isPlatformBinary: Bool, signingId: String) {
            self.pid = pid
            self.isPlatformBinary = isPlatformBinary
            self.signingId = signingId
        }
    }

    public enum Decision: Sendable, Equatable {
        case allow
        case deny
    }

    static func matches(_ path: String, prefix: String) -> Bool {
        // APFS volumes are case-insensitive by default: compare folded.
        let p = path.lowercased()
        let x = prefix.lowercased()
        if x.hasSuffix("/") {
            return p.hasPrefix(x) || p == String(x.dropLast())
        }
        return p == x || p.hasPrefix(x)
    }

    /// Whether `path` is protected.
    public func isProtected(_ path: String) -> Bool {
        protectedPrefixes.contains { Self.matches(path, prefix: $0) }
    }

    private func exempt(_ r: Requester, paths: [String]) -> Bool {
        if r.pid == sensorPid { return true }
        if r.isPlatformBinary && installerSigningIds.contains(r.signingId) {
            return paths.allSatisfy { p in installerPrefixes.contains { Self.matches(p, prefix: $0) } }
        }
        return false
    }

    /// Modification of `paths` (unlink, rename source and destination, link,
    /// truncate, attribute and owner changes, creation).
    public func modification(of paths: [String], by r: Requester) -> Decision {
        let touched = paths.filter(isProtected)
        if touched.isEmpty || exempt(r, paths: touched) {
            return .allow
        }
        return .deny
    }

    /// `AUTH_OPEN`: the `fflag` bits to allow. Read access is always allowed;
    /// write bits are removed on protected files for other processes.
    public func openFlags(path: String, requested: UInt32, by r: Requester) -> UInt32 {
        let writeBits = UInt32(FWRITE_FLAG | O_APPEND_FLAG | O_TRUNC_FLAG)
        guard requested & writeBits != 0, isProtected(path), !exempt(r, paths: [path]) else {
            return UInt32.max
        }
        return ~writeBits
    }

    /// `AUTH_SIGNAL` to the sensor: only launchd (pid 1, which stops the
    /// extension when the system or the host app deactivates it) and the
    /// sensor itself may signal it.
    public func signal(_ sig: Int32, from sender: UInt32, to target: UInt32) -> Decision {
        if target != sensorPid || sender == sensorPid || sender == 1 || sig == 0 {
            return .allow
        }
        return .deny
    }
}

// `fflag` bits (sys/fcntl.h), spelled here so that the policy compiles and is
// tested without Darwin headers.
public let FWRITE_FLAG: Int32 = 0x0002
public let O_APPEND_FLAG: Int32 = 0x0008
public let O_TRUNC_FLAG: Int32 = 0x0400
