// SPDX-License-Identifier: Apache-2.0

//! Detection rules in the Undenia rule format (Sigma-compatible YAML, see
//! the `undenia/rules` repository, `docs/FORMAT.md` and its reference
//! evaluator `tools/undenia_rules.py`, whose semantics this module follows).
//!
//! Rules are evaluated on an *evaluation record*: the event's `kind`,
//! `agent`, `data`, `time`, plus engine-provided `process`, `parent` and
//! `context` objects that are never part of the hashed event.

pub mod yaml;

use std::collections::{HashMap, HashSet, VecDeque};
use std::net::IpAddr;
use std::path::{Path, PathBuf};

use regex::{Regex, RegexBuilder};
use serde::Serialize;
use serde_json::{Map, Value};
use utoipa::ToSchema;

use crate::alerts::Level;

/// Longest string compared by the evaluator (SPEC §3 truncates at 64 KiB).
pub const MAX_STRING: usize = 64 * 1024;
/// Largest rule file read.
pub const MAX_RULE_FILE_BYTES: u64 = 256 * 1024;
/// Most rule files loaded.
pub const MAX_RULES: usize = 5_000;
/// Compiled size limit of one regular expression.
const REGEX_SIZE_LIMIT: usize = 1 << 20;
/// Most groups tracked per correlation rule.
const MAX_GROUPS: usize = 10_000;
/// Most hits kept per correlation group.
const MAX_WINDOW: usize = 100_000;

const FIELD_ROOTS: [&str; 6] = ["kind", "agent", "data", "process", "parent", "context"];

/// A rule that could not be loaded.
#[derive(Clone, Debug, Serialize, ToSchema)]
pub struct RuleLoadError {
    /// File, relative to the rules directory.
    pub file: String,
    /// What is wrong.
    pub error: String,
}

