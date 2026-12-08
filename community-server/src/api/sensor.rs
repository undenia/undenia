// SPDX-License-Identifier: Apache-2.0

//! Endpoints used by sensors and gateways: enrolment, HTTP ingestion,
//! chain state and approval requests.

use axum::body::Bytes;
use axum::extract::{Path, State};
use axum::http::header::CONTENT_TYPE;
use axum::http::{HeaderMap, StatusCode};
use axum::{Extension, Json};
use prost::Message;
use serde::{Deserialize, Serialize};
use serde_json::{json, Map, Value};
use undenia_format::{Checkpoint, Hash256, PublicKey, Uuid7};
use utoipa::ToSchema;

use super::work::{fetch_approval, Approval};
use super::Body;
use crate::auth::{SensorAuth, ENROLL_TOKEN_PREFIX, SENSOR_TOKEN_PREFIX};
use crate::db::audit;
use crate::error::{ApiError, ApiResult};
use crate::ingest::{split_ndjson, IngestError};
use crate::state::{AppState, ClientAddr};
use crate::util::{new_secret, now_ms, secret_hash, truncate};

/// Enrolment of a sensor or gateway.
#[derive(Deserialize, ToSchema)]
#[serde(deny_unknown_fields)]
pub struct EnrollRequest {
    /// Single-use enrolment token (`ude_…`).
    pub token: String,
    /// The sensor's UUID v7, as written in its events.
    pub sensor_id: String,
    /// Display name (at most 100 characters).
    #[serde(default)]
    pub name: String,
    /// The sensor's Ed25519 public key (base64url), which signs checkpoints.
    pub public_key: String,
    /// Optional PEM certificate request for an mTLS client certificate.
    pub csr_pem: Option<String>,
    /// Optional signed checkpoint (canonical JSON) when the sensor already
    /// recorded events before enrolling: ingestion then starts right after it.
    pub checkpoint: Option<String>,
}

/// Credentials for a newly enrolled sensor. Shown only once.
#[derive(Serialize, ToSchema)]
pub struct EnrollResponse {
    /// The sensor id.
    pub sensor_id: String,
    /// Bearer token for ingestion (`uds_…`).
    pub ingest_token: String,
    /// Next seq the server expects.
    pub next_seq: u64,
    /// Client certificate (PEM), when a CSR was sent and mTLS is enabled.
    pub client_cert_pem: Option<String>,
    /// CA that issued it (PEM).
    pub client_ca_pem: Option<String>,
}

/// Enrols a sensor with a single-use token.
#[utoipa::path(post, path = "/v1/enroll", tag = "sensors", security(()), request_body = EnrollRequest,
    responses((status = 200, body = EnrollResponse), (status = 403, body = crate::error::ErrorBody),
              (status = 409, body = crate::error::ErrorBody)))]
