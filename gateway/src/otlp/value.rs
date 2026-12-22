// SPDX-License-Identifier: Apache-2.0

//! Attribute access and the JSON form of `AnyValue` used for hashing.

use std::collections::HashMap;

use base64::Engine;
use serde_json::{Map, Value};
use undenia_format::MAX_SAFE_INTEGER;

use super::proto::{any_value::Value as V, AnyValue, KeyValue};

/// Longest identifier or label copied into an event.
pub const MAX_LABEL_BYTES: usize = 256;

/// Attributes of a span, a resource or an event, by key (first one wins).
#[derive(Debug, Default)]
pub struct Attrs<'a>(HashMap<&'a str, &'a AnyValue>);

impl<'a> Attrs<'a> {
    /// Indexes `kvs`.
    pub fn new(kvs: &'a [KeyValue]) -> Self {
        let mut m = HashMap::with_capacity(kvs.len());
        for kv in kvs {
            if let Some(v) = &kv.value {
                m.entry(kv.key.as_str()).or_insert(v);
            }
        }
        Self(m)
    }

    /// Whether `key` is set.
    pub fn has(&self, key: &str) -> bool {
        self.0.contains_key(key)
    }

    /// The raw value of `key`.
    pub fn get(&self, key: &str) -> Option<&'a AnyValue> {
        self.0.get(key).copied()
    }

    /// First non-empty label among `keys`, cut to [`MAX_LABEL_BYTES`].
    pub fn label(&self, keys: &[&str]) -> Option<String> {
        keys.iter().find_map(|k| self.get(k).and_then(label))
    }

    /// First non-negative integer among `keys`.
    pub fn count(&self, keys: &[&str]) -> Option<u64> {
        keys.iter().find_map(|k| self.get(k).and_then(count))
    }

    /// First list of short strings among `keys` (a single string counts as a
    /// list of one): at most 16 entries of at most 64 bytes.
    pub fn labels(&self, keys: &[&str]) -> Option<Vec<String>> {
        keys.iter().find_map(|k| {
            let v = self.get(k)?;
            let items: Vec<String> = match &v.value {
                Some(V::ArrayValue(a)) => a.values.iter().filter_map(label).collect(),
                _ => label(v).into_iter().collect(),
            };
            let items: Vec<String> = items
                .into_iter()
                .take(16)
                .map(|s| cut(&s, 64).to_owned())
                .collect();
            (!items.is_empty()).then_some(items)
        })
    }

    /// Iterates over every attribute.
    pub fn iter(&self) -> impl Iterator<Item = (&'a str, &'a AnyValue)> + '_ {
        self.0.iter().map(|(k, v)| (*k, *v))
    }
}

/// Cuts `s` to at most `max` bytes on a character boundary.
pub fn cut(s: &str, max: usize) -> &str {
    crate::util::truncate_utf8(s, max)
}

/// A trimmed, non-empty string or an integer, as a label.
pub fn label(v: &AnyValue) -> Option<String> {
    match &v.value {
        Some(V::StringValue(s)) => {
            let t = s.trim();
            (!t.is_empty()).then(|| cut(t, MAX_LABEL_BYTES).to_owned())
        }
        Some(V::IntValue(i)) => Some(i.to_string()),
        _ => None,
    }
}

/// A non-negative integer (integers, finite doubles, decimal strings).
pub fn count(v: &AnyValue) -> Option<u64> {
    let n = match &v.value {
        Some(V::IntValue(i)) => u64::try_from(*i).ok()?,
        Some(V::DoubleValue(d)) if d.is_finite() && *d >= 0.0 => {
            // Truncation is intended: token counts are whole numbers.
            #[allow(clippy::cast_possible_truncation, clippy::cast_sign_loss)]
            let n = d.trunc() as u64;
            n
        }
        Some(V::StringValue(s)) => s.trim().parse().ok()?,
        _ => return None,
    };
    Some(n.min(MAX_SAFE_INTEGER))
}

/// The JSON form of a value, as hashed: strings, booleans and null as is;
/// integers as numbers within ±(2^53−1), otherwise as decimal strings;
/// doubles as strings in the ECMAScript number form (RFC 8785), `NaN` and
/// `Infinity` included; bytes as standard base64; arrays as arrays and
/// key-value lists as objects (first key wins).
pub fn to_json(v: &AnyValue) -> Value {
    match &v.value {
        None => Value::Null,
        Some(V::StringValue(s)) => Value::String(s.clone()),
        Some(V::BoolValue(b)) => Value::Bool(*b),
        Some(V::IntValue(i)) => {
            if i.unsigned_abs() <= MAX_SAFE_INTEGER {
                Value::from(*i)
            } else {
                Value::String(i.to_string())
            }
        }
        Some(V::DoubleValue(d)) => Value::String(number_string(*d)),
        Some(V::BytesValue(b)) => {
            Value::String(base64::engine::general_purpose::STANDARD.encode(b))
        }
        Some(V::ArrayValue(a)) => Value::Array(a.values.iter().map(to_json).collect()),
        Some(V::KvlistValue(l)) => Value::Object(kv_object(&l.values)),
    }
}