/// Summary of a loaded rule.
#[derive(Clone, Debug, Serialize, ToSchema)]
pub struct RuleInfo {
    /// Rule UUID.
    pub id: String,
    /// Title.
    pub title: String,
    /// Severity.
    pub level: Level,
    /// `experimental`, `test`, `stable` or `deprecated`.
    pub status: String,
    /// Event kinds the rule applies to.
    pub kinds: Vec<String>,
    /// File, relative to the rules directory.
    pub file: String,
    /// Whether it is a correlation rule.
    pub correlation: bool,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
enum Op {
    Equals,
    Contains,
    StartsWith,
    EndsWith,
    Re,
    Cidr,
    Gt,
    Gte,
    Lt,
    Lte,
    Exists,
}

#[derive(Debug)]
struct FieldMatch {
    path: Vec<String>,
    op: Op,
    cased: bool,
    all: bool,
    fieldref: bool,
    values: Vec<Value>,
    regexes: Vec<Regex>,
}

/// OR of ANDs.
type Selection = Vec<Vec<FieldMatch>>;

#[derive(Debug)]
enum Cond {
    Sel(usize),
    Not(Box<Cond>),
    And(Box<Cond>, Box<Cond>),
    Or(Box<Cond>, Box<Cond>),
    Any(Vec<usize>),
    All(Vec<usize>),
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
enum CorrType {
    EventCount,
    ValueCount,
    ValueSum,
}

#[derive(Debug)]
struct Correlation {
    kind: CorrType,
    group_by: Vec<Vec<String>>,
    timespan_ns: i128,
    fields: Vec<Vec<String>>,
    gte: i128,
}

/// A validated rule.
#[derive(Debug)]
pub struct Rule {
    /// Display information.
    pub info: RuleInfo,
    kinds: HashSet<String>,
    selections: Vec<Selection>,
    condition: Cond,
    correlation: Option<Correlation>,
    /// Fields worth showing in the alert.
    pub fields: Vec<String>,
}

fn err<T>(m: impl Into<String>) -> Result<T, String> {
    Err(m.into())
}

fn valid_path(path: &str) -> bool {
    let mut parts = path.split('.');
    let Some(root) = parts.next() else {
        return false;
    };
    if !FIELD_ROOTS.contains(&root) {
        return false;
    }
    let rest: Vec<&str> = parts.collect();
    if root == "kind" {
        return rest.is_empty();
    }
    !rest.is_empty()
        && rest.iter().all(|p| {
            !p.is_empty()
                && p.bytes()
                    .all(|b| b.is_ascii_lowercase() || b.is_ascii_digit() || b == b'_')
        })
}

fn parse_path(path: &str) -> Result<Vec<String>, String> {
    if !valid_path(path) {
        return err(format!("invalid field path: {path:?}"));
    }
    Ok(path.split('.').map(str::to_string).collect())
}

fn as_list(v: &Value) -> Vec<Value> {
    match v {
        Value::Array(a) => a.clone(),
        other => vec![other.clone()],
    }
}

fn is_int(v: &Value) -> bool {
    v.is_i64() || v.is_u64()
}

fn int_of(v: &Value) -> Option<i128> {
    v.as_i64()
        .map(i128::from)
        .or_else(|| v.as_u64().map(i128::from))
}

fn build_regex(pattern: &str, cased: bool) -> Result<Regex, String> {
    RegexBuilder::new(pattern)
        .case_insensitive(!cased)
        .size_limit(REGEX_SIZE_LIMIT)
        .dfa_size_limit(REGEX_SIZE_LIMIT)
        .build()
        .map_err(|e| format!("invalid regex {pattern:?}: {e}"))
}

fn parse_net(s: &str) -> Option<(IpAddr, u8)> {
    let (addr, len) = match s.split_once('/') {
        Some((a, l)) => (a, Some(l)),
        None => (s, None),
    };
    let ip: IpAddr = addr.parse().ok()?;
    let max = if ip.is_ipv4() { 32 } else { 128 };
    let len = match len {
        Some(l) => l.parse::<u8>().ok().filter(|l| *l <= max)?,
        None => max,
    };
    Some((ip, len))
}

fn in_net(ip: IpAddr, (net, len): (IpAddr, u8)) -> bool {
    match (ip, net) {
        (IpAddr::V4(a), IpAddr::V4(n)) => {
            let mask = if len == 0 {
                0
            } else {
                u32::MAX << (32 - u32::from(len))
            };
            (u32::from(a) & mask) == (u32::from(n) & mask)
        }
        (IpAddr::V6(a), IpAddr::V6(n)) => {
            let mask = if len == 0 {
                0
            } else {
                u128::MAX << (128 - u32::from(len))
            };
            (u128::from(a) & mask) == (u128::from(n) & mask)
        }
        _ => false,
    }
}

impl FieldMatch {
    fn parse(key: &str, value: &Value) -> Result<Self, String> {
        let mut parts = key.split('|');
        let path = parse_path(parts.next().unwrap_or_default())?;
        let mut op = Op::Equals;
        let (mut cased, mut all, mut fieldref) = (false, false, false);
        let mut seen = HashSet::new();
        let mut exclusive = 0;
        for m in parts {
            if !seen.insert(m) {
                return err(format!("repeated modifier in {key:?}"));
            }
            let o = match m {
                "contains" => Op::Contains,
                "startswith" => Op::StartsWith,
                "endswith" => Op::EndsWith,
                "re" => Op::Re,
                "cidr" => Op::Cidr,
                "gt" => Op::Gt,
                "gte" => Op::Gte,
                "lt" => Op::Lt,
                "lte" => Op::Lte,
                "exists" => Op::Exists,
                "cased" => {
                    cased = true;
                    continue;
                }
                "all" => {
                    all = true;
                    continue;
                }
                "fieldref" => {
                    fieldref = true;
                    continue;
                }
                other => return err(format!("unknown modifier {other:?} in {key:?}")),
            };
            exclusive += 1;
            op = o;
        }
        if exclusive > 1 {
            return err(format!("modifiers cannot be combined in {key:?}"));
        }
        if op == Op::Exists && seen.len() > 1 {
            return err(format!(
                "'exists' cannot be combined with other modifiers in {key:?}"
            ));
        }
        let string_op = matches!(op, Op::Contains | Op::StartsWith | Op::EndsWith | Op::Re);
        if cased && exclusive > 0 && !string_op {
            return err(format!(
                "'cased' only applies to string comparisons in {key:?}"
            ));
        }
        if op == Op::Exists && !value.is_boolean() {
            return err(format!("{key:?}: 'exists' expects true or false"));
        }
        let values = as_list(value);
        if values.is_empty() || values.len() > 256 {
            return err(format!("{key:?}: 1 to 256 values expected"));
        }
        let mut regexes = Vec::new();
        for v in &values {
            match v {
                Value::Object(_) | Value::Array(_) => {
                    return err(format!("{key:?}: values must be scalars"))
                }
                Value::Number(_) if !is_int(v) => {
                    return err(format!("{key:?}: numbers must be integers"))
                }
                Value::String(s) if s.len() > 4096 => {
                    return err(format!("{key:?}: value too long"))
                }
                _ => {}
            }
            if fieldref {
                let Some(s) = v.as_str() else {
                    return err(format!("{key:?}: fieldref needs a field path"));
                };
                parse_path(s)?;
                continue;
            }
            match op {
                Op::Re => {
                    if let Some(s) = v.as_str() {
                        regexes.push(build_regex(s, cased)?);
                    }
                }
                Op::Cidr => {
                    if v.as_str().and_then(parse_net).is_none() {
                        return err(format!("{key:?}: invalid network {v}"));
                    }
                }
                Op::Gt | Op::Gte | Op::Lt | Op::Lte if !is_int(v) => {
                    return err(format!("{key:?}: numeric comparison needs integers"))
                }
                _ => {}
            }
        }
        Ok(Self {
            path,
            op,
            cased,
            all,
            fieldref,
            values,
            regexes,
        })
    }

