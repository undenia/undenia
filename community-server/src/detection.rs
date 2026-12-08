// SPDX-License-Identifier: Apache-2.0

//! Stream evaluation of detection rules on accepted events.
//!
//! Captured content is treated as inert data: it is only compared, never
//! interpreted or executed.

use std::collections::HashMap;
use std::sync::Arc;

use serde_json::{json, Map, Value};
use sqlx::SqlitePool;
use tokio::sync::mpsc;
use undenia_format::{DeclaredGap, Event, Kind};

use crate::alerts::{self, Level, NewAlert};
use crate::ingest::Accepted;
use crate::rules::{enrich, CorrelationState, RuleSet};
use crate::util::truncate;

/// Most processes tracked per sensor (for `process.*` fields).
const MAX_PROCESSES: usize = 65_536;

#[derive(Clone, Debug)]
struct Proc {
    path: Option<String>,
    argv: Option<Value>,
    ppid: Option<i64>,
}

/// Rule evaluation state.
pub struct Detector {
    rules: Arc<RuleSet>,
    context: Value,
    processes: HashMap<String, HashMap<i64, Proc>>,
    correlation: Vec<CorrelationState>,
}

fn proc_json(p: &Proc) -> Value {
    let mut m = Map::new();
    if let Some(path) = &p.path {
        m.insert("path".into(), Value::String(path.clone()));
    }
    if let Some(argv) = &p.argv {
        m.insert("argv".into(), argv.clone());
    }
    Value::Object(m)
}

impl Detector {
    /// A detector for `rules`, with `[rules.context]` as `context.*`.
    pub fn new(rules: Arc<RuleSet>, context: Map<String, Value>) -> Self {
        let n = rules.rules.len();
        Self {
            rules,
            context: Value::Object(context),
            processes: HashMap::new(),
            correlation: (0..n).map(|_| CorrelationState::default()).collect(),
        }
    }

    /// Builds the evaluation record of an event.
    fn record(&self, e: &Event) -> Map<String, Value> {
        let mut r = Map::new();
        r.insert("kind".into(), Value::String(e.kind.to_string()));
        r.insert("time".into(), Value::String(e.time.to_string()));
        r.insert(
            "agent".into(),
            json!({"id": e.agent.id, "name": e.agent.name}),
        );
        r.insert("data".into(), Value::Object(e.data.clone()));
        r.insert("context".into(), self.context.clone());
        let procs = self.processes.get(&e.sensor.to_string());
        let lookup = |pid: Option<i64>| pid.and_then(|p| procs.and_then(|m| m.get(&p)));
        let pid = e.data.get("pid").and_then(Value::as_i64);
        if e.kind == Kind::ProcessExec {
            if let Some(parent) = lookup(e.data.get("ppid").and_then(Value::as_i64)) {
                r.insert("parent".into(), proc_json(parent));
            }
        } else if let Some(p) = lookup(pid) {
            r.insert("process".into(), proc_json(p));
            if let Some(parent) = lookup(p.ppid) {
                r.insert("parent".into(), proc_json(parent));
            }
        }
        enrich(&mut r);
        if let Some(Value::Object(parent)) = r.get_mut("parent") {
            if let Some(path) = parent
                .get("path")
                .and_then(Value::as_str)
                .map(str::to_string)
            {
                let name = path.rsplit(['/', '\\']).next().unwrap_or("").to_string();
                parent.entry("name").or_insert(Value::String(name));
            }
        }
        r
    }

    fn track(&mut self, e: &Event) {
        let pid = e.data.get("pid").and_then(Value::as_i64);
        let Some(pid) = pid else { return };
        let procs = self.processes.entry(e.sensor.to_string()).or_default();
        match e.kind {
            Kind::ProcessExec => {
                if procs.len() >= MAX_PROCESSES {
                    procs.clear();
                }
                procs.insert(
                    pid,
                    Proc {
                        path: e
                            .data
                            .get("path")
                            .and_then(Value::as_str)
                            .map(str::to_string),
                        argv: e.data.get("argv").filter(|v| v.is_array()).cloned(),
                        ppid: e.data.get("ppid").and_then(Value::as_i64),
                    },
                );
            }
            Kind::ProcessExit => {
                procs.remove(&pid);
            }
            _ => {}
        }
    }

    /// Evaluates every rule on one event; returns the alerts to raise.
    pub fn evaluate(&mut self, e: &Event) -> Vec<NewAlert> {
        let mut out = Vec::new();
        let record = Value::Object(self.record(e));
        let time_ns = e.time.unix_nanos().map_or(0, i128::from);
        for (i, rule) in self.rules.rules.iter().enumerate() {
            if !rule.matches_event(&record) {
                continue;
            }
            if !rule.correlate(&mut self.correlation[i], &record, time_ns) {
                continue;
            }
            let mut fields = Map::new();
            for f in &rule.fields {
                let mut cur = &record;
                let mut found = true;
                for p in f.split('.') {
                    match cur.get(p) {
                        Some(v) => cur = v,
                        None => {
                            found = false;
                            break;
                        }
                    }
                }
                if found {
                    let v = match cur {
                        Value::String(s) => Value::String(truncate(s, 1024).to_string()),
                        other => other.clone(),
                    };
                    fields.insert(f.clone(), v);
                }
            }
            out.push(NewAlert {
                source: "rule",
                code: rule.info.id.clone(),
                title: rule.info.title.clone(),
                level: rule.info.level,
                sensor: Some(e.sensor.to_string()),
                seq: Some(e.seq),
                agent_id: Some(e.agent.id.clone()),
                details: json!({"event_id": e.id.to_string(), "kind": e.kind.to_string(), "fields": fields}),
            });
        }
        out.extend(builtin(e));
        self.track(e);
        out
    }
}

/// Built-in alerts about the evidence itself.
fn builtin(e: &Event) -> Vec<NewAlert> {
    let sensor = e.sensor.to_string();
    match e.kind {
        Kind::SensorGap => {
            let details = match DeclaredGap::from_event(e) {
                Ok(g) => {
                    json!({"from_seq": g.from_seq, "to_seq": g.to_seq, "reason": truncate(&g.reason, 200)})
                }
                Err(_) => json!({"malformed": true}),
            };
            vec![alerts::integrity(
                "declared_gap",
                "The sensor reports lost events",
                Level::Medium,
                &sensor,
                Some(e.seq),
                details,
            )]
        }
        Kind::SensorStopped => vec![NewAlert {
            agent_id: None,
            ..alerts::integrity(
                "sensor_stopped",
                "The sensor stopped",
                Level::Low,
                &sensor,
                Some(e.seq),
                json!({}),
            )
        }],
        _ => Vec::new(),
    }
}

/// Runs detection until the channel closes.
pub async fn run(pool: SqlitePool, mut detector: Detector, mut rx: mpsc::Receiver<Vec<Accepted>>) {
    while let Some(batch) = rx.recv().await {
        for a in batch {
            for alert in detector.evaluate(&a.event) {
                if let Err(e) = alerts::raise(&pool, alert).await {
                    tracing::error!(error = %e, "cannot store alert");
                }
            }
        }
    }
}
