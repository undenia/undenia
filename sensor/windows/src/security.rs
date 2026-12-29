// SPDX-License-Identifier: Apache-2.0

//! Security descriptors of the sensor's files, pipe and service (SDDL).
//!
//! All descriptors are *protected* (`P`): they do not inherit permissions
//! from the parent folder, so a permissive `%ProgramData%` cannot widen them.
//!
//! | Object | Who | Rights |
//! | --- | --- | --- |
//! | `%ProgramData%\Undenia` (configuration) | SYSTEM, Administrators | full |
//! | `…\state` (sensor id) | SYSTEM full, Administrators read |
//! | `…\state\keys`, `…\state\buffer` | SYSTEM only | full |
//! | SDK pipe | SYSTEM, Administrators, allowed SIDs | read/write data, no instance creation; network logons denied |
//! | Control pipe | SYSTEM, Administrators | read/write data, no instance creation; network logons denied |
//! | Service object | SYSTEM full; Administrators query, start, stop, read; Interactive users query status |
//!
//! [`dacl_grants_only`] checks an existing descriptor before a secret is
//! read: a key file that someone else could read is refused, not repaired.

/// Configuration directory.
pub const SDDL_CONFIG_DIR: &str = "D:P(A;OICI;FA;;;SY)(A;OICI;FA;;;BA)";
/// State directory (the sensor id is not secret).
pub const SDDL_STATE_DIR: &str = "D:P(A;OICI;FA;;;SY)(A;OICI;FRFX;;;BA)";
/// Keys and buffer directories, and every file in them.
pub const SDDL_PRIVATE: &str = "D:P(A;OICI;FA;;;SY)";
/// Export directory (`upload.mode = "file"`): administrators read exports.
pub const SDDL_EXPORT_DIR: &str = "D:P(A;OICI;FA;;;SY)(A;OICI;FRFX;;;BA)";

/// Control pipe (`enroll`, `pubkey`): SYSTEM serves, Administrators read and
/// write data without the right to create an instance
/// ([`PIPE_CLIENT_RIGHTS`]); network logons denied.
pub const SDDL_CONTROL_PIPE: &str = "D:P(D;;GA;;;NU)(A;;GA;;;SY)(A;;0x00100083;;;BA)";

/// Service object DACL (applied with `sc.exe sdset` or the installer):
/// SYSTEM full control; Administrators query config/status, start, stop,
/// pause, interrogate, read control (no change of configuration through
/// the service object without taking ownership); interactive users query
/// status only.
pub const SDDL_SERVICE: &str =
    "D:(A;;CCDCLCSWRPWPDTLOCRSDRCWDWO;;;SY)(A;;CCLCSWRPWPLOCRRC;;;BA)(A;;LCRP;;;IU)";

/// Pipe rights granted to clients: `FILE_READ_DATA | FILE_WRITE_DATA |
/// FILE_READ_ATTRIBUTES | SYNCHRONIZE`. `GENERIC_WRITE` is avoided because
/// it includes `FILE_CREATE_PIPE_INSTANCE`, which would let a client create a
/// rogue instance of the pipe.
pub const PIPE_CLIENT_RIGHTS: u32 = 0x0010_0083;

/// Builds the pipe descriptor for the allowed SIDs (already validated with
/// [`crate::config::is_sid_string`]).
pub fn pipe_sddl(allowed_sids: &[String]) -> String {
    let mut s = String::from("D:P(D;;GA;;;NU)(A;;GA;;;SY)");
    s.push_str(&format!("(A;;{PIPE_CLIENT_RIGHTS:#010x};;;BA)"));
    for sid in allowed_sids {
        s.push_str(&format!("(A;;{PIPE_CLIENT_RIGHTS:#010x};;;{sid})"));
    }
    s
}

/// One access control entry of a DACL in SDDL form.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Ace {
    /// `A` (allow), `D` (deny), …
    pub kind: String,
    /// Rights (`FA`, `0x1f01ff`, …).
    pub rights: String,
    /// Trustee (`SY`, `BA`, `S-1-5-…`).
    pub sid: String,
}