    fn matches(&self, record: &Value) -> bool {
        let actual = resolve(record, &self.path);
        if self.op == Op::Exists {
            return actual.is_some() == (self.values[0] == Value::Bool(true));
        }
        let referenced: Vec<Value>;
        let values: &[Value] = if self.fieldref {
            let mut r = Vec::new();
            for v in &self.values {
                if let Some(p) = v.as_str() {
                    let path: Vec<String> = p.split('.').map(str::to_string).collect();
                    if let Some(t) = resolve(record, &path) {
                        r.extend(as_list(t));
                    }
                }
            }
            if r.is_empty() {
                return false;
            }
            referenced = r;
            &referenced
        } else {
            &self.values
        };
        let actuals: Vec<&Value> = match actual {
            Some(Value::Array(a)) => a.iter().collect(),
            Some(v) => vec![v],
            None => Vec::new(),
        };
        let one = |i: usize, expected: &Value| -> bool {
            if expected.is_null() && self.op == Op::Equals {
                return actual.is_none();
            }
            if actual.is_none() {
                return false;
            }
            actuals.iter().any(|a| self.compare(a, expected, i))
        };
        if self.all {
            values.iter().enumerate().all(|(i, v)| one(i, v))
        } else {
            values.iter().enumerate().any(|(i, v)| one(i, v))
        }
    }

