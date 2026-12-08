// SPDX-License-Identifier: Apache-2.0

//! First-run setup, login, session and logout.

use axum::extract::State;
use axum::http::header::SET_COOKIE;
use axum::http::{HeaderMap, StatusCode};
use axum::response::{IntoResponse, Response};
use axum::{Extension, Json};
use serde::{Deserialize, Serialize};
use serde_json::json;
use utoipa::ToSchema;

use super::Body;
use crate::auth::{
    check_password_policy, check_username, dummy_hash, hash_password, session_clear_cookie,
    session_cookie, session_set_cookie, verify_password, Role, User, Via,
};
use crate::db::audit;
use crate::error::{ApiError, ApiResult};
use crate::state::{AppState, ClientAddr};
use crate::util::{ct_eq, new_secret, now_ms, secret_hash};

/// Whether the first administrator still has to be created.
#[derive(Serialize, ToSchema)]
pub struct SetupStatus {
    /// True until an account exists.
    pub required: bool,
}

async fn user_count(st: &AppState) -> Result<i64, ApiError> {
    let (n,): (i64,) = sqlx::query_as("SELECT COUNT(*) FROM users")
        .fetch_one(&st.pool)
        .await?;
    Ok(n)
}

/// Tells whether first-run setup is needed.
#[utoipa::path(get, path = "/v1/setup", tag = "auth", security(()),
    responses((status = 200, body = SetupStatus)))]
pub async fn setup_status(State(st): State<AppState>) -> ApiResult<Json<SetupStatus>> {
    Ok(Json(SetupStatus {
        required: user_count(&st).await? == 0,
    }))
}

/// First administrator.
#[derive(Deserialize, ToSchema)]
#[serde(deny_unknown_fields)]
pub struct SetupRequest {
    /// Content of the `setup-token` file in the data directory.
    pub token: String,
    /// Username of the first administrator.
    pub username: String,
    /// Password (at least 12 characters).
    pub password: String,
}

/// Creates the first administrator, once, with the setup token written in
/// the data directory at first start.
#[utoipa::path(post, path = "/v1/setup", tag = "auth", security(()), request_body = SetupRequest,
    responses((status = 200, body = super::Ok), (status = 403, body = crate::error::ErrorBody),
              (status = 409, body = crate::error::ErrorBody)))]
pub async fn setup(
    State(st): State<AppState>,
    addr: Option<Extension<ClientAddr>>,
    Body(req): Body<SetupRequest>,
) -> ApiResult<Json<super::Ok>> {
    let ip_key = vec![format!(
        "setup:{}",
        addr.map(|a| a.0 .0.to_string()).unwrap_or_default()
    )];
    if st.limiter.blocked(&ip_key) {
        return Err(ApiError::too_many());
    }
    if user_count(&st).await? > 0 {
        return Err(ApiError::conflict("setup is already done"));
    }
    let expected = tokio::fs::read_to_string(&st.setup_token_path)
        .await
        .map_err(|_| ApiError::forbidden("no setup token: restart the server to create one"))?;
    if !ct_eq(expected.trim().as_bytes(), req.token.trim().as_bytes()) {
        st.limiter.failure(&ip_key);
        return Err(ApiError::new(
            StatusCode::FORBIDDEN,
            "invalid_setup_token",
            "invalid setup token",
        ));
    }
    check_username(&req.username)?;
    check_password_policy(&req.password)?;
    let pw = req.password.clone();
    let hash = tokio::task::spawn_blocking(move || hash_password(&pw))
        .await
        .map_err(ApiError::internal)??;
    let r = sqlx::query(
        "INSERT INTO users (username, password_hash, role, created_at) \
         SELECT ?, ?, 'admin', ? WHERE NOT EXISTS (SELECT 1 FROM users)",
    )
    .bind(&req.username)
    .bind(hash)
    .bind(now_ms())
    .execute(&st.pool)
    .await?;
    if r.rows_affected() != 1 {
        return Err(ApiError::conflict("setup is already done"));
    }
    let _ = tokio::fs::remove_file(&st.setup_token_path).await;
    audit(
        &st.pool,
        &req.username,
        "setup.admin_created",
        &req.username,
        json!({}),
    )
    .await?;
    Ok(super::Ok::json())
}

