// SPDX-License-Identifier: Apache-2.0

import EndpointSecurity
import Foundation
import os
import UndeniaCore

public enum ESSensorError: Error, CustomStringConvertible {
    case newClient(es_new_client_result_t)
    case subscribe
    case muting

    public var description: String {
        switch self {
        case let .newClient(r):
            switch r {
            case ES_NEW_CLIENT_RESULT_ERR_NOT_ENTITLED:
                return "missing entitlement com.apple.developer.endpoint-security.client"
            case ES_NEW_CLIENT_RESULT_ERR_NOT_PERMITTED:
                return "Full Disk Access not granted (TCC / PPPC profile)"
            case ES_NEW_CLIENT_RESULT_ERR_NOT_PRIVILEGED:
                return "not running as root"
            case ES_NEW_CLIENT_RESULT_ERR_TOO_MANY_CLIENTS:
                return "too many Endpoint Security clients"
            default:
                return "es_new_client failed (\(r.rawValue))"
            }
        case .subscribe: return "es_subscribe failed"
        case .muting: return "es_invert_muting/es_mute_path failed"
        }
    }
}

/// The Endpoint Security side of the sensor. Two clients:
///
/// - **observer**: `NOTIFY` events (exec, fork, exit, open, close, create,
///   unlink, rename, link, truncate) of every process except the sensor,
///   with noisy system paths muted; converted to observations and submitted
///   to the core, which keeps only agent sessions;
/// - **guardian**: `AUTH` events with *inverted target-path muting*: it only
///   receives events whose target is under a protected prefix (the sensor's
///   data folder, application bundle, launch daemon, and its own executable
///   for signals). It denies modifications and signals by other processes
///   and reports every denial. Allow results for unprotected targets cannot
///   occur (muted), so no AUTH latency is added to the rest of the system.
public final class ESSensor {
    private let core: CoreBridge
    private let policy: ProtectionPolicy
    private let settings: ExtensionSettings
    private var observer: OpaquePointer?
    private var guardian: OpaquePointer?
    private let log = Logger(subsystem: "com.undenia.sensor", category: "es")
    private var lastSeq: UInt64 = 0
    private let seqLock = NSLock()

    public init(core: CoreBridge, policy: ProtectionPolicy, settings: ExtensionSettings) {
        self.core = core
        self.policy = policy
        self.settings = settings
    }

    static let notifyEvents: [es_event_type_t] = [
        ES_EVENT_TYPE_NOTIFY_EXEC, ES_EVENT_TYPE_NOTIFY_FORK, ES_EVENT_TYPE_NOTIFY_EXIT,
        ES_EVENT_TYPE_NOTIFY_OPEN, ES_EVENT_TYPE_NOTIFY_CLOSE, ES_EVENT_TYPE_NOTIFY_CREATE,
        ES_EVENT_TYPE_NOTIFY_UNLINK, ES_EVENT_TYPE_NOTIFY_RENAME, ES_EVENT_TYPE_NOTIFY_LINK,
        ES_EVENT_TYPE_NOTIFY_TRUNCATE,
    ]

    static let authEvents: [es_event_type_t] = [
        ES_EVENT_TYPE_AUTH_OPEN, ES_EVENT_TYPE_AUTH_UNLINK, ES_EVENT_TYPE_AUTH_RENAME,
        ES_EVENT_TYPE_AUTH_LINK, ES_EVENT_TYPE_AUTH_TRUNCATE, ES_EVENT_TYPE_AUTH_CREATE,
        ES_EVENT_TYPE_AUTH_SETMODE, ES_EVENT_TYPE_AUTH_SETOWNER, ES_EVENT_TYPE_AUTH_SETFLAGS,
        ES_EVENT_TYPE_AUTH_SETEXTATTR, ES_EVENT_TYPE_AUTH_DELETEEXTATTR, ES_EVENT_TYPE_AUTH_SETACL,
        ES_EVENT_TYPE_AUTH_EXCHANGEDATA, ES_EVENT_TYPE_AUTH_CLONE, ES_EVENT_TYPE_AUTH_SIGNAL,
    ]

