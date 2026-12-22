// SPDX-License-Identifier: Apache-2.0

//! UUID v7 identifiers and RFC 3339 timestamps, both with a single accepted
//! textual form.

use core::fmt;
use core::str::FromStr;
use serde::{de, Deserialize, Deserializer, Serialize, Serializer};

use crate::error::{FormatError, Result};

/// A UUID version 7 (RFC 9562), always written as a lowercase hyphenated string.
#[derive(Clone, Copy, PartialEq, Eq, Hash, PartialOrd, Ord)]
pub struct Uuid7([u8; 16]);

impl Uuid7 {
    /// Builds a UUID v7 from a Unix timestamp in milliseconds (48 bits used)
    /// and 10 random bytes. Version and variant bits are overwritten.
    ///
    /// The caller supplies the randomness: use a CSPRNG in production.
    pub fn from_parts(unix_ms: u64, rand: [u8; 10]) -> Self {
        let mut b = [0u8; 16];
        let ms = unix_ms.to_be_bytes();
        b[..6].copy_from_slice(&ms[2..8]);
        b[6..].copy_from_slice(&rand);
        b[6] = 0x70 | (b[6] & 0x0f);
        b[8] = 0x80 | (b[8] & 0x3f);
        Self(b)
    }

    /// The raw 16 bytes.
    pub fn as_bytes(&self) -> &[u8; 16] {
        &self.0
    }

    /// The embedded Unix timestamp in milliseconds.
    pub fn unix_ms(&self) -> u64 {
        let mut ms = [0u8; 8];
        ms[2..].copy_from_slice(&self.0[..6]);
        u64::from_be_bytes(ms)
    }

    /// Parses the lowercase hyphenated form and checks version 7 and variant `10`.
    pub fn parse(s: &str, field: &'static str) -> Result<Self> {
        let s = s.as_bytes();
        if s.len() != 36 {
            return Err(FormatError::field(field, "UUID must be 36 characters"));
        }
        let mut out = [0u8; 16];
        let mut n = 0usize;
        let mut i = 0usize;
        while i < 36 {
            if matches!(i, 8 | 13 | 18 | 23) {
                if s[i] != b'-' {
                    return Err(FormatError::field(field, "UUID must be hyphenated"));
                }
                i += 1;
                continue;
            }
            let hi =
                hex_val(s[i]).ok_or(FormatError::field(field, "UUID must be lowercase hex"))?;
            let lo =
                hex_val(s[i + 1]).ok_or(FormatError::field(field, "UUID must be lowercase hex"))?;
            out[n] = (hi << 4) | lo;
            n += 1;
            i += 2;
        }
        if out[6] >> 4 != 7 {
            return Err(FormatError::field(field, "UUID version must be 7"));
        }
        if out[8] >> 6 != 0b10 {
            return Err(FormatError::field(field, "UUID variant must be RFC 9562"));
        }
        Ok(Self(out))
    }
}

fn hex_val(c: u8) -> Option<u8> {
    match c {
        b'0'..=b'9' => Some(c - b'0'),
        b'a'..=b'f' => Some(c - b'a' + 10),
        _ => None,
    }
}

impl fmt::Display for Uuid7 {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        for (i, b) in self.0.iter().enumerate() {
            if matches!(i, 4 | 6 | 8 | 10) {
                f.write_str("-")?;
            }
            write!(f, "{b:02x}")?;
        }
        Ok(())
    }
}

impl fmt::Debug for Uuid7 {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        write!(f, "Uuid7({self})")
    }
}

impl FromStr for Uuid7 {
    type Err = FormatError;
    fn from_str(s: &str) -> Result<Self> {
        Self::parse(s, "uuid")
    }
}

impl Serialize for Uuid7 {
    fn serialize<S: Serializer>(&self, s: S) -> core::result::Result<S::Ok, S::Error> {
        s.collect_str(self)
    }
}

impl<'de> Deserialize<'de> for Uuid7 {
    fn deserialize<D: Deserializer<'de>>(d: D) -> core::result::Result<Self, D::Error> {
        let s = <std::borrow::Cow<'de, str>>::deserialize(d)?;
        Self::parse(&s, "uuid").map_err(de::Error::custom)
    }
}

/// An observation time: RFC 3339, UTC, exactly nine fractional digits and `Z`,
/// e.g. `2026-12-08T16:21:00.000000000Z`. Leap seconds (`:60`) are not accepted.
#[derive(Clone, Copy, PartialEq, Eq, Hash, PartialOrd, Ord)]
pub struct Timestamp {
    // Field order gives chronological ordering.
    year: u16,
    month: u8,
    day: u8,
    hour: u8,
    minute: u8,
    second: u8,
    nanos: u32,
}

const fn is_leap(y: u32) -> bool {
    (y.is_multiple_of(4) && !y.is_multiple_of(100)) || y.is_multiple_of(400)
}

const fn days_in_month(y: u32, m: u32) -> u32 {
    match m {
        1 | 3 | 5 | 7 | 8 | 10 | 12 => 31,
        4 | 6 | 9 | 11 => 30,
        2 if is_leap(y) => 29,
        _ => 28,
    }
}

