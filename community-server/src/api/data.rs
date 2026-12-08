// SPDX-License-Identifier: Apache-2.0

//! Read-only views of the evidence: sensors, agents, timeline, verification,
//! exports, rules and settings.

use axum::body::Body as HttpBody;
use axum::extract::{Path, Query, State};
use axum::http::header::{CONTENT_DISPOSITION, CONTENT_TYPE};
use axum::response::{IntoResponse, Response};
use axum::Json;
use serde::{Deserialize, Serialize};
use serde_json::{json, Map, Value};
use sqlx::QueryBuilder;
use tokio::sync::mpsc;
use undenia_format::Uuid7;
use utoipa::{IntoParams, ToSchema};

use super::Body;
use crate::auth::User;
use crate::db::audit;
use crate::error::{ApiError, ApiResult};
use crate::rules::{RuleInfo, RuleLoadError};
use crate::state::AppState;

fn parse_sensor(s: &str) -> Result<String, ApiError> {
    Uuid7::parse(s, "sensor")
        .map(|u| u.to_string())
        .map_err(|_| ApiError::bad_request("sensor must be a UUID v7"))
}

/// An enrolled sensor or gateway.
#[derive(Serialize, ToSchema)]
pub struct Sensor {
    /// UUID v7.
    pub id: String,
    /// Display name given at enrolment.
    pub name: String,
    /// `ok`, `quarantined` or `revoked`.
    pub status: String,
    /// Why the status was changed.
    pub status_reason: String,
    /// Enrolment time (Unix ms).
    pub enrolled_at: i64,
    /// Last batch received (Unix ms).
    pub last_seen_at: Option<i64>,
    /// Number of events received (next expected seq).
    pub next_seq: i64,
    /// Highest seq covered by a verified signature.
    pub last_checkpoint_seq: Option<i64>,
    /// Events after the last checkpoint.
    pub unsigned_events: i64,
    /// Ed25519 public key in force (base64url).
    pub current_key: String,
    /// Whether a client certificate was issued.
    pub mtls: bool,
}

/// Lists sensors.
#[utoipa::path(get, path = "/v1/sensors", tag = "sensors", responses((status = 200, body = [Sensor])))]
pub async fn list_sensors(State(st): State<AppState>, _u: User) -> ApiResult<Json<Vec<Sensor>>> {
    #[allow(clippy::type_complexity)]
    let rows: Vec<(String, String, String, String, i64, Option<i64>, i64, Option<i64>, String, Option<String>)> =
        sqlx::query_as(
            "SELECT id, name, status, status_reason, enrolled_at, last_seen_at, next_seq, last_cp_seq, current_key, cert_fingerprint \
             FROM sensors ORDER BY name, id LIMIT 10000",
        )
        .fetch_all(&st.pool)
        .await?;
    Ok(Json(
        rows.into_iter()
            .map(
                |(
                    id,
                    name,
                    status,
                    status_reason,
                    enrolled_at,
                    last_seen_at,
                    next_seq,
                    cp,
                    key,
                    fp,
                )| Sensor {
                    id,
                    name,
                    status,
                    status_reason,
                    enrolled_at,
                    last_seen_at,
                    next_seq,
                    last_checkpoint_seq: cp,
                    unsigned_events: next_seq - cp.map_or(0, |c| c + 1),
                    current_key: key,
                    mtls: fp.is_some(),
                },
            )
            .collect(),
    ))
}

/// An agent seen in events.
#[derive(Serialize, ToSchema)]
pub struct Agent {
    /// Stable agent id.
    pub id: String,
    /// Last known name.
    pub name: String,
    /// First event received (Unix ms).
    pub first_seen: i64,
    /// Last event received (Unix ms).
    pub last_seen: i64,
    /// Events received.
    pub events: i64,
    /// Sensor of the last event.
    pub last_sensor: String,
    /// Open alerts about the agent.
    pub open_alerts: i64,
}