pub async fn enroll(
    State(st): State<AppState>,
    addr: Option<Extension<ClientAddr>>,
    Body(req): Body<EnrollRequest>,
) -> ApiResult<Json<EnrollResponse>> {
    let ip_key = vec![format!(
        "enroll:{}",
        addr.map(|a| a.0 .0.to_string()).unwrap_or_default()
    )];
    if st.limiter.blocked(&ip_key) {
        return Err(ApiError::too_many());
    }
    if !req.token.starts_with(ENROLL_TOKEN_PREFIX) || req.token.len() > 128 {
        st.limiter.failure(&ip_key);
        return Err(ApiError::new(
            StatusCode::FORBIDDEN,
            "invalid_enrollment_token",
            "invalid or expired enrolment token",
        ));
    }
    let sensor = Uuid7::parse(&req.sensor_id, "sensor_id")
        .map_err(|_| ApiError::bad_request("sensor_id must be a UUID v7"))?;
    let key = PublicKey::from_b64(&req.public_key)
        .ok()
        .filter(|k| k.to_verifying_key().is_ok())
        .ok_or_else(|| {
            ApiError::bad_request("public_key must be a base64url Ed25519 public key")
        })?;
    let name = req.name.trim();
    if name.chars().count() > 100 {
        return Err(ApiError::bad_request("name is too long"));
    }
    let (next_seq, head, anchor) = match &req.checkpoint {
        None => (0u64, Hash256::ZERO, None),
        Some(text) => {
            let cp = Checkpoint::parse(text.as_bytes())
                .map_err(|e| ApiError::bad_request(format!("invalid checkpoint: {e}")))?;
            if cp.sensor != sensor || cp.key != key || cp.verify_signature().is_err() {
                return Err(ApiError::bad_request(
                    "checkpoint must be for this sensor and signed by public_key",
                ));
            }
            (cp.seq + 1, cp.head, Some(cp))
        }
    };
    let (cert_pem, cert_fp) = match (&req.csr_pem, &st.sensor_ca) {
        (Some(csr), Some(ca)) => {
            let (pem, fp) = ca
                .issue(csr, &sensor.to_string())
                .map_err(|e| ApiError::bad_request(format!("invalid certificate request: {e}")))?;
            (Some(pem), Some(fp))
        }
        (Some(_), None) => return Err(ApiError::bad_request("mTLS is disabled on this server")),
        _ => (None, None),
    };
    let ingest_token = new_secret(SENSOR_TOKEN_PREFIX).map_err(ApiError::internal)?;
    let sid = sensor.to_string();
    let now = now_ms();

    let _guard = st.ingestor.write_lock().lock().await;
    let mut conn = st.pool.acquire().await?;
    sqlx::query("BEGIN IMMEDIATE").execute(&mut *conn).await?;
    let result: Result<(), ApiError> = async {
        let used = sqlx::query(
            "UPDATE enrollment_tokens SET used_at = ?, used_by = ? WHERE token_hash = ? AND used_at IS NULL AND expires_at > ?",
        )
        .bind(now)
        .bind(&sid)
        .bind(secret_hash(&req.token))
        .bind(now)
        .execute(&mut *conn)
        .await?;
        if used.rows_affected() != 1 {
            return Err(ApiError::new(StatusCode::FORBIDDEN, "invalid_enrollment_token", "invalid or expired enrolment token"));
        }
        let exists: Option<(String,)> = sqlx::query_as("SELECT id FROM sensors WHERE id = ?")
            .bind(&sid)
            .fetch_optional(&mut *conn)
            .await?;
        if exists.is_some() {
            return Err(ApiError::conflict("this sensor id is already enrolled"));
        }
        sqlx::query(
            "INSERT INTO sensors (id, name, enrolled_at, current_key, next_seq, head, last_cp_seq, last_cp_head, token_hash, cert_fingerprint) \
             VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        )
        .bind(&sid)
        .bind(name)
        .bind(now)
        .bind(key.to_b64())
        .bind(i64::try_from(next_seq).unwrap_or(i64::MAX))
        .bind(head.to_b64())
        .bind(anchor.as_ref().map(|c| i64::try_from(c.seq).unwrap_or(i64::MAX)))
        .bind(anchor.as_ref().map(|c| c.head.to_b64()))
        .bind(secret_hash(&ingest_token))
        .bind(&cert_fp)
        .execute(&mut *conn)
        .await?;
        sqlx::query("INSERT INTO sensor_keys (sensor, key, from_seq, added_at) VALUES (?, ?, ?, ?)")
            .bind(&sid)
            .bind(key.to_b64())
            .bind(i64::try_from(next_seq.saturating_sub(1)).unwrap_or(0))
            .bind(now)
            .execute(&mut *conn)
            .await?;
        if let Some(cp) = &anchor {
            sqlx::query(
                "INSERT INTO checkpoints (sensor, seq, head, time, key, jcs, received_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
            )
            .bind(&sid)
            .bind(i64::try_from(cp.seq).unwrap_or(i64::MAX))
            .bind(cp.head.to_b64())
            .bind(cp.time.to_string())
            .bind(cp.key.to_b64())
            .bind(cp.to_jcs())
            .bind(now)
            .execute(&mut *conn)
            .await?;
        }
        Ok(())
    }
    .await;
    match result {
        Ok(()) => {
            sqlx::query("COMMIT").execute(&mut *conn).await?;
        }
        Err(e) => {
            let _ = sqlx::query("ROLLBACK").execute(&mut *conn).await;
            if e.status() == StatusCode::FORBIDDEN {
                st.limiter.failure(&ip_key);
            }
            return Err(e);
        }
    }
    drop(conn);
    audit(
        &st.pool,
        &format!("sensor:{sid}"),
        "sensor.enrolled",
        &sid,
        json!({"name": name, "mtls": cert_fp.is_some()}),
    )
    .await?;
    Ok(Json(EnrollResponse {
        sensor_id: sid,
        ingest_token,
        next_seq,
        client_cert_pem: cert_pem,
        client_ca_pem: st
            .sensor_ca
            .as_ref()
            .filter(|_| req.csr_pem.is_some())
            .map(|ca| ca.pem.clone()),
    }))
}

/// Result of an ingested batch.
#[derive(Serialize, ToSchema)]
pub struct IngestResponse {
    /// Highest seq durably stored for the sensor.
    pub stored_seq: Option<u64>,
    /// New events stored.
    pub stored_events: u64,
    /// Identical retransmissions ignored.
    pub duplicates: u64,
    /// New checkpoints stored.
    pub stored_checkpoints: u64,
}

/// Receives one batch over HTTP: `application/x-ndjson` (events and
/// checkpoints, one canonical JSON object per line) or
/// `application/x-protobuf` (`undenia.v1.Batch`).
#[utoipa::path(post, path = "/v1/ingest", tag = "sensors", security(("sensor_token" = [])),
    request_body(content = String, content_type = "application/x-ndjson"),
    responses((status = 200, body = IngestResponse), (status = 409, body = crate::error::ErrorBody),
              (status = 422, body = crate::error::ErrorBody)))]
