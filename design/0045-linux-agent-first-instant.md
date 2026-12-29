# 0045 — Linux sensor: an agent's first instants

- Status: Draft
- Authors: The Undenia Authors
- Discussion: #189

## Summary

The Linux sensor recorded nothing of what an agent did between its exec and the moment user space recognized it. The kernel now records every new program provisionally until user space decides. The sensor keeps the records of agents and discards the others. What cannot be recorded is declared.

## Motivation

The rules that recognize an agent (names, arguments, control groups) run in user space, after the exec record is read. The kernel only recorded processes user space had already pointed out, so an agent that wrote a file at once left an exec and an exit, without the file, and nothing said so. The delay is under a millisecond on an idle machine and has no bound on a busy one. An agent, or whoever controls the machine's load, could use it. A child forked in that window was not followed either.

## Design

### Observation

| Moment | Kernel | User space |
| --- | --- | --- |
| Exec of a process that is not tracked | adds it to `PROBATION` with the time of the exec, writes the exec record | |
| Fork, exit, file, connection of a process in `PROBATION` | writes the record with the `PROVISIONAL` bit; a child enters `PROBATION` too | |
| The exec record is read, and a rule matches | | adds the process to `TRACKED`, keeps its provisional records and those of its children |
| No rule matches | | writes the time of the exec in `CLEARED`, discards the provisional records |
| Next operation | stops recording if `CLEARED` is at least as recent as the observation | |

Records of one process keep their order in the ring buffer, so the exec is always read first.

`PROBATION` is written by the kernel only and `CLEARED` by user space only. A shell that runs `exec claude` changes program while user space still handles the shell: dismissing the shell carries the shell's time, older than the new observation, and does not end it.

### Losses

- Provisional file and network records use at most half of the ring buffer. The other half is left to known agents, so other programs cannot push their records out.
- An operation left out for that reason, or because user space took more than 10 seconds, is counted in `PROBATION`. When the process turns out to be an agent, the count is declared with a `sensor.gap` (`buffer_overflow`). Otherwise it is of no interest.
- Fork and exit records are small and are always written: losing one would lose a whole branch of descendants.

### Privacy

For the time of the decision, file paths and connections of programs that are not agents now reach the sensor's memory. They are discarded there: not stored, sent or logged. Exec records of every process already reached it, arguments included.

### Older kernels

Testing this on Linux 5.15 showed two defects of the privilege drop, fixed with it:

- Before 6.4, a library reads `/proc/self/auxv`, which is closed to the process once it has changed user: the sensor stopped. The values are now read before.
- Before 5.19, a kernel that refuses eBPF to unprivileged users refuses them their own maps. The sensor could not add an agent to `TRACKED`. It now tries without any capability before the drop, and keeps `CAP_BPF` only if the kernel refuses. `CAP_BPF` alone does not allow tracing programs (`CAP_PERFMON`) and is not inherited by another program.

## Alternatives

- **Match agent names in the kernel.** Rules also use arguments, paths with wildcards and control groups. Two implementations of the rules could disagree, and the kernel one would be limited by the verifier.
- **Declare the window without closing it.** Every agent session would start with a gap, and evidence would be missing where it is easiest to hide something.
- **Stop each new process until the decision.** The sensor would slow down every program of the machine, and a stopped sensor would block it.
- **Keep the records in the kernel until the decision.** Needs memory per process and a copy later, for the same privacy: the sensor discards at once.

## Validation

`sensor/linux/scripts/vm-test.sh` boots a kernel with the sensor. It stops the sensor's process, runs an agent, a program that is not one and a shell that becomes an agent, then lets the sensor continue: the window is as long as the agents' lives. Every write, connection and exit of the agents and of their children is recorded, nothing of the other program is, and of 12,000 file operations made while the sensor is stopped, those not recorded are declared. It passes on Linux 5.15, 6.1 and 7.0, and CI runs it on 5.15 and 6.1.
