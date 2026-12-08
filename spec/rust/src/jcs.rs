// SPDX-License-Identifier: Apache-2.0

//! JSON Canonicalization Scheme (RFC 8785).
//!
//! Object members are sorted by their names as arrays of UTF-16 code units,
//! strings use the minimal ECMAScript escaping, and numbers use the
//! ECMAScript `Number.prototype.toString` form (via `ryu-js`).
//!
//! The evidence format only allows integers within ±(2^53−1), for which the
//! output is the plain decimal form. Other numbers are supported here so that
//! the implementation passes the complete RFC 8785 test suite.

use serde_json::{Number, Value};

/// Returns the RFC 8785 canonical form of `v` as UTF-8 bytes.
pub fn to_vec(v: &Value) -> Vec<u8> {
    let mut out = Vec::with_capacity(256);
    write_value(&mut out, v);
    out
}

/// Returns the RFC 8785 canonical form of `v` as a string.
pub fn to_string(v: &Value) -> String {
    let mut out = String::with_capacity(256);
    write_value_str(&mut out, v);
    out
}

fn write_value(out: &mut Vec<u8>, v: &Value) {
    let mut s = String::new();
    write_value_str(&mut s, v);
    out.extend_from_slice(s.as_bytes());
}

fn write_value_str(out: &mut String, v: &Value) {
    match v {
        Value::Null => out.push_str("null"),
        Value::Bool(true) => out.push_str("true"),
        Value::Bool(false) => out.push_str("false"),
        Value::Number(n) => write_number(out, n),
        Value::String(s) => write_string(out, s),
        Value::Array(a) => {
            out.push('[');
            for (i, x) in a.iter().enumerate() {
                if i > 0 {
                    out.push(',');
                }
                write_value_str(out, x);
            }
            out.push(']');
        }
        Value::Object(o) => {
            let mut members: Vec<(&String, &Value)> = o.iter().collect();
            members.sort_by(|a, b| a.0.encode_utf16().cmp(b.0.encode_utf16()));
            out.push('{');
            for (i, (k, x)) in members.into_iter().enumerate() {
                if i > 0 {
                    out.push(',');
                }
                write_string(out, k);
                out.push(':');
                write_value_str(out, x);
            }
            out.push('}');
        }
    }
}

const SAFE: u64 = (1 << 53) - 1;

fn write_number(out: &mut String, n: &Number) {
    if let Some(u) = n.as_u64() {
        if u <= SAFE {
            out.push_str(&u.to_string());
            return;
        }
    } else if let Some(i) = n.as_i64() {
        if i.unsigned_abs() <= SAFE {
            out.push_str(&i.to_string());
            return;
        }
    }
    // Every JSON number is an IEEE 754 double in RFC 8785.
    // `as_f64` is always `Some` without `arbitrary_precision`.
    let f = n.as_f64().unwrap_or(f64::NAN);
    if f.is_finite() {
        let mut buf = ryu_js::Buffer::new();
        out.push_str(buf.format_finite(f));
    } else {
        // Unreachable for values produced by serde_json; never emit invalid JSON.
        out.push_str("null");
    }
}

fn write_string(out: &mut String, s: &str) {
    out.push('"');
    for c in s.chars() {
        match c {
            '"' => out.push_str("\\\""),
            '\\' => out.push_str("\\\\"),
            '\u{08}' => out.push_str("\\b"),
            '\u{09}' => out.push_str("\\t"),
            '\u{0a}' => out.push_str("\\n"),
            '\u{0c}' => out.push_str("\\f"),
            '\u{0d}' => out.push_str("\\r"),
            c if (c as u32) < 0x20 => {
                out.push_str(&format!("\\u{:04x}", c as u32));
            }
            c => out.push(c),
        }
    }
    out.push('"');
}

#[cfg(test)]
mod tests {
    #![allow(clippy::unwrap_used)]
    use super::*;
    use serde_json::json;

    #[test]
    fn sorts_by_utf16_code_units() {
        // In UTF-8 byte order U+FB33 (EF AC B3) sorts before U+1F602 (F0 …);
        // in UTF-16 order the surrogate 0xD83D sorts before 0xFB33.
        let v = json!({"\u{fb33}": 1, "\u{1f602}": 2, "a": 3});
        assert_eq!(to_string(&v), "{\"a\":3,\"\u{1f602}\":2,\"\u{fb33}\":1}");
    }

    #[test]
    fn escapes() {
        let v = json!("\u{0}\u{1f}\u{7f}\u{2028}\"\\/\u{8}\t\n\u{c}\r");
        assert_eq!(
            to_string(&v),
            "\"\\u0000\\u001f\u{7f}\u{2028}\\\"\\\\/\\b\\t\\n\\f\\r\""
        );
    }

    #[test]
    fn numbers() {
        let cases: &[(Value, &str)] = &[
            (json!(0), "0"),
            (json!(-1), "-1"),
            (json!(9007199254740991u64), "9007199254740991"),
            (json!(-9007199254740991i64), "-9007199254740991"),
            (json!(9007199254740993u64), "9007199254740992"),
            (json!(-9007199254740993i64), "-9007199254740992"),
            (json!(1e21), "1e+21"),
            (json!(0.000001), "0.000001"),
            (json!(1e-7), "1e-7"),
            (json!(-0.0), "0"),
            (json!(4.5), "4.5"),
        ];
        for (v, want) in cases {
            assert_eq!(to_string(v), *want, "{v:?}");
        }
    }

    #[test]
    fn to_vec_matches_to_string() {
        let v = json!({"b":[1,"x",null,true,false],"a":{}});
        assert_eq!(to_vec(&v), to_string(&v).into_bytes());
        assert_eq!(to_string(&v), r#"{"a":{},"b":[1,"x",null,true,false]}"#);
    }
}