    fn compare(&self, actual: &Value, expected: &Value, idx: usize) -> bool {
        match self.op {
            Op::Equals => match (actual, expected) {
                (Value::String(a), Value::String(e)) => {
                    if self.cased {
                        a == e
                    } else {
                        a.to_lowercase() == e.to_lowercase()
                    }
                }
                (Value::Bool(a), Value::Bool(e)) => a == e,
                (a, e) if is_int(a) && is_int(e) => int_of(a) == int_of(e),
                _ => false,
            },
            Op::Contains | Op::StartsWith | Op::EndsWith | Op::Re => {
                let (Value::String(a), Value::String(e)) = (actual, expected) else {
                    return false;
                };
                let text = crate::util::truncate(a, MAX_STRING);
                if self.op == Op::Re {
                    if self.fieldref {
                        return build_regex(e, self.cased).is_ok_and(|r| r.is_match(text));
                    }
                    return self.regexes.get(idx).is_some_and(|r| r.is_match(text));
                }
                let (t, e) = if self.cased {
                    (text.to_string(), e.clone())
                } else {
                    (text.to_lowercase(), e.to_lowercase())
                };
                match self.op {
                    Op::Contains => t.contains(&e),
                    Op::StartsWith => t.starts_with(&e),
                    _ => t.ends_with(&e),
                }
            }
            Op::Gt | Op::Gte | Op::Lt | Op::Lte => {
                let (Some(a), Some(e)) = (
                    int_of(actual).filter(|_| is_int(actual)),
                    int_of(expected).filter(|_| is_int(expected)),
                ) else {
                    return false;
                };
                match self.op {
                    Op::Gt => a > e,
                    Op::Gte => a >= e,
                    Op::Lt => a < e,
                    _ => a <= e,
                }
            }
            Op::Cidr => {
                let (Value::String(a), Value::String(e)) = (actual, expected) else {
                    return false;
                };
                match (a.parse::<IpAddr>(), parse_net(e)) {
                    (Ok(ip), Some(net)) => in_net(ip, net),
                    _ => false,
                }
            }
            Op::Exists => false,
        }
    }
}

/// The value at a dotted path; JSON `null` counts as missing.
fn resolve<'a>(record: &'a Value, path: &[String]) -> Option<&'a Value> {
    let mut cur = record;
    for p in path {
        cur = cur.as_object()?.get(p)?;
    }
    if cur.is_null() {
        None
    } else {
        Some(cur)
    }
}

// --- Conditions -------------------------------------------------------------

struct CondParser<'a> {
    tokens: Vec<String>,
    pos: usize,
    names: &'a [String],
    referenced: HashSet<usize>,
}

fn tokenize(text: &str) -> Result<Vec<String>, String> {
    let mut out = Vec::new();
    let mut cur = String::new();
    for c in text.chars() {
        if c == '(' || c == ')' || c.is_whitespace() {
            if !cur.is_empty() {
                out.push(std::mem::take(&mut cur));
            }
            if !c.is_whitespace() {
                out.push(c.to_string());
            }
        } else if c.is_ascii_alphanumeric() || c == '_' || c == '*' {
            cur.push(c);
        } else {
            return err(format!("unexpected character {c:?} in condition"));
        }
    }
    if !cur.is_empty() {
        out.push(cur);
    }
    Ok(out)
}

impl CondParser<'_> {
    fn peek(&self) -> Option<&str> {
        self.tokens.get(self.pos).map(String::as_str)
    }
    fn take(&mut self) -> Result<String, String> {
        let t = self
            .tokens
            .get(self.pos)
            .cloned()
            .ok_or_else(|| "unexpected end of condition".to_string())?;
        self.pos += 1;
        Ok(t)
    }
    fn or(&mut self) -> Result<Cond, String> {
        let mut n = self.and()?;
        while self.peek() == Some("or") {
            self.pos += 1;
            n = Cond::Or(Box::new(n), Box::new(self.and()?));
        }
        Ok(n)
    }
    fn and(&mut self) -> Result<Cond, String> {
        let mut n = self.not()?;
        while self.peek() == Some("and") {
            self.pos += 1;
            n = Cond::And(Box::new(n), Box::new(self.not()?));
        }
        Ok(n)
    }
    fn not(&mut self) -> Result<Cond, String> {
        if self.peek() == Some("not") {
            self.pos += 1;
            return Ok(Cond::Not(Box::new(self.not()?)));
        }
        self.atom()
    }
    fn expand(&mut self, pattern: &str) -> Result<Vec<usize>, String> {
        let idx: Vec<usize> = if pattern == "them" {
            (0..self.names.len()).collect()
        } else if let Some(prefix) = pattern.strip_suffix('*') {
            if prefix.contains('*') {
                return err(format!("only a trailing '*' is allowed: {pattern:?}"));
            }
            (0..self.names.len())
                .filter(|i| self.names[*i].starts_with(prefix))
                .collect()
        } else if pattern.contains('*') {
            return err(format!("only a trailing '*' is allowed: {pattern:?}"));
        } else {
            self.names
                .iter()
                .position(|n| n == pattern)
                .into_iter()
                .collect()
        };
        if idx.is_empty() {
            return err(format!("{pattern:?} matches no selection"));
        }
        self.referenced.extend(idx.iter().copied());
        Ok(idx)
    }
    fn atom(&mut self) -> Result<Cond, String> {
        let t = self.take()?;
        if t == "(" {
            let n = self.or()?;
            if self.take()? != ")" {
                return err("expected ')' in condition");
            }
            return Ok(n);
        }
        if (t == "1" || t == "all") && self.peek() == Some("of") {
            self.pos += 1;
            let pat = self.take()?;
            let idx = self.expand(&pat)?;
            return Ok(if t == "1" {
                Cond::Any(idx)
            } else {
                Cond::All(idx)
            });
        }
        if matches!(t.as_str(), "and" | "or" | "not" | "of" | ")") || t.contains('*') {
            return err(format!("unexpected {t:?} in condition"));
        }
        let i = self
            .names
            .iter()
            .position(|n| *n == t)
            .ok_or_else(|| format!("condition uses undefined selection {t:?}"))?;
        self.referenced.insert(i);
        Ok(Cond::Sel(i))
    }
}