impl Timestamp {
    /// Builds a timestamp from nanoseconds since the Unix epoch.
    /// Returns `None` after year 9999.
    pub fn from_unix_nanos(nanos: u64) -> Option<Self> {
        let secs = nanos / 1_000_000_000;
        let sub = u32::try_from(nanos % 1_000_000_000).ok()?;
        let days = secs / 86_400;
        let rem = secs % 86_400;
        let (y, m, d) = civil_from_days(days);
        if y > 9999 {
            return None;
        }
        Some(Self {
            year: u16::try_from(y).ok()?,
            month: u8::try_from(m).ok()?,
            day: u8::try_from(d).ok()?,
            hour: u8::try_from(rem / 3600).ok()?,
            minute: u8::try_from((rem % 3600) / 60).ok()?,
            second: u8::try_from(rem % 60).ok()?,
            nanos: sub,
        })
    }

    /// Nanoseconds since the Unix epoch, or `None` before 1970.
    pub fn unix_nanos(&self) -> Option<u64> {
        let days = days_from_civil(
            u64::from(self.year),
            u64::from(self.month),
            u64::from(self.day),
        )?;
        let secs = days * 86_400
            + u64::from(self.hour) * 3600
            + u64::from(self.minute) * 60
            + u64::from(self.second);
        secs.checked_mul(1_000_000_000)?
            .checked_add(u64::from(self.nanos))
    }

    /// Parses the exact textual form.
    pub fn parse(s: &str, field: &'static str) -> Result<Self> {
        const BAD: &str = "time must be YYYY-MM-DDTHH:MM:SS.nnnnnnnnnZ";
        let b = s.as_bytes();
        if b.len() != 30 {
            return Err(FormatError::field(field, BAD));
        }
        for (i, sep) in [
            (4, b'-'),
            (7, b'-'),
            (10, b'T'),
            (13, b':'),
            (16, b':'),
            (19, b'.'),
            (29, b'Z'),
        ] {
            if b[i] != sep {
                return Err(FormatError::field(field, BAD));
            }
        }
        let num = |from: usize, to: usize| -> Result<u32> {
            let mut v = 0u32;
            for &c in &b[from..to] {
                if !c.is_ascii_digit() {
                    return Err(FormatError::field(field, BAD));
                }
                v = v * 10 + u32::from(c - b'0');
            }
            Ok(v)
        };
        let year = num(0, 4)?;
        let month = num(5, 7)?;
        let day = num(8, 10)?;
        let hour = num(11, 13)?;
        let minute = num(14, 16)?;
        let second = num(17, 19)?;
        let nanos = num(20, 29)?;
        if !(1..=12).contains(&month) || day == 0 || day > days_in_month(year, month) {
            return Err(FormatError::field(field, "invalid calendar date"));
        }
        if hour > 23 || minute > 59 || second > 59 {
            return Err(FormatError::field(field, "invalid time of day"));
        }
        let narrow = |v: u32| u8::try_from(v).map_err(|_| FormatError::field(field, BAD));
        Ok(Self {
            year: u16::try_from(year).map_err(|_| FormatError::field(field, BAD))?,
            month: narrow(month)?,
            day: narrow(day)?,
            hour: narrow(hour)?,
            minute: narrow(minute)?,
            second: narrow(second)?,
            nanos,
        })
    }
}

/// Days since 1970-01-01 to (year, month, day). Howard Hinnant's algorithm.
fn civil_from_days(z: u64) -> (u64, u64, u64) {
    let z = z + 719_468;
    let era = z / 146_097;
    let doe = z - era * 146_097;
    let yoe = (doe - doe / 1460 + doe / 36_524 - doe / 146_096) / 365;
    let y = yoe + era * 400;
    let doy = doe - (365 * yoe + yoe / 4 - yoe / 100);
    let mp = (5 * doy + 2) / 153;
    let d = doy - (153 * mp + 2) / 5 + 1;
    let m = if mp < 10 { mp + 3 } else { mp - 9 };
    (if m <= 2 { y + 1 } else { y }, m, d)
}

/// (year, month, day) to days since 1970-01-01, `None` before 1970.
fn days_from_civil(y: u64, m: u64, d: u64) -> Option<u64> {
    let y = if m <= 2 { y.checked_sub(1)? } else { y };
    let era = y / 400;
    let yoe = y - era * 400;
    let mp = if m > 2 { m - 3 } else { m + 9 };
    let doy = (153 * mp + 2) / 5 + d - 1;
    let doe = yoe * 365 + yoe / 4 - yoe / 100 + doy;
    (era * 146_097 + doe).checked_sub(719_468)
}

impl fmt::Display for Timestamp {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        write!(
            f,
            "{:04}-{:02}-{:02}T{:02}:{:02}:{:02}.{:09}Z",
            self.year, self.month, self.day, self.hour, self.minute, self.second, self.nanos
        )
    }
}

impl fmt::Debug for Timestamp {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        write!(f, "Timestamp({self})")
    }
}

impl FromStr for Timestamp {
    type Err = FormatError;
    fn from_str(s: &str) -> Result<Self> {
        Self::parse(s, "time")
    }
}

