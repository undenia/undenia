// SPDX-License-Identifier: Apache-2.0

import CryptoKit
import Foundation

/// What a secret is for. The label is bound to the sealed blob so that the
/// signing seed and the buffer key cannot be swapped.
public enum SecretPurpose: UInt8, Sendable, CaseIterable {
    case signing = 1
    case journal = 2

    public var label: Data {
        switch self {
        case .signing: return Data("undenia/v1/sensor-signing-seed".utf8)
        case .journal: return Data("undenia/v1/sensor-buffer-key".utf8)
        }
    }

    public var fileName: String {
        switch self {
        case .signing: return "sensor.key.sealed"
        case .journal: return "buffer.key.sealed"
        }
    }
}

/// A P-256 key-agreement key that never reveals its private part: the
/// Secure Enclave key in production, a software key in tests.
public protocol KeyAgreementKey {
    var publicKey: P256.KeyAgreement.PublicKey { get }
    func sharedSecretFromKeyAgreement(with publicKey: P256.KeyAgreement.PublicKey) throws -> SharedSecret
}

extension P256.KeyAgreement.PrivateKey: KeyAgreementKey {}

#if os(macOS)
extension SecureEnclave.P256.KeyAgreement.PrivateKey: KeyAgreementKey {}
#endif

public enum SealError: Error, Equatable {
    case format(String)
    case purpose
    case authentication
}

/// Sealing of a 32-byte secret to a P-256 key (ECIES: ephemeral ECDH,
/// HKDF-SHA256, AES-256-GCM).
///
/// The Secure Enclave does not implement Ed25519 (SPEC §2), so the sensor
/// key cannot live in it; instead the seed is sealed to a Secure Enclave
/// key-agreement key. The sealed file is useless on another Mac, or on this
/// Mac after the Secure Enclave key is erased.
///
/// Layout: `UNDSEAL1` | purpose (1) | ephemeral public key (65, X9.63) |
/// AES-GCM nonce (12) | ciphertext (32) | tag (16).
public enum SealedSecret {
    public static let magic = Data("UNDSEAL1".utf8)
    static let salt = Data("undenia/v1/seal".utf8)
    public static let size = 8 + 1 + 65 + 12 + 32 + 16

    static func key(_ shared: SharedSecret, purpose: SecretPurpose) -> SymmetricKey {
        shared.hkdfDerivedSymmetricKey(using: SHA256.self, salt: salt, sharedInfo: purpose.label, outputByteCount: 32)
    }

    public static func seal(_ secret: Data, purpose: SecretPurpose, to recipient: P256.KeyAgreement.PublicKey) throws -> Data {
        guard secret.count == 32 else { throw SealError.format("secret must be 32 bytes") }
        let eph = P256.KeyAgreement.PrivateKey()
        let shared = try eph.sharedSecretFromKeyAgreement(with: recipient)
        var header = magic
        header.append(purpose.rawValue)
        header.append(eph.publicKey.x963Representation)
        let box = try AES.GCM.seal(secret, using: key(shared, purpose: purpose), authenticating: header)
        guard let combined = box.combined else { throw SealError.format("seal") }
        return header + combined
    }

    public static func open(_ blob: Data, purpose: SecretPurpose, with key: KeyAgreementKey) throws -> Data {
        guard blob.count == size, blob.prefix(8) == magic else { throw SealError.format("not a sealed secret") }
        let bytes = [UInt8](blob)
        guard bytes[8] == purpose.rawValue else { throw SealError.purpose }
        let header = Data(bytes[0..<74])
        let eph = try P256.KeyAgreement.PublicKey(x963Representation: Data(bytes[9..<74]))
        let shared = try key.sharedSecretFromKeyAgreement(with: eph)
        do {
            let box = try AES.GCM.SealedBox(combined: Data(bytes[74...]))
            return try AES.GCM.open(box, using: Self.key(shared, purpose: purpose), authenticating: header)
        } catch {
            throw SealError.authentication
        }
    }
}
