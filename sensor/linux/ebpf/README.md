# Undenia eBPF programs

The programs the Linux sensor loads into the kernel: process, file, network
and tamper tracepoints, with a ring buffer to user space. See
[`../README.md`](../README.md) for the build and the threat model.

## License

`Apache-2.0 OR GPL-2.0-only`, at your option.

The Linux kernel only allows programs that declare a GPL-compatible license to
call some helpers these programs need (`bpf_probe_read_*_str`). The compiled
object therefore declares `GPL` to the kernel and is distributed under
GPL-2.0-only. The source stays available under Apache-2.0 as well.

Contributions to this directory are accepted under both licenses (Developer
Certificate of Origin). License texts: [`LICENSE`](../../../LICENSE) and
[`LICENSES/GPL-2.0-only.txt`](../../../LICENSES/GPL-2.0-only.txt).