fn eval(c: &Cond, r: &[bool]) -> bool {
    match c {
        Cond::Sel(i) => r[*i],
        Cond::Not(a) => !eval(a, r),
        Cond::And(a, b) => eval(a, r) && eval(b, r),
        Cond::Or(a, b) => eval(a, r) || eval(b, r),
        Cond::Any(v) => v.iter().any(|i| r[*i]),
        Cond::All(v) => v.iter().all(|i| r[*i]),
    }
}

fn parse_timespan(s: &str) -> Result<i128, String> {
    let (num, unit) = s.split_at(s.len().saturating_sub(1));
    let mult: i128 = match unit {
        "s" => 1,
        "m" => 60,
        "h" => 3600,
        "d" => 86_400,
        _ => return err(format!("invalid timespan {s:?}")),
    };
    let n: i128 = num
        .parse()
        .ok()
        .filter(|n| (1..=999_999).contains(n) && !num.starts_with('0'))
        .ok_or_else(|| format!("invalid timespan {s:?}"))?;
    Ok(n * mult * 1_000_000_000)
}

fn str_field<'a>(doc: &'a Map<String, Value>, k: &str) -> Result<&'a str, String> {
    doc.get(k)
        .and_then(Value::as_str)
        .ok_or_else(|| format!("missing or invalid {k:?}"))
}

