// SPDX-License-Identifier: Apache-2.0

import Darwin
import Foundation
import UndeniaCore

/// Lists the processes running when the extension starts, so that agents
/// started earlier are followed (`preexisting` exec observations, oldest
/// first so that parents come before their children).
public enum ProcessScanner {
    public static func scan(excluding selfPid: pid_t = getpid()) -> [Observation] {
        let count = proc_listallpids(nil, 0)
        guard count > 0 else { return [] }
        var pids = [pid_t](repeating: 0, count: Int(count) + 64)
        let n = pids.withUnsafeMutableBytes { proc_listallpids($0.baseAddress, Int32($0.count)) }
        guard n > 0 else { return [] }
        var found: [(start: UInt64, obs: Observation)] = []
        for pid in pids.prefix(Int(n)) where pid > 0 && pid != selfPid {
            var info = proc_bsdinfo()
            let size = Int32(MemoryLayout<proc_bsdinfo>.size)
            guard proc_pidinfo(pid, PROC_PIDTBSDINFO, 0, &info, size) == size else { continue }
            var pathBuf = [CChar](repeating: 0, count: Int(MAXPATHLEN) * 4)
            let pathLen = proc_pidpath(pid, &pathBuf, UInt32(pathBuf.count))
            var path = pathLen > 0 ? String(cString: pathBuf) : ""
            var argv: [String] = []
            if let (exe, args) = arguments(pid) {
                argv = args
                if path.isEmpty { path = exe }
            }
            let (bounded, truncated) = ArgvBounds.apply(argv)
            let start = unixNanos(seconds: Int(info.pbi_start_tvsec), nanoseconds: Int(info.pbi_start_tvusec) * 1000)
            found.append((start, .exec(timeNs: start, pid: UInt32(pid), ppid: info.pbi_ppid, uid: info.pbi_ruid,
                                       path: path, argv: bounded, argvTruncated: truncated, cwd: nil, preexisting: true)))
        }
        return found.sorted { $0.start < $1.start }.map(\.obs)
    }

    /// `KERN_PROCARGS2` of a process (root can read every process).
    static func arguments(_ pid: pid_t) -> (String, [String])? {
        var mib: [Int32] = [CTL_KERN, KERN_PROCARGS2, pid]
        var size = 0
        guard sysctl(&mib, 3, nil, &size, nil, 0) == 0, size > 0, size <= 4 * 1024 * 1024 else { return nil }
        var buf = [UInt8](repeating: 0, count: size)
        guard sysctl(&mib, 3, &buf, &size, nil, 0) == 0 else { return nil }
        return ProcArgs.parse(Data(buf.prefix(size)))
    }
}
