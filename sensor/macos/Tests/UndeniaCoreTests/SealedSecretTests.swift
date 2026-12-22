// SPDX-License-Identifier: Apache-2.0

import CryptoKit
import XCTest
@testable import UndeniaCore

final class SealedSecretTests: XCTestCase {
    func testRoundTripAndBinding() throws {
        let key = P256.KeyAgreement.PrivateKey()
        let secret = Data((0..<32).map { UInt8($0) })
        let blob = try SealedSecret.seal(secret, purpose: .signing, to: key.publicKey)
        XCTAssertEqual(blob.count, SealedSecret.size)
        XCTAssertNil(blob.range(of: secret), "the secret is not in clear")
        XCTAssertEqual(try SealedSecret.open(blob, purpose: .signing, with: key), secret)
        XCTAssertThrowsError(try SealedSecret.open(blob, purpose: .journal, with: key)) {
            XCTAssertEqual($0 as? SealError, .purpose)
        }
        XCTAssertThrowsError(try SealedSecret.open(blob, purpose: .signing, with: P256.KeyAgreement.PrivateKey()))
        var tampered = blob
        tampered[tampered.count - 1] ^= 1
        XCTAssertThrowsError(try SealedSecret.open(tampered, purpose: .signing, with: key))
        XCTAssertThrowsError(try SealedSecret.open(blob.prefix(20), purpose: .signing, with: key))
        XCTAssertThrowsError(try SealedSecret.seal(Data(count: 31), purpose: .signing, to: key.publicKey))
        // Two seals of the same secret differ (fresh ephemeral key and nonce).
        XCTAssertNotEqual(try SealedSecret.seal(secret, purpose: .signing, to: key.publicKey), blob)
    }

    struct MemoryProvider: WrappingKeyProvider {
        let key = P256.KeyAgreement.PrivateKey()
        var hardwareBacked: Bool { false }
        func loadOrCreate() throws -> KeyAgreementKey { key }
    }

    func testStore() throws {
        let dir = FileManager.default.temporaryDirectory.appendingPathComponent("undenia-\(UUID().uuidString)/keys")
        defer { try? FileManager.default.removeItem(at: dir.deletingLastPathComponent()) }
        let store = SealedFileSecretStore(directory: dir, provider: MemoryProvider())
        let (a, created) = try store.loadOrCreate(.signing)
        XCTAssertTrue(created)
        XCTAssertEqual(a.count, 32)
        let (b, again) = try store.loadOrCreate(.signing)
        XCTAssertFalse(again)
        XCTAssertEqual(a, b)
        let (j, _) = try store.loadOrCreate(.journal)
        XCTAssertNotEqual(a, j)
        // A file readable by others is refused.
        let file = dir.appendingPathComponent(SecretPurpose.signing.fileName)
        chmod(file.path, 0o644)
        XCTAssertThrowsError(try store.loadOrCreate(.signing))
        chmod(file.path, 0o600)
        // A symbolic link is refused.
        let link = dir.appendingPathComponent(SecretPurpose.journal.fileName)
        try FileManager.default.removeItem(at: link)
        try FileManager.default.createSymbolicLink(at: link, withDestinationURL: file)
        XCTAssertThrowsError(try store.loadOrCreate(.journal))
        // A directory open to others is refused.
        chmod(dir.path, 0o755)
        XCTAssertThrowsError(try store.loadOrCreate(.signing))
    }

    func testSoftwareProviderPersists() throws {
        let dir = FileManager.default.temporaryDirectory.appendingPathComponent("undenia-\(UUID().uuidString)")
        try FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: dir) }
        let p = SoftwareKeyProvider(file: dir.appendingPathComponent("wrap.p256"))
        let a = try p.loadOrCreate()
        let b = try p.loadOrCreate()
        XCTAssertEqual(a.publicKey.rawRepresentation, b.publicKey.rawRepresentation)
        XCTAssertFalse(p.hardwareBacked)
    }
}