impl Rule {
    /// Validates a rule document (already converted to JSON).
    pub fn from_value(doc: &Value, file: &str) -> Result<Self, String> {
        let doc = doc.as_object().ok_or("a rule must be a mapping")?;
        const ALLOWED: [&str; 15] = [
            "title",
            "id",
            "status",
            "description",
            "references",
            "author",
            "date",
            "modified",
            "tags",
            "logsource",
            "detection",
            "correlation",
            "fields",
            "falsepositives",
            "level",
        ];
        if let Some(k) = doc.keys().find(|k| !ALLOWED.contains(&k.as_str())) {
            return err(format!("unknown member {k:?}"));
        }
        let id = str_field(doc, "id")?;
        let id_ok = id.len() == 36
            && id.bytes().enumerate().all(|(i, b)| match i {
                8 | 13 | 18 | 23 => b == b'-',
                _ => b.is_ascii_digit() || (b'a'..=b'f').contains(&b),
            });
        if !id_ok {
            return err("id must be a lowercase UUID");
        }
        let title = str_field(doc, "title")?;
        let status = str_field(doc, "status")?;
        if !["experimental", "test", "stable", "deprecated"].contains(&status) {
            return err(format!("invalid status {status:?}"));
        }
        let level = Level::parse(str_field(doc, "level")?).ok_or("invalid level")?;
        let logsource = doc
            .get("logsource")
            .and_then(Value::as_object)
            .ok_or("missing logsource")?;
        if logsource.get("product").and_then(Value::as_str) != Some("undenia") {
            return err("logsource.product must be 'undenia'");
        }
        let kinds: Vec<String> = logsource
            .get("kinds")
            .and_then(Value::as_array)
            .ok_or("missing logsource.kinds")?
            .iter()
            .map(|k| {
                k.as_str()
                    .map(str::to_string)
                    .ok_or("kinds must be strings")
            })
            .collect::<Result<_, _>>()?;
        if kinds.is_empty() {
            return err("logsource.kinds must not be empty");
        }
        let detection = doc
            .get("detection")
            .and_then(Value::as_object)
            .ok_or("missing detection")?;
        let condition = detection
            .get("condition")
            .and_then(Value::as_str)
            .ok_or("missing detection.condition")?;
        if condition.len() > 1000 {
            return err("condition too long");
        }
        let mut names = Vec::new();
        let mut selections = Vec::new();
        for (name, sel) in detection {
            if name == "condition" {
                continue;
            }
            let name_ok = name.len() <= 64
                && name.starts_with(|c: char| c.is_ascii_lowercase())
                && name
                    .bytes()
                    .all(|b| b.is_ascii_lowercase() || b.is_ascii_digit() || b == b'_');
            if !name_ok {
                return err(format!("invalid selection name {name:?}"));
            }
            let items: Vec<&Value> = match sel {
                Value::Array(a) => a.iter().collect(),
                other => vec![other],
            };
            if items.is_empty() || items.len() > 64 {
                return err(format!("selection {name:?} must have 1 to 64 mappings"));
            }
            let mut ors = Vec::new();
            for item in items {
                let m = item
                    .as_object()
                    .filter(|m| !m.is_empty() && m.len() <= 32)
                    .ok_or_else(|| format!("selection {name:?} must be a non-empty mapping"))?;
                let ands = m
                    .iter()
                    .map(|(k, v)| FieldMatch::parse(k, v).map_err(|e| format!("{name}: {e}")))
                    .collect::<Result<Vec<_>, _>>()?;
                ors.push(ands);
            }
            names.push(name.clone());
            selections.push(ors);
        }
        if selections.is_empty() {
            return err("detection needs at least one selection");
        }
        let mut p = CondParser {
            tokens: tokenize(condition)?,
            pos: 0,
            names: &names,
            referenced: HashSet::new(),
        };
        if p.tokens.is_empty() {
            return err("empty condition");
        }
        let cond = p.or()?;
        if p.pos != p.tokens.len() {
            return err(format!(
                "unexpected token {:?} in condition",
                p.tokens[p.pos]
            ));
        }
        if p.referenced.len() != names.len() {
            return err("some selections are never used by the condition");
        }
        let correlation = match doc.get("correlation") {
            None => None,
            Some(c) => Some(Self::parse_correlation(c)?),
        };
        let fields = doc
            .get("fields")
            .and_then(Value::as_array)
            .map(|a| {
                a.iter()
                    .filter_map(|v| v.as_str().map(str::to_string))
                    .collect()
            })
            .unwrap_or_default();
        Ok(Self {
            info: RuleInfo {
                id: id.to_string(),
                title: title.to_string(),
                level,
                status: status.to_string(),
                kinds: kinds.clone(),
                file: file.to_string(),
                correlation: correlation.is_some(),
            },
            kinds: kinds.into_iter().collect(),
            selections,
            condition: cond,
            correlation,
            fields,
        })
    }

