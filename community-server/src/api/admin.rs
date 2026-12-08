// SPDX-License-Identifier: Apache-2.0

//! Users, API tokens and the audit log.

use axum::extract::{Path, State};
use axum::Json;
use serde::{Deserialize, Serialize};
use serde_json::{json, Value};
use utoipa::ToSchema;

use super::Body;
use crate::auth::{
    check_password_policy, check_username, hash_password, Admin, Role, User, API_TOKEN_PREFIX,
};
use crate::db::audit;
use crate::error::{ApiError, ApiResult};
use crate::state::AppState;
use crate::util::{new_secret, now_ms, secret_hash};

/// A user account.
#[derive(Serialize, ToSchema)]
pub struct Account {
    /// Id.
    pub id: i64,
    /// Username.
    pub username: String,
    /// `admin` or `member`.
    pub role: String,
    /// Creation time (Unix ms).
    pub created_at: i64,
    /// Whether the account is disabled.
    pub disabled: bool,
}

/// Lists accounts.
#[utoipa::path(get, path = "/v1/users", tag = "admin", responses((status = 200, body = [Account])))]
pub async fn list_users(State(st): State<AppState>, _a: Admin) -> ApiResult<Json<Vec<Account>>> {
    let rows: Vec<(i64, String, String, i64, i64)> = sqlx::query_as(
        "SELECT id, username, role, created_at, disabled FROM users ORDER BY username",
    )
    .fetch_all(&st.pool)
    .await?;
    Ok(Json(
        rows.into_iter()
            .map(|(id, username, role, created_at, d)| Account {
                id,
                username,
                role,
                created_at,
                disabled: d != 0,
            })
            .collect(),
    ))
}

/// A new account.
#[derive(Deserialize, ToSchema)]
#[serde(deny_unknown_fields)]
pub struct NewUser {
    /// Username.
    pub username: String,
    /// Initial password (at least 12 characters).
    pub password: String,
    /// `admin` or `member`.
    pub role: String,
}

/// Creates an account.
#[utoipa::path(post, path = "/v1/users", tag = "admin", request_body = NewUser,
    responses((status = 200, body = super::Ok), (status = 409, body = crate::error::ErrorBody)))]
pub async fn create_user(
    State(st): State<AppState>,
    Admin(admin): Admin,
    Body(req): Body<NewUser>,
) -> ApiResult<Json<super::Ok>> {
    check_username(&req.username)?;
    check_password_policy(&req.password)?;
    let role = Role::parse(&req.role)
        .ok_or_else(|| ApiError::bad_request("role must be admin or member"))?;
    let pw = req.password.clone();
    let hash = tokio::task::spawn_blocking(move || hash_password(&pw))
        .await
        .map_err(ApiError::internal)??;
    let r = sqlx::query(
        "INSERT INTO users (username, password_hash, role, created_at) VALUES (?, ?, ?, ?) ON CONFLICT (username) DO NOTHING",
    )
    .bind(&req.username)
    .bind(hash)
    .bind(role.as_str())
    .bind(now_ms())
    .execute(&st.pool)
    .await?;
    if r.rows_affected() == 0 {
        return Err(ApiError::conflict("username already exists"));
    }
    audit(
        &st.pool,
        &admin.username,
        "user.created",
        &req.username,
        json!({"role": role.as_str()}),
    )
    .await?;
    Ok(super::Ok::json())
}

/// Account changes.
#[derive(Deserialize, ToSchema)]
#[serde(deny_unknown_fields)]
pub struct UserUpdate {
    /// Disable or enable the account (ends its sessions and tokens when disabled).
    pub disabled: Option<bool>,
    /// New role.
    pub role: Option<String>,
}

/// Disables, enables or changes the role of an account (not your own).
#[utoipa::path(post, path = "/v1/users/{id}", tag = "admin", params(("id" = i64, Path)),
    request_body = UserUpdate, responses((status = 200, body = super::Ok)))]
