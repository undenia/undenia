// SPDX-License-Identifier: Apache-2.0

import Foundation

/// State of the system extension as seen by the host app, driven by the
/// `OSSystemExtensionRequestDelegate` callbacks. Pure, so that it is tested
/// without the SystemExtensions framework.
public enum ActivationState: Equatable, Sendable {
    case idle
    case requested
    case awaitingUserApproval
    case activated
    case willCompleteAfterReboot
    case failed(String)

    public enum Event: Equatable, Sendable {
        case submit
        case needsUserApproval
        case completed(rebootRequired: Bool)
        case failed(String)
    }

    /// Next state. Events that make no sense in the current state leave it
    /// unchanged (callbacks can arrive late or twice).
    public func next(_ e: Event) -> ActivationState {
        switch (self, e) {
        case (.idle, .submit), (.failed, .submit), (.activated, .submit):
            return .requested
        case (.requested, .needsUserApproval):
            return .awaitingUserApproval
        case (.requested, .completed(let reboot)), (.awaitingUserApproval, .completed(let reboot)):
            return reboot ? .willCompleteAfterReboot : .activated
        case (.requested, .failed(let m)), (.awaitingUserApproval, .failed(let m)):
            return .failed(m)
        default:
            return self
        }
    }

    /// Localization key of the status (catalog `App/Host/Localizable.xcstrings`,
    /// en, fr, es). For `.failed`, the system's error text is shown after it.
    public var summaryKey: String {
        switch self {
        case .idle: return "status.idle"
        case .requested: return "status.requested"
        case .awaitingUserApproval: return "status.awaiting_approval"
        case .activated: return "status.activated"
        case .willCompleteAfterReboot: return "status.after_reboot"
        case .failed: return "status.failed"
        }
    }

    /// Error detail of `.failed`.
    public var failureDetail: String? {
        if case let .failed(m) = self { return m }
        return nil
    }
}

/// Decision on replacing an installed extension with the bundled one: only
/// a strictly newer bundle version replaces it (no downgrade).
public func shouldReplace(existing: String, new: String) -> Bool {
    let a = existing.split(separator: ".").map { Int($0) ?? 0 }
    let b = new.split(separator: ".").map { Int($0) ?? 0 }
    for i in 0..<max(a.count, b.count) {
        let x = i < a.count ? a[i] : 0
        let y = i < b.count ? b[i] : 0
        if x != y { return y > x }
    }
    return false
}