    /// Creates both clients and subscribes.
    public func start() throws {
        let selfExe = Bundle.main.executablePath ?? CommandLine.arguments[0]
        // Never observe or authorize the sensor itself (its own writes to
        // its data folder would otherwise wait on its own AUTH handler).
        var token = audit_token_t()
        var size = mach_msg_type_number_t(MemoryLayout<audit_token_t>.size / MemoryLayout<natural_t>.size)
        let kr = withUnsafeMutablePointer(to: &token) {
            $0.withMemoryRebound(to: integer_t.self, capacity: Int(size)) {
                task_info(mach_task_self_, task_flavor_t(TASK_AUDIT_TOKEN), $0, &size)
            }
        }

        var g: OpaquePointer?
        let gr = es_new_client(&g) { [weak self] client, msg in self?.authorize(client, msg) }
        guard gr == ES_NEW_CLIENT_RESULT_SUCCESS, let g else { throw ESSensorError.newClient(gr) }
        guardian = g
        if kr == KERN_SUCCESS { _ = es_mute_process(g, &token) }
        guard es_invert_muting(g, ES_MUTE_INVERSION_TYPE_TARGET_PATH) == ES_RETURN_SUCCESS else {
            throw ESSensorError.muting
        }
        for prefix in policy.protectedPrefixes + [selfExe] {
            guard es_mute_path(g, prefix, ES_MUTE_PATH_TYPE_TARGET_PREFIX) == ES_RETURN_SUCCESS else {
                throw ESSensorError.muting
            }
        }
        guard es_subscribe(g, Self.authEvents, UInt32(Self.authEvents.count)) == ES_RETURN_SUCCESS else {
            throw ESSensorError.subscribe
        }

        var o: OpaquePointer?
        let or = es_new_client(&o) { [weak self] _, msg in self?.observe(msg) }
        guard or == ES_NEW_CLIENT_RESULT_SUCCESS, let o else { throw ESSensorError.newClient(or) }
        observer = o
        if kr == KERN_SUCCESS { _ = es_mute_process(o, &token) }
        for prefix in settings.mutedPathPrefixes {
            _ = es_mute_path(o, prefix, ES_MUTE_PATH_TYPE_TARGET_PREFIX)
        }
        guard es_subscribe(o, Self.notifyEvents, UInt32(Self.notifyEvents.count)) == ES_RETURN_SUCCESS else {
            throw ESSensorError.subscribe
        }
    }

    /// Deletes both clients.
    public func stop() {
        if let o = observer { es_delete_client(o) }
        if let g = guardian { es_delete_client(g) }
        observer = nil
        guardian = nil
    }

    // MARK: - Guardian (AUTH)