/// Lists agents.
#[utoipa::path(get, path = "/v1/agents", tag = "evidence", responses((status = 200, body = [Agent])))]
pub async fn list_agents(State(st): State<AppState>, _u: User) -> ApiResult<Json<Vec<Agent>>> {
    let rows: Vec<(String, String, i64, i64, i64, String, i64)> = sqlx::query_as(
        "SELECT a.id, a.name, a.first_seen, a.last_seen, a.events, a.last_sensor, \
         (SELECT COUNT(*) FROM alerts l WHERE l.agent_id = a.id AND l.status = 'open') \
         FROM agents a ORDER BY a.last_seen DESC LIMIT 10000",
    )
    .fetch_all(&st.pool)
    .await?;
    Ok(Json(
        rows.into_iter()
            .map(
                |(id, name, first_seen, last_seen, events, last_sensor, open_alerts)| Agent {
                    id,
                    name,
                    first_seen,
                    last_seen,
                    events,
                    last_sensor,
                    open_alerts,
                },
            )
            .collect(),
    ))
}

/// Timeline filters. Results are newest first.
#[derive(Deserialize, IntoParams)]
#[serde(deny_unknown_fields)]
#[into_params(parameter_in = Query)]
pub struct EventQuery {
    /// Opaque cursor from the previous page.
    pub cursor: Option<i64>,
    /// Page size, 1 to 500 (default 50).
    pub limit: Option<i64>,
    /// Sensor id.
    pub sensor: Option<String>,
    /// Agent id.
    pub agent: Option<String>,
    /// Exact kind (`file.delete`) or family (`file.`).
    pub kind: Option<String>,
    /// Observation time lower bound (Unix ns, inclusive).
    pub since_ns: Option<i64>,
    /// Observation time upper bound (Unix ns, exclusive).
    pub until_ns: Option<i64>,
}

/// One stored event.
#[derive(Serialize, ToSchema)]
pub struct StoredEvent {
    /// Storage position.
    pub pos: i64,
    /// Reception time (Unix ms).
    pub received_at: i64,
    /// Entry hash (base64url).
    pub entry_hash: String,
    /// The event exactly as signed (SPEC §3).
    #[schema(value_type = Object)]
    pub event: Value,
}

/// A page of events.
#[derive(Serialize, ToSchema)]
pub struct EventPage {
    /// Events, newest first.
    pub items: Vec<StoredEvent>,
    /// Cursor of the next page, if any.
    pub next_cursor: Option<i64>,
}

fn event_value(jcs: &[u8]) -> Value {
    serde_json::from_slice(jcs).unwrap_or(Value::Null)
}

/// Searches the timeline (cursor pagination).
#[utoipa::path(get, path = "/v1/events", tag = "evidence", params(EventQuery),
    responses((status = 200, body = EventPage)))]