impl Serialize for Timestamp {
    fn serialize<S: Serializer>(&self, s: S) -> core::result::Result<S::Ok, S::Error> {
        s.collect_str(self)
    }
}

impl<'de> Deserialize<'de> for Timestamp {
    fn deserialize<D: Deserializer<'de>>(d: D) -> core::result::Result<Self, D::Error> {
        let s = <std::borrow::Cow<'de, str>>::deserialize(d)?;
        Self::parse(&s, "time").map_err(de::Error::custom)
    }
}

#[cfg(test)]
mod tests {
    #![allow(clippy::unwrap_used)]
    use super::*;

    #[test]
    fn uuid_roundtrip() {
        let u = Uuid7::from_parts(0x0193_a1b2_c3d4, [0xff; 10]);
        let s = u.to_string();
        assert_eq!(s, "0193a1b2-c3d4-7fff-bfff-ffffffffffff");
        assert_eq!(Uuid7::parse(&s, "id").unwrap(), u);
        assert_eq!(u.unix_ms(), 0x0193_a1b2_c3d4);
        assert_eq!(s.parse::<Uuid7>().unwrap(), u);
        assert!(format!("{u:?}").contains(&s));
        assert_eq!(u.as_bytes()[6] >> 4, 7);
    }

    #[test]
    fn uuid_rejects() {
        for bad in [
            "0193A1B2-C3D4-7FFF-BFFF-FFFFFFFFFFFF",  // uppercase
            "0193a1b2-c3d4-4fff-bfff-ffffffffffff",  // v4
            "0193a1b2-c3d4-7fff-7fff-ffffffffffff",  // variant
            "0193a1b2c3d47fffbfffffffffffffffffff",  // no hyphens
            "0193a1b2-c3d4-7fff-bfff-fffffffffff",   // short
            "{193a1b2-c3d4-7fff-bfff-ffffffffffff}", // braces
            "0193a1b2-c3d4-7fff-bfff+ffffffffffff",
            "0193a1b2-c3d4-7fff-bfff-fffffffffffg",
        ] {
            assert!(Uuid7::parse(bad, "id").is_err(), "{bad}");
        }
    }

    #[test]
    fn time_roundtrip() {
        let s = "2026-12-08T16:21:00.000000001Z";
        let t = Timestamp::parse(s, "time").unwrap();
        assert_eq!(t.to_string(), s);
        let n = t.unix_nanos().unwrap();
        assert_eq!(Timestamp::from_unix_nanos(n).unwrap(), t);
        assert_eq!(
            Timestamp::from_unix_nanos(0).unwrap().to_string(),
            "1970-01-01T00:00:00.000000000Z"
        );
        assert!(format!("{t:?}").contains(s));
        assert_eq!(s.parse::<Timestamp>().unwrap(), t);
        assert!(Timestamp::parse("2024-02-29T23:59:59.999999999Z", "t").is_ok());
        assert_eq!(
            Timestamp::parse("1969-12-31T23:59:59.999999999Z", "t")
                .unwrap()
                .unix_nanos(),
            None
        );
        assert!(Timestamp::from_unix_nanos(u64::MAX).is_some());
        // The last day of a 400-year era of the civil calendar algorithm.
        for s in [
            "2000-02-28T23:59:59.999999999Z",
            "2000-02-29T00:00:00.000000000Z",
            "2000-02-29T23:59:59.999999999Z",
            "2000-03-01T00:00:00.000000000Z",
        ] {
            let t = Timestamp::parse(s, "t").unwrap();
            let back = Timestamp::from_unix_nanos(t.unix_nanos().unwrap()).unwrap();
            assert_eq!(back.to_string(), s);
        }
    }

    #[test]
    fn time_rejects() {
        for bad in [
            "2026-12-08T16:21:00Z",
            "2026-12-08T16:21:00.000Z",
            "2026-12-08T16:21:00.000000000+00:00",
            "2026-12-08t16:21:00.000000000Z",
            "2026-12-08T16:21:00.000000000z",
            "2026-13-08T16:21:00.000000000Z",
            "2026-00-08T16:21:00.000000000Z",
            "2026-02-29T16:21:00.000000000Z",
            "2026-12-00T16:21:00.000000000Z",
            "2026-12-08T24:00:00.000000000Z",
            "2026-12-08T23:60:00.000000000Z",
            "2026-12-08T23:59:60.000000000Z",
            "2026-12-08T23:59:5a.000000000Z",
            "+026-12-08T23:59:59.000000000Z",
            "2026-12-08 23:59:59.000000000Z",
        ] {
            assert!(Timestamp::parse(bad, "t").is_err(), "{bad}");
        }
        assert!(Timestamp::parse("1900-02-29T00:00:00.000000000Z", "t").is_err());
        assert!(Timestamp::parse("2000-02-29T00:00:00.000000000Z", "t").is_ok());
    }

    #[test]
    fn civil_roundtrip_many_days() {
        for d in (0..3_000_000u64).step_by(997) {
            let (y, m, dd) = civil_from_days(d);
            assert_eq!(days_from_civil(y, m, dd), Some(d));
        }
    }
}
