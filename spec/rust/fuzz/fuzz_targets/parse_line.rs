// SPDX-License-Identifier: Apache-2.0

//! Any accepted line must re-encode to a canonical form that parses back to
//! the same value, with the same entry hash.

#![no_main]

use libfuzzer_sys::fuzz_target;
use undenia_format::Line;

fuzz_target!(|data: &[u8]| {
    if let Ok(line) = Line::parse(data) {
        let canonical = line.to_jcs();
        let again = Line::parse(&canonical).expect("canonical form must parse");
        assert_eq!(again, line);
        assert_eq!(again.to_jcs(), canonical);
        if let (Line::Event(a), Line::Event(b)) = (&line, &again) {
            assert_eq!(a.entry_hash(), b.entry_hash());
        }
    }
});
