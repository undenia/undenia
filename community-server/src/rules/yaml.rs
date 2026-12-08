// SPDX-License-Identifier: Apache-2.0

//! A small, safe YAML-to-JSON loader for rule files.
//!
//! Built on the `yaml-rust2` event parser. Anchors and aliases are refused
//! (no "billion laughs"), only one document is read, and the number of nodes
//! and the nesting depth are bounded. Plain scalars follow the YAML 1.2 core
//! schema: `null`/`~`, `true`/`false`, decimal integers; anything else,
//! floats included, is a string.

use serde_json::{Map, Value};
use yaml_rust2::parser::{Event, Parser};
use yaml_rust2::scanner::TScalarStyle;

/// Most nodes in one file.
const MAX_NODES: usize = 100_000;
/// Deepest nesting.
const MAX_DEPTH: usize = 32;

enum Frame {
    Seq(Vec<Value>),
    Map(Map<String, Value>, Option<String>),
}

fn scalar(text: String, style: TScalarStyle) -> Value {
    if style != TScalarStyle::Plain {
        return Value::String(text);
    }
    match text.as_str() {
        "" | "~" | "null" | "Null" | "NULL" => Value::Null,
        "true" | "True" | "TRUE" => Value::Bool(true),
        "false" | "False" | "FALSE" => Value::Bool(false),
        t => {
            let digits = t.strip_prefix(['-', '+']).unwrap_or(t);
            if !digits.is_empty() && digits.bytes().all(|b| b.is_ascii_digit()) {
                if let Ok(i) = t.parse::<i64>() {
                    return Value::from(i);
                }
            }
            Value::String(text)
        }
    }
}

/// Parses one YAML document into JSON.
pub fn to_json(text: &str) -> Result<Value, String> {
    let mut parser = Parser::new_from_str(text);
    let mut stack: Vec<Frame> = Vec::new();
    let mut root: Option<Value> = None;
    let mut nodes = 0usize;
    let mut documents = 0usize;
    loop {
        let (ev, mark) = parser.next_token().map_err(|e| e.to_string())?;
        let at = || format!("line {}", mark.line());
        let value = match ev {
            Event::StreamStart | Event::Nothing => continue,
            Event::StreamEnd => break,
            Event::DocumentStart => {
                documents += 1;
                if documents > 1 {
                    return Err("only one YAML document per file is allowed".into());
                }
                continue;
            }
            Event::DocumentEnd => continue,
            Event::Alias(_) => return Err(format!("{}: YAML aliases are not allowed", at())),
            Event::Scalar(text, style, anchor, _) => {
                if anchor != 0 {
                    return Err(format!("{}: YAML anchors are not allowed", at()));
                }
                scalar(text, style)
            }
            Event::SequenceStart(anchor, _) | Event::MappingStart(anchor, _) => {
                if anchor != 0 {
                    return Err(format!("{}: YAML anchors are not allowed", at()));
                }
                if stack.len() >= MAX_DEPTH {
                    return Err(format!("{}: nesting is too deep", at()));
                }
                nodes += 1;
                if nodes > MAX_NODES {
                    return Err("file has too many nodes".into());
                }
                stack.push(if matches!(ev, Event::SequenceStart(..)) {
                    Frame::Seq(Vec::new())
                } else {
                    Frame::Map(Map::new(), None)
                });
                continue;
            }
            Event::SequenceEnd | Event::MappingEnd => match stack.pop() {
                Some(Frame::Seq(v)) => Value::Array(v),
                Some(Frame::Map(m, None)) => Value::Object(m),
                Some(Frame::Map(_, Some(_))) | None => {
                    return Err(format!("{}: unbalanced YAML", at()))
                }
            },
        };
        nodes += 1;
        if nodes > MAX_NODES {
            return Err("file has too many nodes".into());
        }
        match stack.last_mut() {
            None => {
                if root.is_some() {
                    return Err("only one YAML document per file is allowed".into());
                }
                root = Some(value);
            }
            Some(Frame::Seq(v)) => v.push(value),
            Some(Frame::Map(m, key)) => match key.take() {
                None => match value {
                    Value::String(k) => *key = Some(k),
                    Value::Number(n) => *key = Some(n.to_string()),
                    Value::Bool(b) => *key = Some(b.to_string()),
                    _ => return Err(format!("{}: mapping keys must be scalars", at())),
                },
                Some(k) => {
                    if m.contains_key(&k) {
                        return Err(format!("{}: duplicate key {k:?}", at()));
                    }
                    m.insert(k, value);
                }
            },
        }
    }
    root.ok_or_else(|| "empty YAML document".into())
}

#[cfg(test)]
mod tests {
    #![allow(clippy::unwrap_used)]
    use super::*;
    use serde_json::json;

    #[test]
    fn parses_rule_like_documents() {
        let v = to_json(
            "title: x\nn: 12\nneg: -3\nf: 0.5\nb: true\nz: ~\nlist: [a, 'b', 3]\nnested:\n  k|re: '[\\\\/]x$'\n",
        )
        .unwrap();
        assert_eq!(
            v,
            json!({"title": "x", "n": 12, "neg": -3, "f": "0.5", "b": true, "z": null,
                   "list": ["a", "b", 3], "nested": {"k|re": "[\\\\/]x$"}})
        );
        assert_eq!(to_json("q: '12'").unwrap(), json!({"q": "12"}));
    }

    #[test]
    fn refuses_dangerous_or_ambiguous_input() {
        assert!(to_json("a: &x [1]\nb: *x\n").is_err());
        assert!(to_json("a: 1\na: 2\n").is_err());
        assert!(to_json("---\na: 1\n---\nb: 2\n").is_err());
        assert!(to_json("").is_err());
        let deep = "[".repeat(40) + &"]".repeat(40);
        assert!(to_json(&deep).is_err());
    }
}
