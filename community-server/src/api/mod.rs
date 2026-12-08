// SPDX-License-Identifier: Apache-2.0

//! REST API, version 1. The OpenAPI description is served at
//! `/v1/openapi.json` and generated from these handlers.

pub mod admin;
pub mod auth;
pub mod data;
pub mod sensor;
pub mod work;

use axum::extract::{DefaultBodyLimit, FromRequest, Request};
use axum::routing::{delete, get, post};
use axum::{Json, Router};
use serde::de::DeserializeOwned;
use serde::Serialize;
use utoipa::openapi::security::{ApiKey, ApiKeyValue, HttpAuthScheme, HttpBuilder, SecurityScheme};
use utoipa::{Modify, OpenApi, ToSchema};

use crate::error::ApiError;
use crate::state::AppState;

/// A JSON request body; malformed bodies become a JSON `invalid_request`
/// error. Requires `Content-Type: application/json`, which a cross-site
/// form cannot send.
pub struct Body<T>(pub T);

impl<T: DeserializeOwned, S: Send + Sync> FromRequest<S> for Body<T> {
    type Rejection = ApiError;

    async fn from_request(req: Request, state: &S) -> Result<Self, ApiError> {
        match Json::<T>::from_request(req, state).await {
            Ok(Json(v)) => Ok(Body(v)),
            Err(rej) => Err(ApiError::new(
                rej.status(),
                "invalid_request",
                crate::util::truncate(&rej.body_text(), 300).to_string(),
            )),
        }
    }
}

/// `{"ok": true}`.
#[derive(Serialize, ToSchema)]
pub struct Ok {
    /// Always true.
    pub ok: bool,
}

impl Ok {
    /// The value.
    pub fn json() -> Json<Ok> {
        Json(Ok { ok: true })
    }
}

/// Server health.
#[derive(Serialize, ToSchema)]
pub struct Health {
    /// `ok` when the database answers.
    pub status: &'static str,
}

/// Liveness and database check.
#[utoipa::path(get, path = "/v1/health", tag = "system",
    responses((status = 200, body = Health), (status = 503, body = crate::error::ErrorBody)))]
pub async fn health(
    axum::extract::State(st): axum::extract::State<AppState>,
) -> Result<Json<Health>, ApiError> {
    sqlx::query("SELECT 1")
        .execute(&st.pool)
        .await
        .map_err(|_| {
            ApiError::new(
                axum::http::StatusCode::SERVICE_UNAVAILABLE,
                "unavailable",
                "database unavailable",
            )
        })?;
    Ok(Json(Health { status: "ok" }))
}

/// Liveness probe for orchestrators: the process answers.
pub async fn healthz() -> &'static str {
    "ok"
}

/// Readiness probe for orchestrators: the database answers.
pub async fn readyz(
    axum::extract::State(st): axum::extract::State<AppState>,
) -> (axum::http::StatusCode, &'static str) {
    match sqlx::query("SELECT 1").execute(&st.pool).await {
        Ok(_) => (axum::http::StatusCode::OK, "ready"),
        Err(_) => (
            axum::http::StatusCode::SERVICE_UNAVAILABLE,
            "database unavailable",
        ),
    }
}

struct Security;

impl Modify for Security {
    fn modify(&self, openapi: &mut utoipa::openapi::OpenApi) {
        let components = openapi.components.get_or_insert_with(Default::default);
        components.add_security_scheme(
            "session",
            SecurityScheme::ApiKey(ApiKey::Cookie(ApiKeyValue::with_description(
                crate::auth::SESSION_COOKIE,
                "Session cookie from /v1/auth/login. State-changing requests also need the X-CSRF-Token header.",
            ))),
        );
        components.add_security_scheme(
            "api_token",
            SecurityScheme::Http(
                HttpBuilder::new()
                    .scheme(HttpAuthScheme::Bearer)
                    .description(Some("API token (udn_…) created in the settings"))
                    .build(),
            ),
        );
        components.add_security_scheme(
            "sensor_token",
            SecurityScheme::Http(
                HttpBuilder::new()
                    .scheme(HttpAuthScheme::Bearer)
                    .description(Some("Sensor token (uds_…) returned at enrolment"))
                    .build(),
            ),
        );
    }
}