pub async fn list_events(
    State(st): State<AppState>,
    _u: User,
    Query(q): Query<EventQuery>,
) -> ApiResult<Json<EventPage>> {
    let limit = q.limit.unwrap_or(50);
    if !(1..=500).contains(&limit) {
        return Err(ApiError::bad_request("limit must be between 1 and 500"));
    }
    let mut b =
        QueryBuilder::new("SELECT pos, received_at, entry_hash, jcs FROM events WHERE 1 = 1");
    if let Some(c) = q.cursor {
        b.push(" AND pos < ").push_bind(c);
    }
    if let Some(s) = &q.sensor {
        b.push(" AND sensor = ").push_bind(parse_sensor(s)?);
    }
    if let Some(a) = &q.agent {
        if a.len() > 256 {
            return Err(ApiError::bad_request("agent is too long"));
        }
        b.push(" AND agent_id = ").push_bind(a.clone());
    }
    if let Some(k) = &q.kind {
        let valid = !k.is_empty()
            && k.len() <= 64
            && k.bytes()
                .all(|c| c.is_ascii_lowercase() || c.is_ascii_digit() || c == b'.' || c == b'_');
        if !valid {
            return Err(ApiError::bad_request("invalid kind"));
        }
        if k.ends_with('.') {
            // Family: compare the prefix (no LIKE, no wildcard injection).
            b.push(" AND substr(kind, 1, ")
                .push_bind(i64::try_from(k.len()).unwrap_or(64))
                .push(") = ")
                .push_bind(k.clone());
        } else {
            b.push(" AND kind = ").push_bind(k.clone());
        }
    }
    if let Some(t) = q.since_ns {
        b.push(" AND time_ns >= ").push_bind(t);
    }
    if let Some(t) = q.until_ns {
        b.push(" AND time_ns < ").push_bind(t);
    }
    b.push(" ORDER BY pos DESC LIMIT ").push_bind(limit + 1);
    let mut rows: Vec<(i64, i64, String, Vec<u8>)> = b.build_query_as().fetch_all(&st.pool).await?;
    let more = rows.len() as i64 > limit;
    rows.truncate(usize::try_from(limit).unwrap_or(50));
    let next_cursor = if more { rows.last().map(|r| r.0) } else { None };
    Ok(Json(EventPage {
        items: rows
            .into_iter()
            .map(|(pos, received_at, entry_hash, jcs)| StoredEvent {
                pos,
                received_at,
                entry_hash,
                event: event_value(&jcs),
            })
            .collect(),
        next_cursor,
    }))
}

/// One event with its signature status.
#[derive(Serialize, ToSchema)]
pub struct EventDetail {
    /// The event.
    pub stored: StoredEvent,
    /// Seq of the first checkpoint covering this event, if any.
    pub signed_by_checkpoint: Option<i64>,
}

/// Returns one event.
#[utoipa::path(get, path = "/v1/events/{sensor}/{seq}", tag = "evidence",
    params(("sensor" = String, Path), ("seq" = i64, Path)),
    responses((status = 200, body = EventDetail), (status = 404, body = crate::error::ErrorBody)))]
pub async fn get_event(
    State(st): State<AppState>,
    _u: User,
    Path((sensor, seq)): Path<(String, i64)>,
) -> ApiResult<Json<EventDetail>> {
    let sensor = parse_sensor(&sensor)?;
    let row: Option<(i64, i64, String, Vec<u8>)> = sqlx::query_as(
        "SELECT pos, received_at, entry_hash, jcs FROM events WHERE sensor = ? AND seq = ?",
    )
    .bind(&sensor)
    .bind(seq)
    .fetch_optional(&st.pool)
    .await?;
    let (pos, received_at, entry_hash, jcs) = row.ok_or_else(ApiError::not_found)?;
    let cp: Option<(i64,)> = sqlx::query_as(
        "SELECT MIN(seq) FROM checkpoints WHERE sensor = ? AND seq >= ? HAVING COUNT(*) > 0",
    )
    .bind(&sensor)
    .bind(seq)
    .fetch_optional(&st.pool)
    .await?;
    Ok(Json(EventDetail {
        stored: StoredEvent {
            pos,
            received_at,
            entry_hash,
            event: event_value(&jcs),
        },
        signed_by_checkpoint: cp.map(|c| c.0),
    }))
}

/// What to verify.
#[derive(Deserialize, ToSchema, Default)]
#[serde(deny_unknown_fields)]
pub struct VerifyRequest {
    /// One sensor, or every sensor when absent.
    pub sensor: Option<String>,
}

/// Verification result, in the offline verifier's report format
/// (`undenia-verify-report/1`).
#[derive(Serialize, ToSchema)]
pub struct VerifyResponse {
    /// The report.
    #[schema(value_type = Object)]
    pub report: undenia_format::Report,
}

