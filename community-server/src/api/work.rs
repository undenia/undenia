// SPDX-License-Identifier: Apache-2.0

//! Day-to-day work: alerts, approvals, sensor enrolment and status.

use axum::extract::{Path, Query, State};
use axum::Json;
use serde::{Deserialize, Serialize};
use serde_json::{json, Value};
use undenia_format::Uuid7;
use utoipa::{IntoParams, ToSchema};

use super::Body;
use crate::auth::{Admin, User, ENROLL_TOKEN_PREFIX};
use crate::db::audit;
use crate::error::{ApiError, ApiResult};
use crate::state::AppState;
use crate::util::{new_secret, now_ms, secret_hash, truncate};

/// Alert filters.
#[derive(Deserialize, IntoParams)]
#[serde(deny_unknown_fields)]
#[into_params(parameter_in = Query)]
pub struct AlertQuery {
    /// `open`, `acknowledged` or `closed`; all when absent.
    pub status: Option<String>,
    /// Cursor from the previous page.
    pub cursor: Option<i64>,
    /// Page size, 1 to 500 (default 100).
    pub limit: Option<i64>,
}

/// An alert.
#[derive(Serialize, ToSchema)]
pub struct Alert {
    /// Id.
    pub id: i64,
    /// Creation time (Unix ms).
    pub created_at: i64,
    /// `rule` or `integrity`.
    pub source: String,
    /// Rule id, or integrity code (`chain_broken`, `fork`, `sensor_silent`…).
    pub code: String,
    /// Title (rule title, or English text for integrity alerts).
    pub title: String,
    /// Severity.
    pub level: String,
    /// Sensor.
    pub sensor: Option<String>,
    /// Event seq.
    pub seq: Option<i64>,
    /// Agent.
    pub agent_id: Option<String>,
    /// Details.
    #[schema(value_type = Object)]
    pub details: Value,
    /// `open`, `acknowledged` or `closed`.
    pub status: String,
    /// Last change (Unix ms).
    pub updated_at: i64,
    /// Who changed the status last.
    pub updated_by: Option<String>,
}

/// A page of alerts.
#[derive(Serialize, ToSchema)]
pub struct AlertPage {
    /// Alerts, newest first.
    pub items: Vec<Alert>,
    /// Cursor of the next page.
    pub next_cursor: Option<i64>,
}

fn check_status(s: &str, allowed: &[&str]) -> Result<(), ApiError> {
    if allowed.contains(&s) {
        Ok(())
    } else {
        Err(ApiError::bad_request(format!(
            "status must be one of {allowed:?}"
        )))
    }
}

/// Lists alerts, newest first.
#[utoipa::path(get, path = "/v1/alerts", tag = "alerts", params(AlertQuery),
    responses((status = 200, body = AlertPage)))]
pub async fn list_alerts(
    State(st): State<AppState>,
    _u: User,
    Query(q): Query<AlertQuery>,
) -> ApiResult<Json<AlertPage>> {
    let limit = q.limit.unwrap_or(100);
    if !(1..=500).contains(&limit) {
        return Err(ApiError::bad_request("limit must be between 1 and 500"));
    }
    if let Some(s) = &q.status {
        check_status(s, &["open", "acknowledged", "closed"])?;
    }
    #[allow(clippy::type_complexity)]
    let mut rows: Vec<(i64, i64, String, String, String, String, Option<String>, Option<i64>, Option<String>, String, String, i64, Option<String>)> =
        sqlx::query_as(
            "SELECT id, created_at, source, code, title, level, sensor, seq, agent_id, details, status, updated_at, updated_by \
             FROM alerts WHERE (? IS NULL OR status = ?) AND (? IS NULL OR id < ?) ORDER BY id DESC LIMIT ?",
        )
        .bind(&q.status)
        .bind(&q.status)
        .bind(q.cursor)
        .bind(q.cursor)
        .bind(limit + 1)
        .fetch_all(&st.pool)
        .await?;
    let more = rows.len() as i64 > limit;
    rows.truncate(usize::try_from(limit).unwrap_or(100));
    let next_cursor = if more { rows.last().map(|r| r.0) } else { None };
    Ok(Json(AlertPage {
        items: rows
            .into_iter()
            .map(|r| Alert {
                id: r.0,
                created_at: r.1,
                source: r.2,
                code: r.3,
                title: r.4,
                level: r.5,
                sensor: r.6,
                seq: r.7,
                agent_id: r.8,
                details: serde_json::from_str(&r.9).unwrap_or(Value::Null),
                status: r.10,
                updated_at: r.11,
                updated_by: r.12,
            })
            .collect(),
        next_cursor,
    }))
}