/// Key-value pairs as a JSON object (first key wins).
pub fn kv_object(kvs: &[KeyValue]) -> Map<String, Value> {
    let mut m = Map::new();
    for kv in kvs {
        if !m.contains_key(&kv.key) {
            let v = kv.value.as_ref().map(to_json).unwrap_or(Value::Null);
            m.insert(kv.key.clone(), v);
        }
    }
    m
}

/// ECMAScript `Number.prototype.toString` form of a double.
pub fn number_string(d: f64) -> String {
    if d.is_nan() {
        "NaN".into()
    } else if d.is_infinite() {
        if d > 0.0 { "Infinity" } else { "-Infinity" }.into()
    } else {
        ryu_js::Buffer::new().format_finite(d).to_owned()
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::otlp::proto::{ArrayValue, KeyValueList};
    use serde_json::json;

    fn v(x: V) -> AnyValue {
        AnyValue { value: Some(x) }
    }

    #[test]
    fn json_form() {
        assert_eq!(to_json(&AnyValue::default()), Value::Null);
        assert_eq!(
            to_json(&v(V::IntValue(i64::MAX))),
            json!(i64::MAX.to_string())
        );
        assert_eq!(to_json(&v(V::IntValue(-5))), json!(-5));
        assert_eq!(to_json(&v(V::DoubleValue(1.5))), json!("1.5"));
        assert_eq!(to_json(&v(V::DoubleValue(1e21))), json!("1e+21"));
        assert_eq!(to_json(&v(V::DoubleValue(2.0))), json!("2"));
        assert_eq!(to_json(&v(V::DoubleValue(f64::NAN))), json!("NaN"));
        assert_eq!(
            to_json(&v(V::DoubleValue(f64::NEG_INFINITY))),
            json!("-Infinity")
        );
        assert_eq!(
            to_json(&v(V::DoubleValue(f64::INFINITY))),
            json!("Infinity")
        );
        assert_eq!(to_json(&v(V::BytesValue(vec![0, 1]))), json!("AAE="));
        assert_eq!(to_json(&v(V::BoolValue(true))), json!(true));
        let l = v(V::KvlistValue(KeyValueList {
            values: vec![
                KeyValue::new("a", AnyValue::int(1)),
                KeyValue::new("a", AnyValue::int(2)),
                KeyValue {
                    key: "n".into(),
                    value: None,
                },
            ],
        }));
        assert_eq!(to_json(&l), json!({"a": 1, "n": null}));
        let a = v(V::ArrayValue(ArrayValue {
            values: vec![AnyValue::string("x")],
        }));
        assert_eq!(to_json(&a), json!(["x"]));
    }

    #[test]
    fn labels_and_counts() {
        let kvs = vec![
            KeyValue::new("s", AnyValue::string("  gpt-4o ")),
            KeyValue::new("e", AnyValue::string("  ")),
            KeyValue::new("i", AnyValue::int(-1)),
            KeyValue::new("n", AnyValue::string("12")),
            KeyValue::new("d", v(V::DoubleValue(3.9))),
            KeyValue::new("big", AnyValue::string("x".repeat(400))),
            KeyValue::new(
                "arr",
                v(V::ArrayValue(ArrayValue {
                    values: (0..20).map(|i| AnyValue::string(format!("r{i}"))).collect(),
                })),
            ),
            KeyValue::new("one", AnyValue::string("stop")),
            KeyValue::new("empty", v(V::ArrayValue(ArrayValue::default()))),
        ];
        let a = Attrs::new(&kvs);
        assert_eq!(a.label(&["missing", "e", "s"]).as_deref(), Some("gpt-4o"));
        assert_eq!(a.label(&["i"]).as_deref(), Some("-1"));
        assert_eq!(a.label(&["big"]).unwrap().len(), MAX_LABEL_BYTES);
        assert_eq!(a.count(&["i", "n"]), Some(12));
        assert_eq!(a.count(&["d"]), Some(3));
        assert_eq!(a.count(&["s"]), None);
        assert_eq!(a.labels(&["arr"]).unwrap().len(), 16);
        assert_eq!(
            a.labels(&["empty", "one"]).unwrap(),
            vec!["stop".to_owned()]
        );
        assert!(a.has("s"));
        assert_eq!(a.iter().count(), kvs.len());
    }
}