/// Re-verifies the stored chains against the registered keys, exactly like
/// the offline verifier.
#[utoipa::path(post, path = "/v1/verify", tag = "evidence", request_body = VerifyRequest,
    responses((status = 200, body = VerifyResponse)))]
pub async fn verify(
    State(st): State<AppState>,
    user: User,
    Body(req): Body<VerifyRequest>,
) -> ApiResult<Json<VerifyResponse>> {
    let sensor = req.sensor.as_deref().map(parse_sensor).transpose()?;
    let report = crate::export::verify_stored(&st.pool, sensor.as_deref()).await?;
    audit(
        &st.pool,
        &user.username,
        "verify",
        sensor.as_deref().unwrap_or("*"),
        json!({"status": report.status}),
    )
    .await?;
    Ok(Json(VerifyResponse { report }))
}

/// Export filter.
#[derive(Deserialize, IntoParams)]
#[serde(deny_unknown_fields)]
#[into_params(parameter_in = Query)]
pub struct ExportQuery {
    /// One sensor, or every sensor when absent.
    pub sensor: Option<String>,
}

fn attachment(name: &str, mime: &str, body: HttpBody) -> Response {
    (
        [
            (CONTENT_TYPE, mime.to_string()),
            (
                CONTENT_DISPOSITION,
                format!("attachment; filename=\"{name}\""),
            ),
        ],
        body,
    )
        .into_response()
}

/// Downloads a verifiable export (JSON Lines, SPEC §7).
#[utoipa::path(get, path = "/v1/export", tag = "evidence", params(ExportQuery),
    responses((status = 200, description = "JSON Lines export", content_type = "application/x-ndjson")))]
pub async fn export(
    State(st): State<AppState>,
    user: User,
    Query(q): Query<ExportQuery>,
) -> ApiResult<Response> {
    let sensor = q.sensor.as_deref().map(parse_sensor).transpose()?;
    audit(
        &st.pool,
        &user.username,
        "export",
        sensor.as_deref().unwrap_or("*"),
        json!({}),
    )
    .await?;
    let (tx, mut rx) = mpsc::channel::<Vec<u8>>(256);
    let pool = st.pool.clone();
    tokio::spawn(async move {
        if let Err(e) = crate::export::export_lines(&pool, sensor.as_deref(), &tx).await {
            tracing::error!(error = %e, "export failed");
        }
    });
    let (btx, brx) = mpsc::channel::<Result<Vec<u8>, std::io::Error>>(256);
    tokio::spawn(async move {
        while let Some(mut line) = rx.recv().await {
            line.push(b'\n');
            if btx.send(Ok(line)).await.is_err() {
                break;
            }
        }
    });
    let body = HttpBody::from_stream(tokio_stream::wrappers::ReceiverStream::new(brx));
    Ok(attachment(
        "undenia-export.jsonl",
        "application/x-ndjson",
        body,
    ))
}

/// Registered sensor keys (`keys.json` for `undenia-verify --keys`).
#[utoipa::path(get, path = "/v1/export/keys", tag = "evidence",
    responses((status = 200, description = "{\"sensors\": {\"<uuid>\": [\"<base64url key>\"]}}", content_type = "application/json")))]
pub async fn export_keys(State(st): State<AppState>, _u: User) -> ApiResult<Response> {
    let keys = crate::export::trusted_keys(&st.pool).await?;
    Ok(attachment(
        "keys.json",
        "application/json",
        HttpBody::from(keys.to_json()),
    ))
}

/// OpenTimestamps proofs (`anchors.jsonl`).
#[utoipa::path(get, path = "/v1/export/anchors", tag = "evidence",
    responses((status = 200, description = "JSON Lines", content_type = "application/x-ndjson")))]
pub async fn export_anchors(State(st): State<AppState>, _u: User) -> ApiResult<Response> {
    let lines = crate::export::anchor_lines(&st.pool).await?;
    let mut body = lines.join("\n");
    if !body.is_empty() {
        body.push('\n');
    }
    Ok(attachment(
        "anchors.jsonl",
        "application/x-ndjson",
        HttpBody::from(body),
    ))
}