/// New alert status.
#[derive(Deserialize, ToSchema)]
#[serde(deny_unknown_fields)]
pub struct AlertUpdate {
    /// `open`, `acknowledged` or `closed`.
    pub status: String,
}

/// Acknowledges, closes or reopens an alert.
#[utoipa::path(post, path = "/v1/alerts/{id}", tag = "alerts", params(("id" = i64, Path)),
    request_body = AlertUpdate, responses((status = 200, body = super::Ok)))]
pub async fn update_alert(
    State(st): State<AppState>,
    user: User,
    Path(id): Path<i64>,
    Body(req): Body<AlertUpdate>,
) -> ApiResult<Json<super::Ok>> {
    check_status(&req.status, &["open", "acknowledged", "closed"])?;
    let r =
        sqlx::query("UPDATE alerts SET status = ?, updated_at = ?, updated_by = ? WHERE id = ?")
            .bind(&req.status)
            .bind(now_ms())
            .bind(&user.username)
            .bind(id)
            .execute(&st.pool)
            .await?;
    if r.rows_affected() == 0 {
        return Err(ApiError::not_found());
    }
    audit(
        &st.pool,
        &user.username,
        "alert.status",
        &id.to_string(),
        json!({"status": req.status}),
    )
    .await?;
    Ok(super::Ok::json())
}

/// Approval filters.
#[derive(Deserialize, IntoParams)]
#[serde(deny_unknown_fields)]
#[into_params(parameter_in = Query)]
pub struct ApprovalQuery {
    /// `pending`, `approved`, `denied` or `expired`; all when absent.
    pub status: Option<String>,
}

/// A request for human approval, made by a gateway.
#[derive(Serialize, ToSchema)]
pub struct Approval {
    /// Request id (from the `approval.requested` event).
    pub request_id: String,
    /// Gateway (sensor) that asked.
    pub sensor: String,
    /// Action to approve, as described by the gateway.
    pub action: String,
    /// Agent concerned.
    pub agent_id: String,
    /// Extra details from the gateway.
    #[schema(value_type = Object)]
    pub details: Value,
    /// Request time (Unix ms).
    pub requested_at: i64,
    /// Seq of the `approval.requested` event, once received.
    pub requested_seq: Option<i64>,
    /// Deadline (Unix ms); past it, the request counts as denied.
    pub expires_at: i64,
    /// `pending`, `approved`, `denied` or `expired`.
    pub status: String,
    /// Who decided.
    pub decided_by: Option<String>,
    /// When (Unix ms).
    pub decided_at: Option<i64>,
    /// Reason given.
    pub reason: String,
    /// Seq of the `approval.decided` event, once the gateway recorded it.
    pub recorded_seq: Option<i64>,
}

#[allow(clippy::type_complexity)]
type ApprovalRow = (
    String,
    String,
    String,
    String,
    String,
    i64,
    Option<i64>,
    i64,
    String,
    Option<String>,
    Option<i64>,
    String,
    Option<i64>,
);

/// Column list shared by the approval queries. A macro rather than a `const`
/// so the queries stay `&'static str` literals (no runtime string building).
macro_rules! approval_columns {
    () => {
        "request_id, sensor, action, agent_id, details, requested_at, requested_seq, expires_at, status, decided_by, decided_at, reason, recorded_seq"
    };
}

