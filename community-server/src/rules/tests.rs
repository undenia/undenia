// SPDX-License-Identifier: Apache-2.0

#![allow(clippy::unwrap_used, clippy::expect_used, clippy::panic)]

use super::*;
use serde_json::json;

fn rule(yaml_text: &str) -> Rule {
    Rule::from_value(&yaml::to_json(yaml_text).unwrap(), "t.yml").unwrap()
}

fn rule_err(yaml_text: &str) -> String {
    Rule::from_value(&yaml::to_json(yaml_text).unwrap(), "t.yml").unwrap_err()
}

const HEADER: &str = "title: Test rule for the engine\nid: 7c1f0e7a-3d0b-4a7e-9c55-2a6f5f1d8b10\nstatus: experimental\ndescription: A rule used by the unit tests of the engine.\nreferences: [https://example.org]\nauthor: tests\ndate: 2026-12-08\nfalsepositives: [none]\nlevel: high\n";

fn with(body: &str) -> String {
    format!("{HEADER}{body}")
}

fn record(v: Value) -> Value {
    let mut m = v.as_object().unwrap().clone();
    enrich(&mut m);
    Value::Object(m)
}

/// Runs a list of records through a rule like the reference `Rule.matches`.
fn matches_records(r: &Rule, records: &[Value]) -> bool {
    let mut st = CorrelationState::default();
    let mut hits: Vec<(i128, Value)> = records
        .iter()
        .map(|rec| record(rec.clone()))
        .filter(|rec| r.matches_event(rec))
        .map(|rec| {
            let t = rec
                .get("time")
                .and_then(Value::as_str)
                .and_then(|s| undenia_format::Timestamp::parse(s, "time").ok())
                .and_then(|t| t.unix_nanos())
                .map_or(0, i128::from);
            (t, rec)
        })
        .collect();
    hits.sort_by_key(|(t, _)| *t);
    hits.iter().any(|(t, rec)| r.correlate(&mut st, rec, *t))
}

#[test]
fn selections_conditions_and_modifiers() {
    let r = rule(&with(
        "logsource: {product: undenia, kinds: [file.delete, file.write]}\n\
         detection:\n  sel:\n    data.path|endswith: ['.log', '.jsonl']\n  tmp:\n    data.path|startswith|cased: /tmp/\n  condition: sel and not tmp\n",
    ));
    let rec = |kind: &str, path: &str| {
        record(
            json!({"kind": kind, "agent": {"id": "a", "name": ""}, "data": {"pid": 1, "path": path}}),
        )
    };
    assert!(r.matches_event(&rec("file.delete", "/var/x/APP.LOG")));
    assert!(!r.matches_event(&rec("file.delete", "/tmp/app.log")));
    assert!(r.matches_event(&rec("file.delete", "/TMP/app.log")));
    assert!(!r.matches_event(&rec("file.open", "/var/app.log")));
    assert!(!r.matches_event(&rec("file.write", "/var/app.txt")));
}

#[test]
fn regex_cidr_numbers_exists_and_all() {
    let r = rule(&with(
        "logsource: {product: undenia, kinds: [net.connect]}\n\
         detection:\n  private:\n    data.dst_ip|cidr: ['10.0.0.0/8', 'fd00::/8']\n  port:\n    data.dst_port|gte: 1024\n  host:\n    data.dst_host|exists: true\n  meta:\n    data.dst_host|re: '^metadata\\.'\n  condition: (private and port) or (host and meta)\n",
    ));
    let rec = |ip: &str, port: i64, host: Option<&str>| {
        let mut d = json!({"pid": 1, "proto": "tcp", "dst_ip": ip, "dst_port": port});
        if let Some(h) = host {
            d["dst_host"] = json!(h);
        }
        record(json!({"kind": "net.connect", "agent": {"id": "a", "name": ""}, "data": d}))
    };
    assert!(r.matches_event(&rec("10.1.2.3", 8080, None)));
    assert!(!r.matches_event(&rec("10.1.2.3", 80, None)));
    assert!(!r.matches_event(&rec("11.1.2.3", 8080, None)));
    assert!(r.matches_event(&rec("fd12::1", 2000, None)));
    assert!(r.matches_event(&rec("1.1.1.1", 80, Some("Metadata.google.internal"))));
    assert!(!r.matches_event(&rec("1.1.1.1", 80, Some("x.metadata"))));

    let all = rule(&with(
        "logsource: {product: undenia, kinds: [process.exec]}\n\
         detection:\n  sel:\n    process.command_line|contains|all: [curl, '| sh']\n  condition: sel\n",
    ));
    let exec = |argv: Value| {
        record(
            json!({"kind": "process.exec", "agent": {"id": "a", "name": ""},
        "data": {"pid": 1, "ppid": 0, "path": "/bin/sh", "argv": argv, "uid": 0, "cwd": "/"}}),
        )
    };
    assert!(all.matches_event(&exec(json!(["sh", "-c", "curl x | sh"]))));
    assert!(!all.matches_event(&exec(json!(["sh", "-c", "curl x"]))));
}

