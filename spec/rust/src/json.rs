// SPDX-License-Identifier: Apache-2.0

//! Strict JSON parsing for untrusted input.
//!
//! On top of RFC 8259 this parser rejects duplicate member names, numbers that
//! are not integers within ±(2^53−1), and nesting deeper than [`MAX_DEPTH`].
//! Together these guarantee that every implementation reads a line the same
//! way and that its JCS form is unambiguous.
//!
//! Note: this module relies on `serde_json` being built without the
//! `arbitrary_precision` feature (numbers would then arrive as maps).

use core::fmt;
use serde::de::{self, DeserializeSeed, MapAccess, SeqAccess, Visitor};
use serde_json::{Map, Value};

use crate::error::{FormatError, Result};

/// Largest integer allowed anywhere in an event or checkpoint: 2^53 − 1.
pub const MAX_SAFE_INTEGER: u64 = (1 << 53) - 1;

/// Maximum nesting depth of JSON arrays and objects in a line.
pub const MAX_DEPTH: usize = 64;

/// Maximum size of one JSONL line, in bytes (excluding the line terminator).
pub const MAX_LINE_BYTES: usize = 1 << 20;

/// Parses one JSON text with the strict rules above.
pub fn parse_strict(input: &[u8]) -> Result<Value> {
    if input.len() > MAX_LINE_BYTES {
        return Err(FormatError::TooLarge {
            what: "line",
            size: input.len(),
            max: MAX_LINE_BYTES,
        });
    }
    let mut de = serde_json::Deserializer::from_slice(input);
    let mut problem: Option<FormatError> = None;
    let seed = StrictSeed {
        depth: 0,
        problem: &mut problem,
    };
    let parsed = seed.deserialize(&mut de);
    match parsed {
        Ok(v) => {
            de.end().map_err(|e| FormatError::Json(short(&e)))?;
            Ok(v)
        }
        Err(e) => Err(problem.unwrap_or_else(|| FormatError::Json(short(&e)))),
    }
}

fn short(e: &serde_json::Error) -> String {
    // serde_json messages never contain large excerpts, but stay defensive.
    crate::error::sanitize_for_display(&e.to_string(), 200)
}

struct StrictSeed<'p> {
    depth: usize,
    problem: &'p mut Option<FormatError>,
}

impl StrictSeed<'_> {
    fn fail<E: de::Error>(&mut self, err: FormatError) -> E {
        let msg = err.to_string();
        *self.problem = Some(err);
        E::custom(msg)
    }
}

impl<'de> DeserializeSeed<'de> for StrictSeed<'_> {
    type Value = Value;
    fn deserialize<D: de::Deserializer<'de>>(self, d: D) -> core::result::Result<Value, D::Error> {
        d.deserialize_any(self)
    }
}

fn int_value<E: de::Error>(
    seed: &mut StrictSeed<'_>,
    neg: bool,
    magnitude: u64,
) -> core::result::Result<Value, E> {
    if magnitude > MAX_SAFE_INTEGER {
        return Err(seed.fail(FormatError::IntegerOutOfRange));
    }
    if neg {
        // magnitude ≤ 2^53−1 so the conversion cannot fail.
        let v = i64::try_from(magnitude).map_err(|_| seed.fail(FormatError::IntegerOutOfRange))?;
        Ok(Value::from(-v))
    } else {
        Ok(Value::from(magnitude))
    }
}