pub async fn ingest(
    State(st): State<AppState>,
    SensorAuth(sensor): SensorAuth,
    headers: HeaderMap,
    body: Bytes,
) -> ApiResult<Json<IngestResponse>> {
    let ctype = headers
        .get(CONTENT_TYPE)
        .and_then(|v| v.to_str().ok())
        .unwrap_or("")
        .split(';')
        .next()
        .unwrap_or("")
        .trim()
        .to_ascii_lowercase();
    let (events, cps) = match ctype.as_str() {
        "application/x-ndjson" | "application/jsonl" => split_ndjson(&body)?,
        "application/x-protobuf" | "application/protobuf" => {
            let b = crate::grpc::pb::Batch::decode(body)
                .map_err(|_| IngestError::Malformed("invalid protobuf batch".into()))?;
            if b.sensor != sensor.to_string() {
                return Err(ApiError::forbidden("batch is for another sensor"));
            }
            (
                b.events.into_iter().map(|e| e.event_jcs).collect(),
                b.checkpoints
                    .into_iter()
                    .map(|c| c.checkpoint_jcs)
                    .collect(),
            )
        }
        _ => {
            return Err(ApiError::new(
                StatusCode::UNSUPPORTED_MEDIA_TYPE,
                "unsupported_media_type",
                "use application/x-ndjson or application/x-protobuf",
            ))
        }
    };
    let o = st.ingestor.ingest(sensor, &events, &cps).await?;
    Ok(Json(IngestResponse {
        stored_seq: o.stored_seq,
        stored_events: o.stored_events,
        duplicates: o.duplicates,
        stored_checkpoints: o.stored_checkpoints,
    }))
}

/// What the server holds for the calling sensor.
#[derive(Serialize, ToSchema)]
pub struct ChainState {
    /// Sensor id.
    pub sensor_id: String,
    /// Next seq expected.
    pub next_seq: i64,
    /// Entry hash of the last stored event (zero bytes if none).
    pub head: String,
    /// Last verified checkpoint.
    pub last_checkpoint_seq: Option<i64>,
    /// `ok` or `quarantined`.
    pub status: String,
}

/// Returns the stored chain head, so a sensor can resume after a restart.
#[utoipa::path(get, path = "/v1/sensor/state", tag = "sensors", security(("sensor_token" = [])),
    responses((status = 200, body = ChainState)))]