pub async fn update_user(
    State(st): State<AppState>,
    Admin(admin): Admin,
    Path(id): Path<i64>,
    Body(req): Body<UserUpdate>,
) -> ApiResult<Json<super::Ok>> {
    if id == admin.id {
        return Err(ApiError::bad_request(
            "you cannot change your own account here",
        ));
    }
    let role = req
        .role
        .as_deref()
        .map(|r| {
            Role::parse(r).ok_or_else(|| ApiError::bad_request("role must be admin or member"))
        })
        .transpose()?;
    let r = sqlx::query(
        "UPDATE users SET disabled = COALESCE(?, disabled), role = COALESCE(?, role) WHERE id = ?",
    )
    .bind(req.disabled.map(i64::from))
    .bind(role.map(Role::as_str))
    .bind(id)
    .execute(&st.pool)
    .await?;
    if r.rows_affected() == 0 {
        return Err(ApiError::not_found());
    }
    if req.disabled == Some(true) {
        sqlx::query("DELETE FROM sessions WHERE user_id = ?")
            .bind(id)
            .execute(&st.pool)
            .await?;
        sqlx::query(
            "UPDATE api_tokens SET revoked_at = ? WHERE user_id = ? AND revoked_at IS NULL",
        )
        .bind(now_ms())
        .bind(id)
        .execute(&st.pool)
        .await?;
    }
    audit(
        &st.pool,
        &admin.username,
        "user.updated",
        &id.to_string(),
        json!({"disabled": req.disabled, "role": role.map(Role::as_str)}),
    )
    .await?;
    Ok(super::Ok::json())
}

/// An API token (the secret itself is never shown again).
#[derive(Serialize, ToSchema)]
pub struct TokenInfo {
    /// Id.
    pub id: i64,
    /// Label.
    pub name: String,
    /// First characters, to recognize it.
    pub prefix: String,
    /// Creation (Unix ms).
    pub created_at: i64,
    /// Expiry (Unix ms).
    pub expires_at: i64,
    /// Last use (Unix ms).
    pub last_used_at: Option<i64>,
    /// Revocation (Unix ms).
    pub revoked_at: Option<i64>,
}

/// Lists the caller's API tokens.
#[utoipa::path(get, path = "/v1/tokens", tag = "admin", responses((status = 200, body = [TokenInfo])))]
pub async fn list_tokens(
    State(st): State<AppState>,
    user: User,
) -> ApiResult<Json<Vec<TokenInfo>>> {
    #[allow(clippy::type_complexity)]
    let rows: Vec<(i64, String, String, i64, i64, Option<i64>, Option<i64>)> = sqlx::query_as(
        "SELECT id, name, prefix, created_at, expires_at, last_used_at, revoked_at FROM api_tokens \
         WHERE user_id = ? ORDER BY id DESC",
    )
    .bind(user.id)
    .fetch_all(&st.pool)
    .await?;
    Ok(Json(
        rows.into_iter()
            .map(|r| TokenInfo {
                id: r.0,
                name: r.1,
                prefix: r.2,
                created_at: r.3,
                expires_at: r.4,
                last_used_at: r.5,
                revoked_at: r.6,
            })
            .collect(),
    ))
}

/// A new API token.
#[derive(Deserialize, ToSchema)]
#[serde(deny_unknown_fields)]
pub struct NewToken {
    /// Label (1 to 100 characters).
    pub name: String,
    /// Lifetime in days, within the configured maximum.
    pub expires_in_days: u64,
}

/// The created token, shown once.
#[derive(Serialize, ToSchema)]
pub struct CreatedToken {
    /// Id.
    pub id: i64,
    /// The secret (`udn_…`). Store it now: it cannot be shown again.
    pub token: String,
    /// Expiry (Unix ms).
    pub expires_at: i64,
}

/// Creates an API token for the caller, with the caller's role.
#[utoipa::path(post, path = "/v1/tokens", tag = "admin", request_body = NewToken,
    responses((status = 200, body = CreatedToken)))]