/// Loaded rules.
#[derive(Serialize, ToSchema)]
pub struct RulesResponse {
    /// Directory read at start-up.
    pub dir: Option<String>,
    /// Active rules.
    pub rules: Vec<RuleInfo>,
    /// Files that could not be loaded.
    pub errors: Vec<RuleLoadError>,
}

/// Lists detection rules.
#[utoipa::path(get, path = "/v1/rules", tag = "alerts", responses((status = 200, body = RulesResponse)))]
pub async fn list_rules(State(st): State<AppState>, _u: User) -> ApiResult<Json<RulesResponse>> {
    Ok(Json(RulesResponse {
        dir: st.rules.dir.as_ref().map(|d| d.display().to_string()),
        rules: st.rules.rules.iter().map(|r| r.info.clone()).collect(),
        errors: st.rules.errors.clone(),
    }))
}

/// Effective settings (no secrets).
#[derive(Serialize, ToSchema)]
pub struct Settings {
    /// Server version.
    pub version: &'static str,
    /// Edition.
    pub edition: &'static str,
    /// Retention in days (0 = forever).
    pub retention_days: u64,
    /// TLS mode.
    pub tls_mode: String,
    /// SHA-256 of the server certificate.
    pub server_cert_sha256: Option<String>,
    /// SHA-256 of the CA issuing sensor certificates.
    pub sensor_ca_sha256: Option<String>,
    /// gRPC listener, if enabled.
    pub grpc_listen: Option<String>,
    /// Client certificate policy.
    pub grpc_client_auth: String,
    /// Whether OpenTimestamps anchoring is on.
    pub anchoring_enabled: bool,
    /// Calendars used for anchoring.
    pub anchoring_calendars: Vec<String>,
    /// Minutes between anchors.
    pub anchoring_interval_minutes: u64,
    /// Silence before a sensor alert, in minutes.
    pub sensor_silence_minutes: u64,
    /// Approval timeout, in minutes.
    pub approval_timeout_minutes: u64,
    /// Session idle timeout, in minutes.
    pub session_idle_minutes: u64,
    /// Rules directory.
    pub rules_dir: Option<String>,
    /// Number of active rules.
    pub rules_loaded: usize,
    /// Deployment context visible to rules.
    #[schema(value_type = Object)]
    pub rules_context: Map<String, Value>,
}

/// Effective configuration.
#[utoipa::path(get, path = "/v1/settings", tag = "system", responses((status = 200, body = Settings)))]
pub async fn settings(State(st): State<AppState>, _u: User) -> ApiResult<Json<Settings>> {
    let c = &st.cfg;
    Ok(Json(Settings {
        version: env!("CARGO_PKG_VERSION"),
        edition: "community",
        retention_days: c.retention.days,
        tls_mode: format!("{:?}", c.tls.mode).to_lowercase(),
        server_cert_sha256: st.server_cert_fingerprint.clone(),
        sensor_ca_sha256: st.sensor_ca.as_ref().map(|ca| ca.fingerprint()),
        grpc_listen: c.grpc.enabled.then(|| c.grpc.listen.to_string()),
        grpc_client_auth: format!("{:?}", c.grpc.client_auth).to_lowercase(),
        anchoring_enabled: c.anchoring.enabled,
        anchoring_calendars: c.anchoring.calendars.clone(),
        anchoring_interval_minutes: c.anchoring.interval_minutes,
        sensor_silence_minutes: c.alerts.sensor_silence_minutes,
        approval_timeout_minutes: c.approvals.timeout_minutes,
        session_idle_minutes: c.auth.session_idle_minutes,
        rules_dir: st.rules.dir.as_ref().map(|d| d.display().to_string()),
        rules_loaded: st.rules.rules.len(),
        rules_context: c.rules_context(),
    }))
}
