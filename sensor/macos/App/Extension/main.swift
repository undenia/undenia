// SPDX-License-Identifier: Apache-2.0
//
// Entry point of the Endpoint Security system extension
// (com.undenia.sensor.extension). Launched by the system (sysextd/launchd)
// as root once the host app has activated it and the user or an MDM profile
// has approved it.

import Darwin
import Foundation
import os
import UndeniaCore
import UndeniaEndpointSecurity

let log = Logger(subsystem: "com.undenia.sensor", category: "extension")

func fail(_ message: String) -> Never {
    log.fault("\(message, privacy: .public)")
    // A non-zero exit makes launchd restart the extension after a delay.
    exit(EXIT_FAILURE)
}

let settings = ExtensionSettings.load()
let keysDir = URL(fileURLWithPath: "\(ExtensionSettings.dataDirectory)/state/keys", isDirectory: true)

// 1. Secrets: sealed to the Secure Enclave when available.
let provider: WrappingKeyProvider
if SecureEnclaveKeyProvider.isAvailable {
    provider = SecureEnclaveKeyProvider(file: keysDir.appendingPathComponent("wrap.se"))
} else if settings.requireSecureEnclave {
    fail("Secure Enclave required by policy but unavailable")
} else {
    log.error("no Secure Enclave: sensor keys protected by file permissions only")
    provider = SoftwareKeyProvider(file: keysDir.appendingPathComponent("wrap.p256"))
}
let store = SealedFileSecretStore(directory: keysDir, provider: provider, expectedOwner: 0)

var seed: Data
var journalKey: Data
do {
    (seed, _) = try store.loadOrCreate(.signing)
    (journalKey, _) = try store.loadOrCreate(.journal)
} catch {
    fail("cannot load the sensor keys: \(error)")
}

// 2. The core, in this process.
let osDescription = "macos \(ProcessInfo.processInfo.operatingSystemVersionString)"
let core: CoreBridge
do {
    core = try CoreBridge(configPath: settings.configPath, seed: seed, journalKey: journalKey, os: osDescription)
} catch {
    fail("\(error)")
}
seed.resetBytes(in: 0..<seed.count)
journalKey.resetBytes(in: 0..<journalKey.count)
log.info("sensor \(core.sensorId, privacy: .public) started")

// 3. Agents already running, then Endpoint Security.
for o in ProcessScanner.scan() { core.submit(o) }
let policy = ProtectionPolicy(protectedPrefixes: settings.protectedPrefixes, sensorPid: UInt32(getpid()))
let es = ESSensor(core: core, policy: policy, settings: settings)
do {
    try es.start()
} catch {
    core.stop(reason: "endpoint_security_failed")
    fail("Endpoint Security: \(error)")
}

// 4. Stop cleanly when the system stops the extension (deactivation,
//    replacement by a newer version, shutdown): sensor.stopped and a final
//    signed checkpoint. Other senders cannot signal the extension (AUTH_SIGNAL).
signal(SIGTERM, SIG_IGN)
let term = DispatchSource.makeSignalSource(signal: SIGTERM, queue: .main)
term.setEventHandler {
    es.stop()
    core.stop(reason: "system_stop")
    exit(EXIT_SUCCESS)
}
term.resume()

// 5. If the core pipeline dies, exit so that launchd restarts the extension.
let watchdog = DispatchSource.makeTimerSource(queue: .main)
watchdog.schedule(deadline: .now() + 30, repeating: 30)
watchdog.setEventHandler {
    if !core.healthy {
        es.stop()
        core.stop(reason: "pipeline_failed")
        fail("core pipeline stopped")
    }
}
watchdog.resume()

dispatchMain()