    private func authorize(_ client: OpaquePointer, _ msg: UnsafePointer<es_message_t>) {
        let p = msg.process
        let r = p.requester
        let e = msg.pointee.event
        var paths: [String] = []
        var action: FileAction = .write
        var newPath: String?

        switch msg.pointee.event_type {
        case ES_EVENT_TYPE_AUTH_OPEN:
            let path = e.open.file.pointee.pathString
            let allowed = policy.openFlags(path: path, requested: UInt32(bitPattern: e.open.fflag), by: r)
            es_respond_flags_result(client, msg, allowed, false)
            if allowed != UInt32.max { report(msg, .write, path, nil) }
            return
        case ES_EVENT_TYPE_AUTH_SIGNAL:
            let target = e.signal.target.pointee.pid
            let d = policy.signal(e.signal.sig, from: r.pid, to: target)
            es_respond_auth_result(client, msg, d == .allow ? ES_AUTH_RESULT_ALLOW : ES_AUTH_RESULT_DENY, false)
            if d == .deny {
                log.warning("denied signal \(e.signal.sig) from pid \(r.pid)")
                core.submit(.signal(timeNs: msg.timeNs, senderPid: r.pid, targetPid: target, signal: e.signal.sig))
            }
            return
        case ES_EVENT_TYPE_AUTH_UNLINK:
            paths = [e.unlink.target.pointee.pathString]
            action = .delete
        case ES_EVENT_TYPE_AUTH_RENAME:
            let src = e.rename.source.pointee.pathString
            let dst = e.rename.destination_type == ES_DESTINATION_TYPE_EXISTING_FILE
                ? e.rename.destination.existing_file.pointee.pathString
                : join(e.rename.destination.new_path.dir, e.rename.destination.new_path.filename)
            paths = [src, dst]
            action = .rename
            newPath = dst
        case ES_EVENT_TYPE_AUTH_LINK:
            paths = [e.link.source.pointee.pathString, join(e.link.target_dir, e.link.target_filename)]
        case ES_EVENT_TYPE_AUTH_TRUNCATE:
            paths = [e.truncate.target.pointee.pathString]
        case ES_EVENT_TYPE_AUTH_CREATE:
            paths = [e.create.destination_type == ES_DESTINATION_TYPE_EXISTING_FILE
                ? e.create.destination.existing_file.pointee.pathString
                : join(e.create.destination.new_path.dir, e.create.destination.new_path.filename)]
        case ES_EVENT_TYPE_AUTH_SETMODE: paths = [e.setmode.target.pointee.pathString]
        case ES_EVENT_TYPE_AUTH_SETOWNER: paths = [e.setowner.target.pointee.pathString]
        case ES_EVENT_TYPE_AUTH_SETFLAGS: paths = [e.setflags.target.pointee.pathString]
        case ES_EVENT_TYPE_AUTH_SETEXTATTR: paths = [e.setextattr.target.pointee.pathString]
        case ES_EVENT_TYPE_AUTH_DELETEEXTATTR: paths = [e.deleteextattr.target.pointee.pathString]
        case ES_EVENT_TYPE_AUTH_SETACL: paths = [e.setacl.target.pointee.pathString]
        case ES_EVENT_TYPE_AUTH_EXCHANGEDATA:
            paths = [e.exchangedata.file1.pointee.pathString, e.exchangedata.file2.pointee.pathString]
        case ES_EVENT_TYPE_AUTH_CLONE:
            paths = [e.clone.source.pointee.pathString, join(e.clone.target_dir, e.clone.target_name)]
        default:
            es_respond_auth_result(client, msg, ES_AUTH_RESULT_ALLOW, false)
            return
        }
        let d = policy.modification(of: paths, by: r)
        es_respond_auth_result(client, msg, d == .allow ? ES_AUTH_RESULT_ALLOW : ES_AUTH_RESULT_DENY, false)
        if d == .deny, let first = paths.first(where: policy.isProtected) ?? paths.first {
            report(msg, action, action == .rename ? paths[0] : first, newPath)
        }
    }

    /// Reports a denied attempt by any process: unified log always, chain
    /// through the core (recorded as `sensor.tamper` when the process
    /// belongs to an agent session).
    private func report(_ msg: UnsafePointer<es_message_t>, _ action: FileAction, _ path: String, _ newPath: String?) {
        let p = msg.process
        log.warning("denied \(action.rawValue, privacy: .public) on \(path, privacy: .public) by pid \(p.pid) (\(p.path, privacy: .public))")
        core.submit(.file(timeNs: msg.timeNs, pid: p.pid, action: action, path: path,
                          newPath: action == .rename ? (newPath ?? "") : nil))
    }

    // MARK: - Observer (NOTIFY)