/// Credentials.
#[derive(Deserialize, ToSchema)]
#[serde(deny_unknown_fields)]
pub struct LoginRequest {
    /// Username.
    pub username: String,
    /// Password.
    pub password: String,
}

/// The signed-in user.
#[derive(Serialize, ToSchema)]
pub struct Me {
    /// Database id.
    pub id: i64,
    /// Username.
    pub username: String,
    /// Role.
    pub role: Role,
}

/// A session.
#[derive(Serialize, ToSchema)]
pub struct SessionInfo {
    /// The user.
    pub user: Me,
    /// Send it in `X-CSRF-Token` with every state-changing request.
    pub csrf_token: String,
}

/// Signs in with a username and password; sets the session cookie.
#[utoipa::path(post, path = "/v1/auth/login", tag = "auth", security(()), request_body = LoginRequest,
    responses((status = 200, body = SessionInfo), (status = 401, body = crate::error::ErrorBody),
              (status = 429, body = crate::error::ErrorBody)))]
pub async fn login(
    State(st): State<AppState>,
    addr: Option<Extension<ClientAddr>>,
    headers: HeaderMap,
    Body(req): Body<LoginRequest>,
) -> ApiResult<Response> {
    let ukey = format!("u:{}", req.username.to_lowercase());
    let ikey = format!(
        "ip:{}",
        addr.map(|a| a.0 .0.to_string()).unwrap_or_default()
    );
    let keys = [ukey.clone(), ikey];
    if st.limiter.blocked(&keys) {
        return Err(ApiError::too_many());
    }
    let row: Option<(i64, String, String, String, i64)> = if req.username.len() <= 64 {
        sqlx::query_as(
            "SELECT id, username, password_hash, role, disabled FROM users WHERE username = ?",
        )
        .bind(&req.username)
        .fetch_optional(&st.pool)
        .await?
    } else {
        None
    };
    let stored = row
        .as_ref()
        .map_or_else(|| dummy_hash().to_string(), |r| r.2.clone());
    let pw = req.password.clone();
    let valid = tokio::task::spawn_blocking(move || verify_password(&stored, &pw))
        .await
        .map_err(ApiError::internal)?;
    let user = match row {
        Some((id, username, _, role, 0)) if valid => (id, username, role),
        _ => {
            st.limiter.failure(&keys);
            audit(
                &st.pool,
                crate::util::truncate(&req.username, 64),
                "login.failed",
                "",
                json!({}),
            )
            .await?;
            return Err(ApiError::new(
                StatusCode::UNAUTHORIZED,
                "invalid_credentials",
                "invalid username or password",
            ));
        }
    };
    st.limiter.success(&[ukey]);
    let (id, username, role) = user;
    let role = Role::parse(&role).ok_or_else(ApiError::unauthorized)?;

    // A new session id at every login (no session fixation).
    if let Some(old) = session_cookie(&headers) {
        sqlx::query("DELETE FROM sessions WHERE id_hash = ?")
            .bind(secret_hash(&old))
            .execute(&st.pool)
            .await?;
    }
    let cookie = new_secret("").map_err(ApiError::internal)?;
    let csrf = new_secret("").map_err(ApiError::internal)?;
    let now = now_ms();
    let max_secs = st.cfg.auth.session_max_hours * 3600;
    sqlx::query(
        "INSERT INTO sessions (id_hash, user_id, csrf, created_at, last_seen, expires_at) VALUES (?, ?, ?, ?, ?, ?)",
    )
    .bind(secret_hash(&cookie))
    .bind(id)
    .bind(&csrf)
    .bind(now)
    .bind(now)
    .bind(now + i64::try_from(max_secs * 1000).unwrap_or(i64::MAX))
    .execute(&st.pool)
    .await?;
    audit(&st.pool, &username, "login.ok", "", json!({})).await?;
    let body = SessionInfo {
        user: Me { id, username, role },
        csrf_token: csrf,
    };
    Ok((
        [(SET_COOKIE, session_set_cookie(&cookie, max_secs))],
        Json(body),
    )
        .into_response())
}