pub async fn create_token(
    State(st): State<AppState>,
    user: User,
    Body(req): Body<NewToken>,
) -> ApiResult<Json<CreatedToken>> {
    let name = req.name.trim();
    if name.is_empty() || name.chars().count() > 100 {
        return Err(ApiError::bad_request("name must have 1 to 100 characters"));
    }
    if req.expires_in_days == 0 || req.expires_in_days > st.cfg.auth.api_token_max_days {
        return Err(ApiError::bad_request(format!(
            "expires_in_days must be between 1 and {}",
            st.cfg.auth.api_token_max_days
        )));
    }
    let token = new_secret(API_TOKEN_PREFIX).map_err(ApiError::internal)?;
    let now = now_ms();
    let expires_at = now + i64::try_from(req.expires_in_days * 86_400_000).unwrap_or(i64::MAX);
    let (id,): (i64,) = sqlx::query_as(
        "INSERT INTO api_tokens (user_id, name, token_hash, prefix, created_at, expires_at) VALUES (?, ?, ?, ?, ?, ?) RETURNING id",
    )
    .bind(user.id)
    .bind(name)
    .bind(secret_hash(&token))
    .bind(&token[..API_TOKEN_PREFIX.len() + 6])
    .bind(now)
    .bind(expires_at)
    .fetch_one(&st.pool)
    .await?;
    audit(
        &st.pool,
        &user.username,
        "api_token.created",
        &id.to_string(),
        json!({"name": name}),
    )
    .await?;
    Ok(Json(CreatedToken {
        id,
        token,
        expires_at,
    }))
}

/// Revokes one of the caller's API tokens.
#[utoipa::path(delete, path = "/v1/tokens/{id}", tag = "admin", params(("id" = i64, Path)),
    responses((status = 200, body = super::Ok)))]
pub async fn revoke_token(
    State(st): State<AppState>,
    user: User,
    Path(id): Path<i64>,
) -> ApiResult<Json<super::Ok>> {
    let r = sqlx::query(
        "UPDATE api_tokens SET revoked_at = ? WHERE id = ? AND user_id = ? AND revoked_at IS NULL",
    )
    .bind(now_ms())
    .bind(id)
    .bind(user.id)
    .execute(&st.pool)
    .await?;
    if r.rows_affected() == 0 {
        return Err(ApiError::not_found());
    }
    audit(
        &st.pool,
        &user.username,
        "api_token.revoked",
        &id.to_string(),
        json!({}),
    )
    .await?;
    Ok(super::Ok::json())
}

/// An audit log entry.
#[derive(Serialize, ToSchema)]
pub struct AuditEntry {
    /// Id.
    pub id: i64,
    /// Time (Unix ms).
    pub at: i64,
    /// Username, `system` or `sensor:<id>`.
    pub actor: String,
    /// Action, e.g. `login.failed`.
    pub action: String,
    /// Target.
    pub target: String,
    /// Details.
    #[schema(value_type = Object)]
    pub details: Value,
}

/// The last 500 security-relevant actions.
#[utoipa::path(get, path = "/v1/audit", tag = "admin", responses((status = 200, body = [AuditEntry])))]
pub async fn audit_log(State(st): State<AppState>, _a: Admin) -> ApiResult<Json<Vec<AuditEntry>>> {
    let rows: Vec<(i64, i64, String, String, String, String)> = sqlx::query_as(
        "SELECT id, at, actor, action, target, details FROM audit_log ORDER BY id DESC LIMIT 500",
    )
    .fetch_all(&st.pool)
    .await?;
    Ok(Json(
        rows.into_iter()
            .map(|(id, at, actor, action, target, d)| AuditEntry {
                id,
                at,
                actor,
                action,
                target,
                details: serde_json::from_str(&d).unwrap_or(Value::Null),
            })
            .collect(),
    ))
}