    fn parse_correlation(c: &Value) -> Result<Correlation, String> {
        let c = c.as_object().ok_or("correlation must be a mapping")?;
        let kind = match str_field(c, "type")? {
            "event_count" => CorrType::EventCount,
            "value_count" => CorrType::ValueCount,
            "value_sum" => CorrType::ValueSum,
            t => return err(format!("unknown correlation type {t:?}")),
        };
        let paths = |v: Option<&Value>| -> Result<Vec<Vec<String>>, String> {
            match v {
                None => Ok(Vec::new()),
                Some(v) => as_list(v)
                    .iter()
                    .map(|p| {
                        p.as_str()
                            .ok_or("field paths must be strings".to_string())
                            .and_then(parse_path)
                    })
                    .collect(),
            }
        };
        let group_by = paths(c.get("group_by"))?;
        let fields = paths(c.get("field"))?;
        if kind != CorrType::EventCount && fields.is_empty() {
            return err("correlation.field is required");
        }
        let timespan_ns = parse_timespan(str_field(c, "timespan")?)?;
        let cond = c
            .get("condition")
            .and_then(Value::as_object)
            .filter(|m| m.len() == 1)
            .ok_or("correlation.condition must have one of gt or gte")?;
        let gte = match (
            cond.get("gt").and_then(int_of),
            cond.get("gte").and_then(int_of),
        ) {
            (Some(n), None) if n >= 0 => n + 1,
            (None, Some(n)) if n >= 1 => n,
            _ => return err("invalid correlation.condition"),
        };
        Ok(Correlation {
            kind,
            group_by,
            timespan_ns,
            fields,
            gte,
        })
    }

    /// Whether one (enriched) record satisfies the kind filter and condition.
    pub fn matches_event(&self, record: &Value) -> bool {
        let Some(kind) = record.get("kind").and_then(Value::as_str) else {
            return false;
        };
        if !self.kinds.contains(kind) {
            return false;
        }
        let results: Vec<bool> = self
            .selections
            .iter()
            .map(|ors| {
                ors.iter()
                    .any(|ands| ands.iter().all(|f| f.matches(record)))
            })
            .collect();
        eval(&self.condition, &results)
    }
}

/// Adds derived `process` fields (see `enrich` in the reference evaluator).
pub fn enrich(record: &mut Map<String, Value>) {
    let mut process = record
        .get("process")
        .and_then(Value::as_object)
        .cloned()
        .unwrap_or_default();
    if record.get("kind").and_then(Value::as_str) == Some("process.exec") {
        if let Some(data) = record.get("data").and_then(Value::as_object) {
            if let Some(p @ Value::String(_)) = data.get("path") {
                process.entry("path").or_insert_with(|| p.clone());
            }
            if let Some(a @ Value::Array(_)) = data.get("argv") {
                process.entry("argv").or_insert_with(|| a.clone());
            }
        }
    }
    if let Some(path) = process
        .get("path")
        .and_then(Value::as_str)
        .map(str::to_string)
    {
        let name = path.rsplit(['/', '\\']).next().unwrap_or("").to_string();
        process.entry("name").or_insert(Value::String(name));
    }
    if let Some(Value::Array(argv)) = process.get("argv") {
        if argv.iter().all(Value::is_string) {
            let line = argv
                .iter()
                .filter_map(Value::as_str)
                .collect::<Vec<_>>()
                .join(" ");
            process.entry("command_line").or_insert(Value::String(line));
        }
    }
    if !process.is_empty() {
        record.insert("process".into(), Value::Object(process));
    }
}

/// The loaded rules and the files that failed to load.
#[derive(Debug, Default)]
pub struct RuleSet {
    /// Valid rules.
    pub rules: Vec<Rule>,
    /// Invalid rule files.
    pub errors: Vec<RuleLoadError>,
    /// Directory the rules came from.
    pub dir: Option<PathBuf>,
}

impl RuleSet {
    /// Loads every `*.yml`/`*.yaml` rule under `dir`, skipping `tests`
    /// directories and dot-directories. Deprecated rules are not evaluated.
    pub fn load(dir: &Path) -> Self {
        let mut set = RuleSet {
            dir: Some(dir.to_path_buf()),
            ..Default::default()
        };
        let mut files = Vec::new();
        collect(dir, 0, &mut files);
        files.sort();
        let mut ids = HashSet::new();
        for f in files.into_iter().take(MAX_RULES) {
            let rel = f
                .strip_prefix(dir)
                .unwrap_or(&f)
                .to_string_lossy()
                .into_owned();
            match load_file(&f, &rel) {
                Ok(rule) => {
                    if !ids.insert(rule.info.id.clone()) {
                        set.errors.push(RuleLoadError {
                            file: rel,
                            error: "duplicate rule id".into(),
                        });
                    } else if rule.info.status != "deprecated" {
                        set.rules.push(rule);
                    }
                }
                Err(e) => set.errors.push(RuleLoadError {
                    file: rel,
                    error: e,
                }),
            }
        }
        set
    }
}

