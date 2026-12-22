// SPDX-License-Identifier: Apache-2.0

import Foundation

/// Settings of the extension, read from the managed preferences domain
/// `com.undenia.sensor` (deployed by MDM, see `MDM/`), with safe defaults.
public struct ExtensionSettings: Equatable, Sendable {
    public static let domain = "com.undenia.sensor"
    public static let dataDirectory = "/Library/Application Support/Undenia"

    /// Refuse to start without a Secure Enclave.
    public var requireSecureEnclave: Bool = false
    /// Configuration file of the core.
    public var configPath: String = "\(ExtensionSettings.dataDirectory)/config.toml"
    /// Paths whose events are muted in Endpoint Security (performance).
    public var mutedPathPrefixes: [String] = ["/System/", "/usr/share/", "/private/var/db/"]
    /// Protected path prefixes.
    public var protectedPrefixes: [String] = [
        "\(ExtensionSettings.dataDirectory)/",
        "/Applications/Undenia.app/",
        "/Library/LaunchDaemons/com.undenia.",
    ]

    public init() {}

    /// Reads the settings from a defaults dictionary (bounded).
    public init(dictionary d: [String: Any]) {
        if let v = d["RequireSecureEnclave"] as? Bool { requireSecureEnclave = v }
        if let v = d["ConfigPath"] as? String, v.hasPrefix("/"), v.utf8.count <= 1024 { configPath = v }
        if let v = d["MutedPathPrefixes"] as? [String] {
            mutedPathPrefixes = Array(v.filter { $0.hasPrefix("/") && $0.utf8.count <= 1024 }.prefix(256))
        }
        if let v = d["AdditionalProtectedPrefixes"] as? [String] {
            protectedPrefixes += v.filter { $0.hasPrefix("/") && $0.utf8.count <= 1024 }.prefix(64)
        }
    }

    /// Settings of the managed domain.
    public static func load() -> ExtensionSettings {
        let d = UserDefaults(suiteName: domain)?.dictionaryRepresentation() ?? [:]
        return ExtensionSettings(dictionary: d)
    }
}