/// The OpenAPI description of the API.
#[derive(OpenApi)]
#[openapi(
    info(title = "Undenia Community server API", version = "1",
        description = "Self-hosted ingestion, verification and detection for Undenia evidence (Evidence Format v1).",
        license(name = "Apache-2.0", identifier = "Apache-2.0")),
    modifiers(&Security),
    security(("session" = []), ("api_token" = [])),
    paths(
        health,
        auth::setup_status, auth::setup, auth::login, auth::session, auth::logout, auth::change_password,
        data::list_sensors, data::list_agents, data::list_events, data::get_event, data::verify,
        data::export, data::export_keys, data::export_anchors, data::list_rules, data::settings,
        work::list_alerts, work::update_alert, work::list_approvals, work::decide_approval,
        work::create_enrollment_token, work::set_sensor_status,
        sensor::enroll, sensor::ingest, sensor::state, sensor::register_approval, sensor::get_approval,
        admin::list_users, admin::create_user, admin::update_user, admin::list_tokens,
        admin::create_token, admin::revoke_token, admin::audit_log,
    ),
    tags(
        (name = "system"), (name = "auth"), (name = "evidence"), (name = "alerts"),
        (name = "approvals"), (name = "sensors"), (name = "admin"),
    )
)]
pub struct ApiDoc;

async fn openapi() -> Json<utoipa::openapi::OpenApi> {
    Json(ApiDoc::openapi())
}

/// The `/v1` routes.
pub fn router(state: &AppState) -> Router<AppState> {
    let api_limit = state.cfg.http.max_api_body_bytes;
    let ingest_limit = state.cfg.http.max_ingest_body_bytes;
    let ingest = Router::new()
        .route("/v1/ingest", post(sensor::ingest))
        .layer(DefaultBodyLimit::max(ingest_limit));
    Router::new()
        .route("/healthz", get(healthz))
        .route("/readyz", get(readyz))
        .route("/v1/health", get(health))
        .route("/v1/openapi.json", get(openapi))
        .route("/v1/setup", get(auth::setup_status).post(auth::setup))
        .route("/v1/auth/login", post(auth::login))
        .route("/v1/auth/session", get(auth::session))
        .route("/v1/auth/logout", post(auth::logout))
        .route("/v1/me/password", post(auth::change_password))
        .route("/v1/sensors", get(data::list_sensors))
        .route("/v1/sensors/{id}/status", post(work::set_sensor_status))
        .route("/v1/enrollment-tokens", post(work::create_enrollment_token))
        .route("/v1/agents", get(data::list_agents))
        .route("/v1/events", get(data::list_events))
        .route("/v1/events/{sensor}/{seq}", get(data::get_event))
        .route("/v1/verify", post(data::verify))
        .route("/v1/export", get(data::export))
        .route("/v1/export/keys", get(data::export_keys))
        .route("/v1/export/anchors", get(data::export_anchors))
        .route("/v1/rules", get(data::list_rules))
        .route("/v1/settings", get(data::settings))
        .route("/v1/alerts", get(work::list_alerts))
        .route("/v1/alerts/{id}", post(work::update_alert))
        .route("/v1/approvals", get(work::list_approvals))
        .route("/v1/approvals/{id}/decision", post(work::decide_approval))
        .route("/v1/enroll", post(sensor::enroll))
        .route("/v1/sensor/state", get(sensor::state))
        .route("/v1/sensor/approvals", post(sensor::register_approval))
        .route("/v1/sensor/approvals/{id}", get(sensor::get_approval))
        .route("/v1/users", get(admin::list_users).post(admin::create_user))
        .route("/v1/users/{id}", post(admin::update_user))
        .route(
            "/v1/tokens",
            get(admin::list_tokens).post(admin::create_token),
        )
        .route("/v1/tokens/{id}", delete(admin::revoke_token))
        .route("/v1/audit", get(admin::audit_log))
        .layer(DefaultBodyLimit::max(api_limit))
        .merge(ingest)
}