fn collect(dir: &Path, depth: usize, out: &mut Vec<PathBuf>) {
    if depth > 8 {
        return;
    }
    let Ok(entries) = std::fs::read_dir(dir) else {
        return;
    };
    for e in entries.flatten() {
        let name = e.file_name().to_string_lossy().into_owned();
        if name.starts_with('.') {
            continue;
        }
        let Ok(ft) = e.file_type() else { continue };
        let p = e.path();
        if ft.is_dir() {
            if name != "tests" && name != "schema" && name != "tools" && name != "docs" {
                collect(&p, depth + 1, out);
            }
        } else if ft.is_file() && (name.ends_with(".yml") || name.ends_with(".yaml")) {
            out.push(p);
        }
    }
}

fn load_file(path: &Path, rel: &str) -> Result<Rule, String> {
    let meta = std::fs::metadata(path).map_err(|e| e.to_string())?;
    if meta.len() > MAX_RULE_FILE_BYTES {
        return err("file too large");
    }
    let text = std::fs::read_to_string(path).map_err(|e| e.to_string())?;
    let doc = yaml::to_json(&text)?;
    Rule::from_value(&doc, rel)
}

/// Streaming correlation state of one rule.
#[derive(Debug, Default)]
pub struct CorrelationState {
    groups: HashMap<String, VecDeque<(i128, Value)>>,
}

impl Rule {
    /// Feeds a matching record to a correlation rule; true when the
    /// threshold is reached (the group's window is then cleared).
    pub fn correlate(&self, st: &mut CorrelationState, record: &Value, time_ns: i128) -> bool {
        let Some(c) = &self.correlation else {
            return true;
        };
        let mut key = Vec::new();
        for p in &c.group_by {
            match resolve(record, p) {
                Some(v) if !v.is_object() && !v.is_array() => key.push(v.clone()),
                _ => return false,
            }
        }
        let key = Value::Array(key).to_string();
        if !st.groups.contains_key(&key) && st.groups.len() >= MAX_GROUPS {
            // Drop the stalest groups rather than growing without bound.
            let cutoff = time_ns - c.timespan_ns;
            st.groups
                .retain(|_, w| w.back().is_some_and(|(t, _)| *t >= cutoff));
            if st.groups.len() >= MAX_GROUPS {
                st.groups.clear();
            }
        }
        let value = match c.kind {
            CorrType::EventCount => Value::Null,
            CorrType::ValueCount => resolve(record, &c.fields[0])
                .filter(|v| !v.is_object() && !v.is_array())
                .cloned()
                .unwrap_or(Value::Null),
            CorrType::ValueSum => {
                let s: i128 = c
                    .fields
                    .iter()
                    .filter_map(|f| {
                        resolve(record, f).and_then(|v| int_of(v).filter(|_| is_int(v)))
                    })
                    .sum();
                Value::String(s.to_string())
            }
        };
        let w = st.groups.entry(key.clone()).or_default();
        w.push_back((time_ns, value));
        if w.len() > MAX_WINDOW {
            w.pop_front();
        }
        while let Some((t, _)) = w.front() {
            if time_ns - *t > c.timespan_ns {
                w.pop_front();
            } else {
                break;
            }
        }
        let agg: i128 = match c.kind {
            CorrType::EventCount => w.len() as i128,
            CorrType::ValueCount => w
                .iter()
                .filter(|(_, v)| !v.is_null())
                .map(|(_, v)| v.to_string())
                .collect::<HashSet<_>>()
                .len() as i128,
            CorrType::ValueSum => w
                .iter()
                .filter_map(|(_, v)| v.as_str().and_then(|s| s.parse::<i128>().ok()))
                .sum(),
        };
        if agg >= c.gte {
            st.groups.remove(&key);
            return true;
        }
        false
    }
}

#[cfg(test)]
mod tests;