/// The current session, with its CSRF token.
#[utoipa::path(get, path = "/v1/auth/session", tag = "auth",
    responses((status = 200, body = SessionInfo), (status = 401, body = crate::error::ErrorBody)))]
pub async fn session(user: User) -> ApiResult<Json<SessionInfo>> {
    let Via::Session { csrf, .. } = user.via else {
        return Err(ApiError::bad_request("not a session"));
    };
    Ok(Json(SessionInfo {
        user: Me {
            id: user.id,
            username: user.username,
            role: user.role,
        },
        csrf_token: csrf,
    }))
}

/// Ends the session.
#[utoipa::path(post, path = "/v1/auth/logout", tag = "auth",
    responses((status = 200, body = super::Ok)))]
pub async fn logout(State(st): State<AppState>, user: User) -> ApiResult<Response> {
    if let Via::Session { id_hash, .. } = &user.via {
        sqlx::query("DELETE FROM sessions WHERE id_hash = ?")
            .bind(id_hash)
            .execute(&st.pool)
            .await?;
    }
    audit(&st.pool, &user.username, "logout", "", json!({})).await?;
    Ok(([(SET_COOKIE, session_clear_cookie())], super::Ok::json()).into_response())
}

/// Password change.
#[derive(Deserialize, ToSchema)]
#[serde(deny_unknown_fields)]
pub struct PasswordChange {
    /// Current password.
    pub current_password: String,
    /// New password (at least 12 characters).
    pub new_password: String,
}

/// Changes the caller's password and ends their other sessions.
#[utoipa::path(post, path = "/v1/me/password", tag = "auth", request_body = PasswordChange,
    responses((status = 200, body = super::Ok), (status = 403, body = crate::error::ErrorBody)))]
pub async fn change_password(
    State(st): State<AppState>,
    user: User,
    Body(req): Body<PasswordChange>,
) -> ApiResult<Json<super::Ok>> {
    check_password_policy(&req.new_password)?;
    let keys = [format!("u:{}", user.username.to_lowercase())];
    if st.limiter.blocked(&keys) {
        return Err(ApiError::too_many());
    }
    let (stored,): (String,) = sqlx::query_as("SELECT password_hash FROM users WHERE id = ?")
        .bind(user.id)
        .fetch_one(&st.pool)
        .await?;
    let cur = req.current_password.clone();
    let ok = tokio::task::spawn_blocking(move || verify_password(&stored, &cur))
        .await
        .map_err(ApiError::internal)?;
    if !ok {
        st.limiter.failure(&keys);
        return Err(ApiError::new(
            StatusCode::FORBIDDEN,
            "invalid_credentials",
            "current password is wrong",
        ));
    }
    let new = req.new_password.clone();
    let hash = tokio::task::spawn_blocking(move || hash_password(&new))
        .await
        .map_err(ApiError::internal)??;
    sqlx::query("UPDATE users SET password_hash = ? WHERE id = ?")
        .bind(hash)
        .bind(user.id)
        .execute(&st.pool)
        .await?;
    let keep: Vec<u8> = match &user.via {
        Via::Session { id_hash, .. } => id_hash.clone(),
        Via::Token => Vec::new(),
    };
    sqlx::query("DELETE FROM sessions WHERE user_id = ? AND id_hash <> ?")
        .bind(user.id)
        .bind(keep)
        .execute(&st.pool)
        .await?;
    audit(
        &st.pool,
        &user.username,
        "password.changed",
        &user.username,
        json!({}),
    )
    .await?;
    Ok(super::Ok::json())
}