/// Converts a row.
pub(crate) fn approval(r: ApprovalRow) -> Approval {
    Approval {
        request_id: r.0,
        sensor: r.1,
        action: r.2,
        agent_id: r.3,
        details: serde_json::from_str(&r.4).unwrap_or(Value::Null),
        requested_at: r.5,
        requested_seq: r.6,
        expires_at: r.7,
        status: r.8,
        decided_by: r.9,
        decided_at: r.10,
        reason: r.11,
        recorded_seq: r.12,
    }
}

/// Fetches one approval.
pub(crate) async fn fetch_approval(st: &AppState, id: &str) -> Result<Option<Approval>, ApiError> {
    let row: Option<ApprovalRow> = sqlx::query_as(concat!(
        "SELECT ",
        approval_columns!(),
        " FROM approvals WHERE request_id = ?"
    ))
    .bind(id)
    .fetch_optional(&st.pool)
    .await?;
    Ok(row.map(approval))
}

/// Lists approvals, pending first.
#[utoipa::path(get, path = "/v1/approvals", tag = "approvals", params(ApprovalQuery),
    responses((status = 200, body = [Approval])))]
pub async fn list_approvals(
    State(st): State<AppState>,
    _u: User,
    Query(q): Query<ApprovalQuery>,
) -> ApiResult<Json<Vec<Approval>>> {
    if let Some(s) = &q.status {
        check_status(s, &["pending", "approved", "denied", "expired"])?;
    }
    crate::tasks::expire_approvals(&st.pool).await?;
    let rows: Vec<ApprovalRow> = sqlx::query_as(concat!(
        "SELECT ",
        approval_columns!(),
        " FROM approvals WHERE (? IS NULL OR status = ?) \
         ORDER BY status = 'pending' DESC, requested_at DESC LIMIT 1000"
    ))
    .bind(&q.status)
    .bind(&q.status)
    .fetch_all(&st.pool)
    .await?;
    Ok(Json(rows.into_iter().map(approval).collect()))
}

/// A decision.
#[derive(Deserialize, ToSchema)]
#[serde(deny_unknown_fields)]
pub struct Decision {
    /// `approved` or `denied`.
    pub decision: String,
    /// Optional reason (at most 1000 characters).
    #[serde(default)]
    pub reason: String,
}

/// Approves or denies a pending request. The gateway fetches the decision
/// and records it in its own chain as `approval.decided`.
#[utoipa::path(post, path = "/v1/approvals/{id}/decision", tag = "approvals",
    params(("id" = String, Path)), request_body = Decision,
    responses((status = 200, body = Approval), (status = 409, body = crate::error::ErrorBody)))]
pub async fn decide_approval(
    State(st): State<AppState>,
    user: User,
    Path(id): Path<String>,
    Body(req): Body<Decision>,
) -> ApiResult<Json<Approval>> {
    check_status(&req.decision, &["approved", "denied"])?;
    if req.reason.chars().count() > 1000 {
        return Err(ApiError::bad_request("reason is too long"));
    }
    let now = now_ms();
    let r = sqlx::query(
        "UPDATE approvals SET status = ?, decided_by = ?, decided_at = ?, reason = ? \
         WHERE request_id = ? AND status = 'pending' AND expires_at > ?",
    )
    .bind(&req.decision)
    .bind(&user.username)
    .bind(now)
    .bind(&req.reason)
    .bind(&id)
    .bind(now)
    .execute(&st.pool)
    .await?;
    if r.rows_affected() == 0 {
        return match fetch_approval(&st, &id).await? {
            None => Err(ApiError::not_found()),
            Some(_) => Err(ApiError::conflict("the request is no longer pending")),
        };
    }
    audit(
        &st.pool,
        &user.username,
        "approval.decided",
        truncate(&id, 256),
        json!({"decision": req.decision}),
    )
    .await?;
    fetch_approval(&st, &id)
        .await?
        .map(Json)
        .ok_or_else(ApiError::not_found)
}