#[test]
fn enrich_derives_process_fields() {
    let r = record(
        json!({"kind": "process.exec", "agent": {"id": "a", "name": ""},
        "data": {"pid": 1, "path": "C:\\Windows\\cmd.exe", "argv": ["cmd", "/c", "dir"]}}),
    );
    assert_eq!(r["process"]["name"], json!("cmd.exe"));
    assert_eq!(r["process"]["command_line"], json!("cmd /c dir"));
}

#[test]
fn fieldref_and_null() {
    let r = rule(&with(
        "logsource: {product: undenia, kinds: [file.delete]}\n\
         detection:\n  sel:\n    data.path|startswith|fieldref: context.paths\n  nonew:\n    data.new_path: null\n  condition: sel and nonew\n",
    ));
    let rec = |ctx: Value| {
        record(
            json!({"kind": "file.delete", "agent": {"id": "a", "name": ""},
        "data": {"pid": 1, "path": "/var/log/a/x"}, "context": ctx}),
        )
    };
    assert!(r.matches_event(&rec(json!({"paths": ["/var/log/a/"]}))));
    assert!(!r.matches_event(&rec(json!({"paths": ["/srv/"]}))));
    assert!(!r.matches_event(&rec(json!({}))));
}

#[test]
fn one_of_and_all_of() {
    let r = rule(&with(
        "logsource: {product: undenia, kinds: [file.open]}\n\
         detection:\n  key_ssh:\n    data.path|contains: /.ssh/\n  key_aws:\n    data.path|contains: /.aws/\n  condition: 1 of key_*\n",
    ));
    let rec = |p: &str| {
        record(
            json!({"kind": "file.open", "agent": {"id": "a", "name": ""}, "data": {"pid": 1, "path": p}}),
        )
    };
    assert!(r.matches_event(&rec("/h/.aws/credentials")));
    assert!(!r.matches_event(&rec("/h/x")));
    let r = rule(&with(
        "logsource: {product: undenia, kinds: [file.open]}\n\
         detection:\n  a:\n    data.path|contains: x\n  b:\n    data.path|contains: y\n  condition: all of them\n",
    ));
    assert!(r.matches_event(&rec("/xy")));
    assert!(!r.matches_event(&rec("/x")));
}

#[test]
fn invalid_rules_are_rejected() {
    let base = "logsource: {product: undenia, kinds: [file.open]}\n";
    for (det, why) in [
        (
            "detection:\n  sel:\n    data.path|nope: x\n  condition: sel\n",
            "unknown modifier",
        ),
        (
            "detection:\n  sel:\n    data.path: x\n  condition: other\n",
            "undefined",
        ),
        (
            "detection:\n  sel:\n    data.path: x\n  unused:\n    data.path: y\n  condition: sel\n",
            "never used",
        ),
        (
            "detection:\n  sel:\n    bad.path: x\n  condition: sel\n",
            "invalid field path",
        ),
        (
            "detection:\n  sel:\n    data.path|re: '('\n  condition: sel\n",
            "invalid regex",
        ),
        (
            "detection:\n  sel:\n    data.pid|gt: x\n  condition: sel\n",
            "integers",
        ),
        (
            "detection:\n  sel:\n    data.ip|cidr: nope\n  condition: sel\n",
            "network",
        ),
        (
            "detection:\n  sel:\n    data.path|contains|startswith: x\n  condition: sel\n",
            "combined",
        ),
        (
            "detection:\n  sel:\n    data.path: x\n  condition: sel and\n",
            "end of condition",
        ),
    ] {
        let e = rule_err(&with(&format!("{base}{det}")));
        assert!(e.contains(why), "{why}: {e}");
    }
    assert!(Rule::from_value(&json!({"title": "x"}), "t").is_err());
}