pub async fn state(
    State(st): State<AppState>,
    SensorAuth(sensor): SensorAuth,
) -> ApiResult<Json<ChainState>> {
    let sid = sensor.to_string();
    let (next_seq, head, cp, status): (i64, String, Option<i64>, String) =
        sqlx::query_as("SELECT next_seq, head, last_cp_seq, status FROM sensors WHERE id = ?")
            .bind(&sid)
            .fetch_one(&st.pool)
            .await?;
    Ok(Json(ChainState {
        sensor_id: sid,
        next_seq,
        head,
        last_checkpoint_seq: cp,
        status,
    }))
}

/// A gateway asks for a human decision.
#[derive(Deserialize, ToSchema)]
#[serde(deny_unknown_fields)]
pub struct ApprovalRequest {
    /// Unique request id (also used in the `approval.*` events), 1 to 128 characters.
    pub request_id: String,
    /// What the agent wants to do (at most 2000 characters).
    pub action: String,
    /// Agent id.
    pub agent_id: String,
    /// Extra details shown to the approver (at most 8 KiB of JSON).
    #[serde(default)]
    #[schema(value_type = Object)]
    pub details: Map<String, Value>,
}

/// Registers a pending approval. The gateway must also record the request
/// in its chain as `approval.requested` with the same `request_id`.
#[utoipa::path(post, path = "/v1/sensor/approvals", tag = "approvals", security(("sensor_token" = [])),
    request_body = ApprovalRequest, responses((status = 200, body = Approval)))]
pub async fn register_approval(
    State(st): State<AppState>,
    SensorAuth(sensor): SensorAuth,
    Body(req): Body<ApprovalRequest>,
) -> ApiResult<Json<Approval>> {
    let id_ok = (1..=128).contains(&req.request_id.len())
        && req
            .request_id
            .bytes()
            .all(|b| b.is_ascii_alphanumeric() || b"-_.:".contains(&b));
    if !id_ok {
        return Err(ApiError::bad_request(
            "request_id must be 1 to 128 of A-Z a-z 0-9 - _ . :",
        ));
    }
    if req.action.chars().count() > 2000 || req.agent_id.len() > 256 {
        return Err(ApiError::bad_request("action or agent_id is too long"));
    }
    let details = Value::Object(req.details).to_string();
    if details.len() > 8 << 10 {
        return Err(ApiError::bad_request("details are too large"));
    }
    let now = now_ms();
    let timeout = i64::try_from(st.cfg.approvals.timeout_minutes * 60_000).unwrap_or(i64::MAX);
    sqlx::query(
        "INSERT INTO approvals (request_id, sensor, action, agent_id, details, requested_at, expires_at) \
         VALUES (?, ?, ?, ?, ?, ?, ?) ON CONFLICT (request_id) DO NOTHING",
    )
    .bind(&req.request_id)
    .bind(sensor.to_string())
    .bind(&req.action)
    .bind(truncate(&req.agent_id, 256))
    .bind(details)
    .bind(now)
    .bind(now + timeout)
    .execute(&st.pool)
    .await?;
    let a = fetch_approval(&st, &req.request_id)
        .await?
        .ok_or_else(ApiError::not_found)?;
    if a.sensor != sensor.to_string() {
        return Err(ApiError::conflict("request_id is already used"));
    }
    Ok(Json(a))
}

/// Returns an approval of the calling gateway (poll until it is decided).
#[utoipa::path(get, path = "/v1/sensor/approvals/{id}", tag = "approvals", security(("sensor_token" = [])),
    params(("id" = String, Path)), responses((status = 200, body = Approval)))]
pub async fn get_approval(
    State(st): State<AppState>,
    SensorAuth(sensor): SensorAuth,
    Path(id): Path<String>,
) -> ApiResult<Json<Approval>> {
    crate::tasks::expire_approvals(&st.pool).await?;
    match fetch_approval(&st, &id).await? {
        Some(a) if a.sensor == sensor.to_string() => Ok(Json(a)),
        _ => Err(ApiError::not_found()),
    }
}