/// Enrolment token request.
#[derive(Deserialize, ToSchema)]
#[serde(deny_unknown_fields)]
pub struct EnrollmentTokenRequest {
    /// Label for the sensor or gateway to enrol (1 to 100 characters).
    pub name: String,
}

/// A one-time enrolment token. It is shown only once.
#[derive(Serialize, ToSchema)]
pub struct EnrollmentToken {
    /// The token (`ude_…`), single use.
    pub token: String,
    /// Expiry (Unix ms).
    pub expires_at: i64,
    /// SHA-256 of the server certificate, to pin before enrolling.
    pub server_cert_sha256: Option<String>,
}

/// Creates a single-use enrolment token for a new sensor or gateway.
#[utoipa::path(post, path = "/v1/enrollment-tokens", tag = "sensors", request_body = EnrollmentTokenRequest,
    responses((status = 200, body = EnrollmentToken)))]
pub async fn create_enrollment_token(
    State(st): State<AppState>,
    Admin(user): Admin,
    Body(req): Body<EnrollmentTokenRequest>,
) -> ApiResult<Json<EnrollmentToken>> {
    let name = req.name.trim();
    if name.is_empty() || name.chars().count() > 100 {
        return Err(ApiError::bad_request("name must have 1 to 100 characters"));
    }
    let token = new_secret(ENROLL_TOKEN_PREFIX).map_err(ApiError::internal)?;
    let now = now_ms();
    let expires_at =
        now + i64::try_from(st.cfg.auth.enrollment_token_minutes * 60_000).unwrap_or(i64::MAX);
    sqlx::query(
        "INSERT INTO enrollment_tokens (token_hash, name, created_by, created_at, expires_at) VALUES (?, ?, ?, ?, ?)",
    )
    .bind(secret_hash(&token))
    .bind(name)
    .bind(&user.username)
    .bind(now)
    .bind(expires_at)
    .execute(&st.pool)
    .await?;
    audit(
        &st.pool,
        &user.username,
        "enrollment_token.created",
        name,
        json!({}),
    )
    .await?;
    Ok(Json(EnrollmentToken {
        token,
        expires_at,
        server_cert_sha256: st.server_cert_fingerprint.clone(),
    }))
}

/// New sensor status.
#[derive(Deserialize, ToSchema)]
#[serde(deny_unknown_fields)]
pub struct SensorStatus {
    /// `ok`, `quarantined` (batches refused) or `revoked` (credentials invalid, final).
    pub status: String,
    /// Reason (at most 500 characters).
    #[serde(default)]
    pub reason: String,
}

/// Quarantines, revokes or reactivates a sensor.
#[utoipa::path(post, path = "/v1/sensors/{id}/status", tag = "sensors", params(("id" = String, Path)),
    request_body = SensorStatus, responses((status = 200, body = super::Ok)))]
pub async fn set_sensor_status(
    State(st): State<AppState>,
    Admin(user): Admin,
    Path(id): Path<String>,
    Body(req): Body<SensorStatus>,
) -> ApiResult<Json<super::Ok>> {
    check_status(&req.status, &["ok", "quarantined", "revoked"])?;
    if req.reason.chars().count() > 500 {
        return Err(ApiError::bad_request("reason is too long"));
    }
    let id = Uuid7::parse(&id, "sensor")
        .map_err(|_| ApiError::bad_request("invalid sensor id"))?
        .to_string();
    // Revocation is final: a revoked sensor must enrol again under a new id.
    let r = sqlx::query(
        "UPDATE sensors SET status = ?, status_reason = ? WHERE id = ? AND status <> 'revoked'",
    )
    .bind(&req.status)
    .bind(&req.reason)
    .bind(&id)
    .execute(&st.pool)
    .await?;
    if r.rows_affected() == 0 {
        return Err(ApiError::not_found());
    }
    audit(
        &st.pool,
        &user.username,
        "sensor.status",
        &id,
        json!({"status": req.status}),
    )
    .await?;
    Ok(super::Ok::json())
}