    private func observe(_ msg: UnsafePointer<es_message_t>) {
        trackSequence(msg)
        let t = msg.timeNs
        let p = msg.process
        let e = msg.pointee.event
        let obs: Observation?
        switch msg.pointee.event_type {
        case ES_EVENT_TYPE_NOTIFY_EXEC:
            var exec = e.exec
            let target = exec.target.pointee
            let count = es_exec_arg_count(&exec)
            var args: [String] = []
            args.reserveCapacity(Int(min(count, UInt32(ArgvBounds.maxArgs))))
            for i in 0..<min(count, UInt32(ArgvBounds.maxArgs + 1)) {
                args.append(es_exec_arg(&exec, i).string)
            }
            let (argv, truncated) = ArgvBounds.apply(args)
            let cwd: String? = msg.pointee.version >= 3 ? exec.cwd.pointee.pathString : nil
            obs = .exec(timeNs: t, pid: target.pid, ppid: UInt32(bitPattern: target.ppid), uid: target.audit_token.ruid,
                        path: target.path, argv: argv, argvTruncated: truncated || count > UInt32(argv.count),
                        cwd: cwd, preexisting: false)
        case ES_EVENT_TYPE_NOTIFY_FORK:
            obs = .fork(timeNs: t, pid: p.pid, childPid: e.fork.child.pointee.pid)
        case ES_EVENT_TYPE_NOTIFY_EXIT:
            let stat = e.exit.stat
            let exited = (stat & 0x7f) == 0
            obs = .exit(timeNs: t, pid: p.pid, code: exited ? (stat >> 8) & 0xff : nil)
        case ES_EVENT_TYPE_NOTIFY_OPEN:
            let writes = (e.open.fflag & (FWRITE_FLAG | O_APPEND_FLAG | O_TRUNC_FLAG)) != 0
            obs = .file(timeNs: t, pid: p.pid, action: writes ? .write : .open, path: e.open.file.pointee.pathString, newPath: nil)
        case ES_EVENT_TYPE_NOTIFY_CLOSE:
            obs = e.close.modified
                ? .file(timeNs: t, pid: p.pid, action: .write, path: e.close.target.pointee.pathString, newPath: nil)
                : nil
        case ES_EVENT_TYPE_NOTIFY_CREATE:
            let path = e.create.destination_type == ES_DESTINATION_TYPE_EXISTING_FILE
                ? e.create.destination.existing_file.pointee.pathString
                : join(e.create.destination.new_path.dir, e.create.destination.new_path.filename)
            obs = .file(timeNs: t, pid: p.pid, action: .write, path: path, newPath: nil)
        case ES_EVENT_TYPE_NOTIFY_UNLINK:
            obs = .file(timeNs: t, pid: p.pid, action: .delete, path: e.unlink.target.pointee.pathString, newPath: nil)
        case ES_EVENT_TYPE_NOTIFY_RENAME:
            let dst = e.rename.destination_type == ES_DESTINATION_TYPE_EXISTING_FILE
                ? e.rename.destination.existing_file.pointee.pathString
                : join(e.rename.destination.new_path.dir, e.rename.destination.new_path.filename)
            obs = .file(timeNs: t, pid: p.pid, action: .rename, path: e.rename.source.pointee.pathString, newPath: dst)
        case ES_EVENT_TYPE_NOTIFY_LINK:
            obs = .file(timeNs: t, pid: p.pid, action: .write, path: join(e.link.target_dir, e.link.target_filename), newPath: nil)
        case ES_EVENT_TYPE_NOTIFY_TRUNCATE:
            obs = .file(timeNs: t, pid: p.pid, action: .write, path: e.truncate.target.pointee.pathString, newPath: nil)
        default:
            obs = nil
        }
        if let obs { core.submit(obs) }
    }

    /// Endpoint Security numbers messages per client: a jump means that
    /// messages were dropped; the core records it as a `sensor.gap`.
    private func trackSequence(_ msg: UnsafePointer<es_message_t>) {
        guard msg.pointee.version >= 4 else { return }
        let seq = msg.pointee.global_seq_num
        seqLock.lock()
        let last = lastSeq
        lastSeq = seq
        seqLock.unlock()
        if last != 0 && seq > last + 1 {
            core.lost(seq - last - 1)
        }
    }
}
