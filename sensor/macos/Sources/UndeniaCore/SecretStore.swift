// SPDX-License-Identifier: Apache-2.0

import CryptoKit
import Foundation
import Security

/// Provides the key that seals the sensor's secrets.
public protocol WrappingKeyProvider {
    /// Whether the key is hardware-backed (Secure Enclave).
    var hardwareBacked: Bool { get }
    func loadOrCreate() throws -> KeyAgreementKey
}

public enum SecretStoreError: Error, Equatable {
    case insecureFile(String)
    case io(String)
}

/// Secrets sealed to a wrapping key, stored in root-only files.
///
/// Files are created with `O_CREAT|O_EXCL|O_NOFOLLOW` and mode 0600, and
/// refused when they are not regular files owned by root (or the current
/// user, in tests) with mode 0600: a file someone else could have read or
/// replaced is not used.
public struct SealedFileSecretStore {
    public let directory: URL
    public let provider: WrappingKeyProvider
    public let expectedOwner: uid_t

    public init(directory: URL, provider: WrappingKeyProvider, expectedOwner: uid_t = getuid()) {
        self.directory = directory
        self.provider = provider
        self.expectedOwner = expectedOwner
    }

    /// Loads the secret, or creates and seals a new one. Returns the secret
    /// and whether it was created.
    public func loadOrCreate(_ purpose: SecretPurpose) throws -> (Data, Bool) {
        try Self.ensurePrivateDirectory(directory, owner: expectedOwner)
        let key = try provider.loadOrCreate()
        let url = directory.appendingPathComponent(purpose.fileName)
        if FileManager.default.fileExists(atPath: url.path) {
            let blob = try Self.readPrivateFile(url, owner: expectedOwner, maxBytes: SealedSecret.size)
            return (try SealedSecret.open(blob, purpose: purpose, with: key), false)
        }
        var bytes = [UInt8](repeating: 0, count: 32)
        guard SecRandomCopyBytes(kSecRandomDefault, bytes.count, &bytes) == errSecSuccess else {
            throw SecretStoreError.io("random source")
        }
        let secret = Data(bytes)
        bytes.withUnsafeMutableBytes { _ = memset_s($0.baseAddress, $0.count, 0, $0.count) }
        let blob = try SealedSecret.seal(secret, purpose: purpose, to: key.publicKey)
        // Round trip before relying on the file.
        guard try SealedSecret.open(blob, purpose: purpose, with: key) == secret else {
            throw SecretStoreError.io("seal round trip")
        }
        try Self.createPrivateFile(url, contents: blob)
        return (secret, true)
    }

    public static func ensurePrivateDirectory(_ url: URL, owner: uid_t) throws {
        if !FileManager.default.fileExists(atPath: url.path) {
            try FileManager.default.createDirectory(at: url, withIntermediateDirectories: true,
                                                    attributes: [.posixPermissions: 0o700])
        }
        var st = stat()
        guard lstat(url.path, &st) == 0 else { throw SecretStoreError.io("lstat \(url.path)") }
        guard (st.st_mode & S_IFMT) == S_IFDIR else { throw SecretStoreError.insecureFile("\(url.path): not a directory") }
        guard st.st_uid == owner || st.st_uid == 0 else { throw SecretStoreError.insecureFile("\(url.path): owner") }
        guard st.st_mode & 0o077 == 0 else { throw SecretStoreError.insecureFile("\(url.path): accessible to others") }
    }

    public static func readPrivateFile(_ url: URL, owner: uid_t, maxBytes: Int) throws -> Data {
        let fd = open(url.path, O_RDONLY | O_NOFOLLOW | O_CLOEXEC)
        guard fd >= 0 else { throw SecretStoreError.insecureFile("\(url.path): cannot open (link?)") }
        defer { close(fd) }
        var st = stat()
        guard fstat(fd, &st) == 0 else { throw SecretStoreError.io("fstat") }
        guard (st.st_mode & S_IFMT) == S_IFREG else { throw SecretStoreError.insecureFile("\(url.path): not a regular file") }
        guard st.st_uid == owner || st.st_uid == 0 else { throw SecretStoreError.insecureFile("\(url.path): owner") }
        guard st.st_mode & 0o077 == 0 else { throw SecretStoreError.insecureFile("\(url.path): accessible to others") }
        guard st.st_size >= 0, Int(st.st_size) <= maxBytes else { throw SecretStoreError.insecureFile("\(url.path): too large") }
        var buf = [UInt8](repeating: 0, count: Int(st.st_size))
        let n = read(fd, &buf, buf.count)
        guard n == buf.count else { throw SecretStoreError.io("read") }
        return Data(buf)
    }

    public static func createPrivateFile(_ url: URL, contents: Data) throws {
        let fd = open(url.path, O_WRONLY | O_CREAT | O_EXCL | O_NOFOLLOW | O_CLOEXEC, 0o600)
        guard fd >= 0 else { throw SecretStoreError.io("create \(url.path)") }
        defer { close(fd) }
        let ok = contents.withUnsafeBytes { write(fd, $0.baseAddress, $0.count) == $0.count }
        guard ok, fsync(fd) == 0 else { throw SecretStoreError.io("write \(url.path)") }
    }
}

/// Wrapping key in the Secure Enclave. The key's `dataRepresentation` is an
/// opaque blob that only this Mac's Secure Enclave can use; it is stored in a
/// root-only file next to the sealed secrets.
public struct SecureEnclaveKeyProvider: WrappingKeyProvider {
    public let file: URL
    public var hardwareBacked: Bool { true }

    public init(file: URL) { self.file = file }

    public static var isAvailable: Bool { SecureEnclave.isAvailable }

    public func loadOrCreate() throws -> KeyAgreementKey {
        if FileManager.default.fileExists(atPath: file.path) {
            let data = try SealedFileSecretStore.readPrivateFile(file, owner: getuid(), maxBytes: 4096)
            return try SecureEnclave.P256.KeyAgreement.PrivateKey(dataRepresentation: data)
        }
        let key = try SecureEnclave.P256.KeyAgreement.PrivateKey()
        try SealedFileSecretStore.createPrivateFile(file, contents: key.dataRepresentation)
        return key
    }
}

/// Software wrapping key: used only on Macs without a Secure Enclave
/// (virtual machines, older Intel Macs) and reported as degraded. The
/// protection is then the root-only file permissions, as on Linux.
public struct SoftwareKeyProvider: WrappingKeyProvider {
    public let file: URL
    public var hardwareBacked: Bool { false }

    public init(file: URL) { self.file = file }

    public func loadOrCreate() throws -> KeyAgreementKey {
        if FileManager.default.fileExists(atPath: file.path) {
            let data = try SealedFileSecretStore.readPrivateFile(file, owner: getuid(), maxBytes: 4096)
            return try P256.KeyAgreement.PrivateKey(rawRepresentation: data)
        }
        let key = P256.KeyAgreement.PrivateKey()
        try SealedFileSecretStore.createPrivateFile(file, contents: key.rawRepresentation)
        return key
    }
}