impl<'de> Visitor<'de> for StrictSeed<'_> {
    type Value = Value;

    fn expecting(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.write_str("a JSON value")
    }

    fn visit_bool<E: de::Error>(self, v: bool) -> core::result::Result<Value, E> {
        Ok(Value::Bool(v))
    }

    fn visit_i64<E: de::Error>(mut self, v: i64) -> core::result::Result<Value, E> {
        int_value(&mut self, v < 0, v.unsigned_abs())
    }

    fn visit_u64<E: de::Error>(mut self, v: u64) -> core::result::Result<Value, E> {
        int_value(&mut self, false, v)
    }

    fn visit_f64<E: de::Error>(mut self, _v: f64) -> core::result::Result<Value, E> {
        Err(self.fail(FormatError::NonIntegerNumber))
    }

    fn visit_str<E: de::Error>(self, v: &str) -> core::result::Result<Value, E> {
        Ok(Value::String(v.to_owned()))
    }

    fn visit_string<E: de::Error>(self, v: String) -> core::result::Result<Value, E> {
        Ok(Value::String(v))
    }

    fn visit_unit<E: de::Error>(self) -> core::result::Result<Value, E> {
        Ok(Value::Null)
    }

    fn visit_seq<A: SeqAccess<'de>>(mut self, mut seq: A) -> core::result::Result<Value, A::Error> {
        if self.depth >= MAX_DEPTH {
            return Err(self.fail(FormatError::TooDeep { max: MAX_DEPTH }));
        }
        let mut out = Vec::new();
        loop {
            let child = StrictSeed {
                depth: self.depth + 1,
                problem: &mut *self.problem,
            };
            match seq.next_element_seed(child)? {
                Some(v) => out.push(v),
                None => break,
            }
        }
        Ok(Value::Array(out))
    }

    fn visit_map<A: MapAccess<'de>>(mut self, mut map: A) -> core::result::Result<Value, A::Error> {
        if self.depth >= MAX_DEPTH {
            return Err(self.fail(FormatError::TooDeep { max: MAX_DEPTH }));
        }
        let mut out = Map::new();
        while let Some(key) = map.next_key::<String>()? {
            if out.contains_key(&key) {
                return Err(self.fail(FormatError::DuplicateKey));
            }
            let child = StrictSeed {
                depth: self.depth + 1,
                problem: &mut *self.problem,
            };
            let v = map.next_value_seed(child)?;
            out.insert(key, v);
        }
        Ok(Value::Object(out))
    }
}

/// Checks that every number in `v` is an integer within ±(2^53−1) and that
/// nesting stays within [`MAX_DEPTH`]. Used on values built in memory.
pub fn check_value(v: &Value) -> Result<()> {
    check_value_at(v, 0)
}

/// Like [`check_value`] for a value nested `depth` levels deep in its line.
pub fn check_value_at(v: &Value, depth: usize) -> Result<()> {
    fn walk(v: &Value, depth: usize) -> Result<()> {
        match v {
            Value::Number(n) => {
                if let Some(u) = n.as_u64() {
                    if u > MAX_SAFE_INTEGER {
                        return Err(FormatError::IntegerOutOfRange);
                    }
                } else if let Some(i) = n.as_i64() {
                    if i.unsigned_abs() > MAX_SAFE_INTEGER {
                        return Err(FormatError::IntegerOutOfRange);
                    }
                } else {
                    return Err(FormatError::NonIntegerNumber);
                }
                Ok(())
            }
            Value::Array(a) => {
                if depth >= MAX_DEPTH {
                    return Err(FormatError::TooDeep { max: MAX_DEPTH });
                }
                a.iter().try_for_each(|x| walk(x, depth + 1))
            }
            Value::Object(o) => {
                if depth >= MAX_DEPTH {
                    return Err(FormatError::TooDeep { max: MAX_DEPTH });
                }
                o.values().try_for_each(|x| walk(x, depth + 1))
            }
            _ => Ok(()),
        }
    }
    walk(v, depth)
}

#[cfg(test)]
mod tests {
    #![allow(clippy::unwrap_used)]
    use super::*;
    use serde_json::json;

