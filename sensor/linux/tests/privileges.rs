// SPDX-License-Identifier: Apache-2.0

//! Privilege drop, in a test binary without the libtest harness: dropping
//! credentials is per thread, so it must run on the only thread.

#![allow(clippy::unwrap_used, clippy::expect_used, clippy::panic, missing_docs)]

#[cfg(target_os = "linux")]
fn main() {
    use rustix::thread::{capabilities, CapabilitySet};
    use undenia_sensor_linux::privileges::{drop_privileges, needed_capabilities};
    let before = capabilities(None).unwrap();
    // The check runs without any capability, and gives them back.
    let needed = needed_capabilities(|| capabilities(None).unwrap().effective.is_empty());
    assert_eq!(needed.unwrap(), CapabilitySet::empty());
    assert_eq!(capabilities(None).unwrap(), before);
    match needed_capabilities(|| false) {
        Ok(c) => assert_eq!(c, CapabilitySet::BPF),
        Err(_) => assert!(!before.permitted.contains(CapabilitySet::BPF)),
    }
    let none = CapabilitySet::empty();
    drop_privileges(None, none).unwrap();
    let c = capabilities(None).unwrap();
    assert!(c.effective.is_empty() && c.permitted.is_empty() && c.inheritable.is_empty());
    // Irreversible: raising a capability again must fail.
    let mut again = c;
    again.effective = undenia_sensor_linux::privileges::load_capabilities();
    assert!(rustix::thread::set_capabilities(None, again).is_err());
    // A second thread makes the drop refuse to run.
    let h = std::thread::spawn(|| std::thread::sleep(std::time::Duration::from_millis(300)));
    assert!(drop_privileges(None, none).is_err());
    h.join().unwrap();
    println!("privileges: ok");
}

#[cfg(not(target_os = "linux"))]
fn main() {}
