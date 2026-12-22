// SPDX-License-Identifier: Apache-2.0
//
// Host application (com.undenia.sensor): installs, updates and removes the
// Endpoint Security system extension. It holds no secret and does not run
// in the background; the extension runs on its own once activated.
//
//   Undenia.app/Contents/MacOS/Undenia --activate     (used by the package postinstall)
//   Undenia.app/Contents/MacOS/Undenia --deactivate

import SwiftUI
import SystemExtensions
import UndeniaCore

let extensionIdentifier = "com.undenia.sensor.extension"

/// Localized status line (catalog Localizable.xcstrings: en, fr, es).
func statusText(_ s: ActivationState) -> String {
    let base = String(localized: String.LocalizationValue(s.summaryKey))
    return s.failureDetail.map { "\(base) \($0)" } ?? base
}

/// Drives OSSystemExtensionRequest and exposes the state.
final class ExtensionManager: NSObject, ObservableObject, OSSystemExtensionRequestDelegate {
    @Published private(set) var state: ActivationState = .idle
    private var onDone: ((ActivationState) -> Void)?

    func activate(onDone: ((ActivationState) -> Void)? = nil) {
        self.onDone = onDone
        state = state.next(.submit)
        let r = OSSystemExtensionRequest.activationRequest(forExtensionWithIdentifier: extensionIdentifier, queue: .main)
        r.delegate = self
        OSSystemExtensionManager.shared.submitRequest(r)
    }

    func deactivate(onDone: ((ActivationState) -> Void)? = nil) {
        self.onDone = onDone
        state = state.next(.submit)
        let r = OSSystemExtensionRequest.deactivationRequest(forExtensionWithIdentifier: extensionIdentifier, queue: .main)
        r.delegate = self
        OSSystemExtensionManager.shared.submitRequest(r)
    }

    func request(_ request: OSSystemExtensionRequest,
                 actionForReplacingExtension existing: OSSystemExtensionProperties,
                 withExtension ext: OSSystemExtensionProperties) -> OSSystemExtensionRequest.ReplacementAction {
        shouldReplace(existing: existing.bundleVersion, new: ext.bundleVersion) ? .replace : .cancel
    }

    func requestNeedsUserApproval(_ request: OSSystemExtensionRequest) {
        state = state.next(.needsUserApproval)
    }

    func request(_ request: OSSystemExtensionRequest, didFinishWithResult result: OSSystemExtensionRequest.Result) {
        state = state.next(.completed(rebootRequired: result == .willCompleteAfterReboot))
        onDone?(state)
    }

    func request(_ request: OSSystemExtensionRequest, didFailWithError error: Error) {
        state = state.next(.failed(error.localizedDescription))
        onDone?(state)
    }
}

@main
struct UndeniaApp: App {
    @StateObject private var manager = ExtensionManager()

    init() {
        let args = CommandLine.arguments
        if args.contains("--activate") || args.contains("--deactivate") {
            let m = ExtensionManager()
            let done: (ActivationState) -> Void = { s in
                print(statusText(s))
                if case .failed = s { exit(EXIT_FAILURE) }
                exit(EXIT_SUCCESS)
            }
            if args.contains("--activate") { m.activate(onDone: done) } else { m.deactivate(onDone: done) }
            // Approval may take a while; give up after 10 minutes.
            DispatchQueue.main.asyncAfter(deadline: .now() + 600) { print(statusText(m.state)); exit(EXIT_FAILURE) }
            RunLoop.main.run()
        }
    }

    var body: some Scene {
        WindowGroup("app.title") {
            VStack(alignment: .leading, spacing: 12) {
                Text("app.title").font(.title2)
                Text(statusText(manager.state)).foregroundStyle(.secondary)
                HStack {
                    Button("action.activate") { manager.activate() }
                    Button("action.deactivate") { manager.deactivate() }
                }
            }
            .padding(24)
            .frame(minWidth: 420)
        }
    }
}