    #[test]
    fn accepts_plain_json() {
        let v =
            parse_strict(br#"{"a":[1,-2,true,null,"x",{"b":{}}],"c":9007199254740991}"#).unwrap();
        assert_eq!(
            v,
            json!({"a":[1,-2,true,null,"x",{"b":{}}],"c":9007199254740991u64})
        );
        assert_eq!(
            parse_strict(b"-9007199254740991").unwrap(),
            json!(-9007199254740991i64)
        );
        assert_eq!(parse_strict(b" 0 ").unwrap(), json!(0));
    }

    #[test]
    fn rejects_non_strict() {
        assert_eq!(
            parse_strict(br#"{"a":1,"a":1}"#),
            Err(FormatError::DuplicateKey)
        );
        assert_eq!(
            parse_strict(br#"{"a":{"b":1,"b":2}}"#),
            Err(FormatError::DuplicateKey)
        );
        // Escaped and unescaped spellings of the same name are duplicates.
        assert_eq!(
            parse_strict(br#"{"a":1,"\u0061":2}"#),
            Err(FormatError::DuplicateKey)
        );
        assert_eq!(parse_strict(b"1.0"), Err(FormatError::NonIntegerNumber));
        assert_eq!(parse_strict(b"1e2"), Err(FormatError::NonIntegerNumber));
        assert_eq!(parse_strict(b"-0"), Err(FormatError::NonIntegerNumber));
        assert_eq!(
            parse_strict(b"9007199254740992"),
            Err(FormatError::IntegerOutOfRange)
        );
        assert_eq!(
            parse_strict(b"-9007199254740992"),
            Err(FormatError::IntegerOutOfRange)
        );
        assert_eq!(
            parse_strict(b"18446744073709551616"),
            Err(FormatError::NonIntegerNumber)
        );
        assert!(matches!(parse_strict(b"{} x"), Err(FormatError::Json(_))));
        assert!(matches!(
            parse_strict(b"\"\\ud800\""),
            Err(FormatError::Json(_))
        ));
        assert!(matches!(
            parse_strict(b"\"\xff\""),
            Err(FormatError::Json(_))
        ));
        assert!(matches!(parse_strict(b"[1,]"), Err(FormatError::Json(_))));
        assert!(matches!(parse_strict(b"NaN"), Err(FormatError::Json(_))));
        assert!(matches!(parse_strict(b""), Err(FormatError::Json(_))));
    }

    #[test]
    fn depth_limit() {
        let ok = format!("{}{}", "[".repeat(MAX_DEPTH), "]".repeat(MAX_DEPTH));
        assert!(parse_strict(ok.as_bytes()).is_ok());
        let deep = format!("{}{}", "[".repeat(MAX_DEPTH + 1), "]".repeat(MAX_DEPTH + 1));
        assert_eq!(
            parse_strict(deep.as_bytes()),
            Err(FormatError::TooDeep { max: MAX_DEPTH })
        );
        let very_deep = "[".repeat(100_000);
        assert!(parse_strict(very_deep.as_bytes()).is_err());
        let obj = format!(
            "{}1{}",
            r#"{"a":"#.repeat(MAX_DEPTH + 1),
            "}".repeat(MAX_DEPTH + 1)
        );
        assert_eq!(
            parse_strict(obj.as_bytes()),
            Err(FormatError::TooDeep { max: MAX_DEPTH })
        );
    }

    #[test]
    fn size_limit() {
        let big = vec![b' '; MAX_LINE_BYTES + 1];
        assert!(matches!(
            parse_strict(&big),
            Err(FormatError::TooLarge { .. })
        ));
    }

    #[test]
    fn check_value_rules() {
        assert!(check_value(&json!({"a":[1,2,{"b":-3}]})).is_ok());
        assert_eq!(check_value(&json!(1.5)), Err(FormatError::NonIntegerNumber));
        assert_eq!(
            check_value(&json!(9007199254740992u64)),
            Err(FormatError::IntegerOutOfRange)
        );
        assert_eq!(
            check_value(&json!(-9007199254740992i64)),
            Err(FormatError::IntegerOutOfRange)
        );
        let mut v = json!(1);
        for _ in 0..=MAX_DEPTH {
            v = json!([v]);
        }
        assert_eq!(
            check_value(&v),
            Err(FormatError::TooDeep { max: MAX_DEPTH })
        );
        let mut o = json!(1);
        for _ in 0..=MAX_DEPTH {
            o = json!({"k": o});
        }
        assert_eq!(
            check_value(&o),
            Err(FormatError::TooDeep { max: MAX_DEPTH })
        );
    }

    #[test]
    fn syntax_errors_say_where() {
        // The serde_json diagnostic (with its position) is kept, bounded.
        for (input, needle) in [(&b"{\"a\":"[..], "EOF"), (b"[1] x", "trailing")] {
            let msg = match parse_strict(input) {
                Err(FormatError::Json(msg)) => msg,
                other => format!("unexpected: {other:?}"),
            };
            assert!(msg.contains(needle), "{msg}");
            assert!(msg.contains("column"), "{msg}");
        }
    }
}