/// Extracts the ACEs of the DACL of an SDDL string. Returns `None` when the
/// string has no parsable DACL.
pub fn parse_dacl(sddl: &str) -> Option<Vec<Ace>> {
    let start = sddl.find("D:")? + 2;
    let rest = &sddl[start..];
    // The DACL ends where the SACL starts.
    let rest = rest.split("S:").next().unwrap_or(rest);
    let mut aces = Vec::new();
    let mut i = 0;
    let b = rest.as_bytes();
    while i < b.len() {
        if b[i] == b'(' {
            let end = rest[i..].find(')')? + i;
            let f: Vec<&str> = rest[i + 1..end].split(';').collect();
            if f.len() < 6 {
                return None;
            }
            aces.push(Ace {
                kind: f[0].to_owned(),
                rights: f[2].to_owned(),
                sid: f[5].to_owned(),
            });
            i = end + 1;
        } else {
            i += 1;
        }
    }
    Some(aces)
}

/// Whether every allow ACE of the descriptor's DACL is for one of `allowed`
/// trustees (deny ACEs are fine). A missing (null) DACL grants everyone and
/// fails the check.
pub fn dacl_grants_only(sddl: &str, allowed: &[&str]) -> bool {
    let Some(aces) = parse_dacl(sddl) else {
        return false;
    };
    if sddl.contains("D:NO_ACCESS_CONTROL") {
        return false;
    }
    aces.iter()
        .filter(|a| a.kind.starts_with('A') || a.kind == "XA")
        .all(|a| allowed.iter().any(|s| s.eq_ignore_ascii_case(&a.sid)))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn pipe_descriptor() {
        let s = pipe_sddl(&["S-1-5-11".into()]);
        assert!(s.starts_with("D:P(D;;GA;;;NU)"));
        assert!(s.contains("(A;;0x00100083;;;S-1-5-11)"));
        assert!(!s.contains("GW"));
        let aces = parse_dacl(&s).unwrap();
        assert_eq!(aces.len(), 4);
        assert_eq!(aces[0].kind, "D");
    }

    #[test]
    fn checks_grants() {
        assert!(dacl_grants_only(SDDL_PRIVATE, &["SY"]));
        assert!(dacl_grants_only(
            "O:SYG:SYD:PAI(A;;FA;;;SY)(D;;FA;;;WD)",
            &["SY"]
        ));
        assert!(!dacl_grants_only(
            "O:SYG:SYD:PAI(A;;FA;;;SY)(A;;FR;;;BU)",
            &["SY"]
        ));
        assert!(!dacl_grants_only(SDDL_STATE_DIR, &["SY"]));
        assert!(dacl_grants_only(SDDL_STATE_DIR, &["SY", "BA"]));
        assert!(!dacl_grants_only("O:SYG:SY", &["SY"]));
        assert!(!dacl_grants_only("D:NO_ACCESS_CONTROL", &["SY"]));
        assert!(!dacl_grants_only("D:(A;;FA;;", &["SY"]));
        // A SACL after the DACL is not read as ACEs of the DACL.
        assert!(dacl_grants_only(
            "D:P(A;;FA;;;SY)S:(AU;FA;FA;;;WD)",
            &["SY"]
        ));
    }

    #[test]
    fn service_descriptor_has_no_write_for_admins() {
        let aces = parse_dacl(SDDL_SERVICE).unwrap();
        let ba = aces.iter().find(|a| a.sid == "BA").unwrap();
        // DC (change config), WD (write DAC), WO (write owner) and SD
        // (delete) stay with SYSTEM.
        for r in ["DC", "WD", "WO", "SD"] {
            assert!(!ba.rights.contains(r), "{r}");
        }
        assert!(
            ba.rights.contains("WP"),
            "administrators can stop the service"
        );
    }
}