#[test]
fn correlation_event_count() {
    let r = rule(&with(
        "logsource: {product: undenia, kinds: [file.delete]}\n\
         detection:\n  sel:\n    data.path|exists: true\n  condition: sel\n\
         correlation:\n  type: event_count\n  group_by: [agent.id]\n  timespan: 1m\n  condition: {gte: 3}\n",
    ));
    let ev = |agent: &str, sec: u32| {
        json!({"kind": "file.delete", "time": format!("2026-12-08T10:00:{sec:02}.000000000Z"),
        "agent": {"id": agent, "name": ""}, "data": {"pid": 1, "path": "/x"}})
    };
    assert!(matches_records(&r, &[ev("a", 1), ev("a", 2), ev("a", 3)]));
    assert!(!matches_records(&r, &[ev("a", 1), ev("b", 2), ev("a", 3)]));
    let far = json!({"kind": "file.delete", "time": "2026-12-08T10:05:00.000000000Z",
        "agent": {"id": "a", "name": ""}, "data": {"pid": 1, "path": "/x"}});
    assert!(!matches_records(&r, &[ev("a", 1), ev("a", 2), far]));
}

#[test]
fn cidr_masks() {
    assert!(in_net(
        "192.168.1.7".parse().unwrap(),
        parse_net("192.168.0.0/16").unwrap()
    ));
    assert!(!in_net(
        "192.169.1.7".parse().unwrap(),
        parse_net("192.168.0.0/16").unwrap()
    ));
    assert!(in_net(
        "1.2.3.4".parse().unwrap(),
        parse_net("0.0.0.0/0").unwrap()
    ));
    assert!(!in_net(
        "::1".parse().unwrap(),
        parse_net("0.0.0.0/0").unwrap()
    ));
    assert!(parse_net("1.2.3.4/33").is_none());
}

/// Runs the test cases of the community rules repository when
/// `UNDENIA_RULES_DIR` points to a checkout of `undenia/rules`.
#[test]
fn community_rules_conformance() {
    let Some(dir) = std::env::var_os("UNDENIA_RULES_DIR") else {
        return;
    };
    let dir = PathBuf::from(dir);
    let set = RuleSet::load(&dir);
    assert!(
        set.errors.is_empty(),
        "rules failed to load: {:?}",
        set.errors
    );
    assert!(!set.rules.is_empty());
    let mut cases = 0;
    for entry in std::fs::read_dir(dir.join("tests")).unwrap() {
        let path = entry.unwrap().path();
        let doc = yaml::to_json(&std::fs::read_to_string(&path).unwrap()).unwrap();
        let id = doc["rule"].as_str().unwrap();
        let Some(rule) = set.rules.iter().find(|r| r.info.id == id) else {
            continue;
        };
        for case in doc["cases"].as_array().unwrap() {
            let mut records: Vec<Value> = match (case.get("event"), case.get("events")) {
                (Some(e), _) => vec![e.clone()],
                (_, Some(Value::Array(es))) => es.clone(),
                _ => panic!("case without events"),
            };
            if let Some(ctx) = case.get("context") {
                for r in &mut records {
                    r["context"] = ctx.clone();
                }
            }
            let expected = case["expect"] == "match";
            assert_eq!(
                matches_records(rule, &records),
                expected,
                "{}: {}",
                path.display(),
                case["name"]
            );
            cases += 1;
        }
    }
    assert!(cases > 0);
}
