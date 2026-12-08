// SPDX-License-Identifier: Apache-2.0

//! Local authentication: accounts (Argon2id), cookie sessions with CSRF
//! tokens, API tokens and sensor tokens.
//!
//! - Session cookie: `__Host-undenia_session`, `HttpOnly; Secure;
//!   SameSite=Strict; Path=/`. Only its SHA-256 is stored.
//! - Every state-changing request authenticated by a session cookie must
//!   carry the session's CSRF token in `X-CSRF-Token`.
//! - API tokens (`udn_…`) and sensor tokens (`uds_…`) are bearer tokens with
//!   an expiry (API) or revocable by an administrator (sensor). Only their
//!   SHA-256 is stored.

use argon2::password_hash::{PasswordHash, PasswordHasher, PasswordVerifier, SaltString};
use argon2::Argon2;
use axum::extract::FromRequestParts;
use axum::http::header::{AUTHORIZATION, COOKIE};
use axum::http::request::Parts;
use axum::http::{HeaderMap, Method};
use serde::Serialize;
use undenia_format::Uuid7;
use utoipa::ToSchema;

use crate::error::ApiError;
use crate::state::AppState;
use crate::util::{ct_eq, fill_random, now_ms, secret_hash};

/// Name of the session cookie. The `__Host-` prefix forbids `Domain` and
/// requires `Secure` and `Path=/`.
pub const SESSION_COOKIE: &str = "__Host-undenia_session";
/// Header carrying the CSRF token.
pub const CSRF_HEADER: &str = "x-csrf-token";
/// Prefix of API tokens.
pub const API_TOKEN_PREFIX: &str = "udn_";
/// Prefix of sensor tokens.
pub const SENSOR_TOKEN_PREFIX: &str = "uds_";
/// Prefix of enrolment tokens.
pub const ENROLL_TOKEN_PREFIX: &str = "ude_";

/// Shortest accepted password, in characters.
pub const MIN_PASSWORD_CHARS: usize = 12;
/// Longest accepted password, in bytes (bounds the hashing cost).
pub const MAX_PASSWORD_BYTES: usize = 256;

/// A user's role. The Community edition has two: fine-grained RBAC is part
/// of the hosted platform.
#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize, ToSchema)]
#[serde(rename_all = "snake_case")]
pub enum Role {
    /// Manages users, sensors, tokens and settings.
    Admin,
    /// Reads everything, handles alerts and approvals.
    Member,
}

impl Role {
    /// Parses a stored role.
    pub fn parse(s: &str) -> Option<Self> {
        match s {
            "admin" => Some(Role::Admin),
            "member" => Some(Role::Member),
            _ => None,
        }
    }
    /// Stored name.
    pub fn as_str(self) -> &'static str {
        match self {
            Role::Admin => "admin",
            Role::Member => "member",
        }
    }
}

/// How a request was authenticated.
#[derive(Clone, Debug, PartialEq, Eq)]
pub enum Via {
    /// Session cookie.
    Session {
        /// SHA-256 of the cookie value.
        id_hash: Vec<u8>,
        /// CSRF token of the session.
        csrf: String,
    },
    /// API token.
    Token,
}

/// An authenticated user.
#[derive(Clone, Debug)]
pub struct User {
    /// Database id.
    pub id: i64,
    /// Username.
    pub username: String,
    /// Role.
    pub role: Role,
    /// Authentication method.
    pub via: Via,
}

/// An authenticated administrator.
#[derive(Clone, Debug)]
pub struct Admin(pub User);

/// An authenticated, active sensor (bearer sensor token).
#[derive(Clone, Copy, Debug)]
pub struct SensorAuth(pub Uuid7);

/// Validates a new password.
pub fn check_password_policy(password: &str) -> Result<(), ApiError> {
    if password.chars().count() < MIN_PASSWORD_CHARS {
        return Err(ApiError::new(
            axum::http::StatusCode::BAD_REQUEST,
            "weak_password",
            format!("password must have at least {MIN_PASSWORD_CHARS} characters"),
        ));
    }
    if password.len() > MAX_PASSWORD_BYTES {
        return Err(ApiError::bad_request("password is too long"));
    }
    Ok(())
}

/// Validates a username: 3 to 64 of `A-Z a-z 0-9 . _ - @`.
pub fn check_username(username: &str) -> Result<(), ApiError> {
    let ok = (3..=64).contains(&username.len())
        && username
            .chars()
            .all(|c| c.is_ascii_alphanumeric() || matches!(c, '.' | '_' | '-' | '@'));
    if ok {
        Ok(())
    } else {
        Err(ApiError::bad_request(
            "username must be 3 to 64 letters, digits or . _ - @",
        ))
    }
}

/// Hashes a password with Argon2id (OWASP parameters: 19 MiB, 2 passes).
/// CPU-bound: call from a blocking task.
pub fn hash_password(password: &str) -> Result<String, ApiError> {
    let mut salt = [0u8; 16];
    fill_random(&mut salt).map_err(ApiError::internal)?;
    let salt = SaltString::encode_b64(&salt).map_err(ApiError::internal)?;
    Argon2::default()
        .hash_password(password.as_bytes(), &salt)
        .map(|h| h.to_string())
        .map_err(ApiError::internal)
}

/// Checks a password against a stored hash. CPU-bound.
pub fn verify_password(stored: &str, password: &str) -> bool {
    if password.len() > MAX_PASSWORD_BYTES {
        return false;
    }
    match PasswordHash::new(stored) {
        Ok(h) => Argon2::default()
            .verify_password(password.as_bytes(), &h)
            .is_ok(),
        Err(_) => false,
    }
}

/// A hash compared against when the user does not exist, so that response
/// time does not reveal which usernames exist.
pub fn dummy_hash() -> &'static str {
    static DUMMY: std::sync::OnceLock<String> = std::sync::OnceLock::new();
    DUMMY.get_or_init(|| hash_password("undenia-dummy-password").unwrap_or_default())
}

fn bearer(headers: &HeaderMap) -> Option<&str> {
    let v = headers.get(AUTHORIZATION)?.to_str().ok()?;
    let (scheme, token) = v.split_once(' ')?;
    if scheme.eq_ignore_ascii_case("bearer") && token.len() <= 128 {
        Some(token.trim())
    } else {
        None
    }
}

/// Reads the session cookie value.
pub fn session_cookie(headers: &HeaderMap) -> Option<String> {
    for v in headers.get_all(COOKIE) {
        let Ok(s) = v.to_str() else { continue };
        for part in s.split(';') {
            if let Some((name, value)) = part.trim().split_once('=') {
                if name == SESSION_COOKIE && !value.is_empty() && value.len() <= 128 {
                    return Some(value.to_string());
                }
            }
        }
    }
    None
}

/// The `Set-Cookie` value for a new session.
pub fn session_set_cookie(value: &str, max_age_secs: u64) -> String {
    format!("{SESSION_COOKIE}={value}; Path=/; Max-Age={max_age_secs}; HttpOnly; Secure; SameSite=Strict")
}

/// The `Set-Cookie` value clearing the session.
pub fn session_clear_cookie() -> String {
    format!("{SESSION_COOKIE}=; Path=/; Max-Age=0; HttpOnly; Secure; SameSite=Strict")
}

fn is_unsafe(method: &Method) -> bool {
    !matches!(*method, Method::GET | Method::HEAD | Method::OPTIONS)
}

/// Authenticates a request from its method and headers.
pub async fn authenticate(
    state: &AppState,
    method: &Method,
    headers: &HeaderMap,
) -> Result<User, ApiError> {
    let now = now_ms();
    if let Some(token) = bearer(headers) {
        if !token.starts_with(API_TOKEN_PREFIX) {
            return Err(ApiError::unauthorized());
        }
        let row: Option<(i64, i64, String, String, Option<i64>)> = sqlx::query_as(
            "SELECT t.id, u.id, u.username, u.role, t.last_used_at FROM api_tokens t JOIN users u ON u.id = t.user_id \
             WHERE t.token_hash = ? AND t.revoked_at IS NULL AND t.expires_at > ? AND u.disabled = 0",
        )
        .bind(secret_hash(token))
        .bind(now)
        .fetch_optional(&state.pool)
        .await?;
        let (tid, uid, username, role, last_used) = row.ok_or_else(ApiError::unauthorized)?;
        if last_used.is_none_or(|t| now - t > 60_000) {
            sqlx::query("UPDATE api_tokens SET last_used_at = ? WHERE id = ?")
                .bind(now)
                .bind(tid)
                .execute(&state.pool)
                .await?;
        }
        return Ok(User {
            id: uid,
            username,
            role: Role::parse(&role).ok_or_else(ApiError::unauthorized)?,
            via: Via::Token,
        });
    }

    let cookie = session_cookie(headers).ok_or_else(ApiError::unauthorized)?;
    let id_hash = secret_hash(&cookie);
    let idle_ms = i64::try_from(state.cfg.auth.session_idle_minutes * 60_000).unwrap_or(i64::MAX);
    let row: Option<(i64, String, String, String, i64)> = sqlx::query_as(
        "SELECT u.id, u.username, u.role, s.csrf, s.last_seen FROM sessions s JOIN users u ON u.id = s.user_id \
         WHERE s.id_hash = ? AND s.expires_at > ? AND s.last_seen > ? AND u.disabled = 0",
    )
    .bind(&id_hash)
    .bind(now)
    .bind(now - idle_ms)
    .fetch_optional(&state.pool)
    .await?;
    let (uid, username, role, csrf, last_seen) = row.ok_or_else(ApiError::unauthorized)?;
    if is_unsafe(method) {
        let sent = headers
            .get(CSRF_HEADER)
            .and_then(|v| v.to_str().ok())
            .unwrap_or("");
        if !ct_eq(sent.as_bytes(), csrf.as_bytes()) {
            return Err(ApiError::csrf());
        }
    }
    if now - last_seen > 30_000 {
        sqlx::query("UPDATE sessions SET last_seen = ? WHERE id_hash = ?")
            .bind(now)
            .bind(&id_hash)
            .execute(&state.pool)
            .await?;
    }
    Ok(User {
        id: uid,
        username,
        role: Role::parse(&role).ok_or_else(ApiError::unauthorized)?,
        via: Via::Session { id_hash, csrf },
    })
}

impl FromRequestParts<AppState> for User {
    type Rejection = ApiError;

    async fn from_request_parts(parts: &mut Parts, state: &AppState) -> Result<Self, ApiError> {
        authenticate(state, &parts.method, &parts.headers).await
    }
}

impl FromRequestParts<AppState> for Admin {
    type Rejection = ApiError;

    async fn from_request_parts(parts: &mut Parts, state: &AppState) -> Result<Self, ApiError> {
        let user = authenticate(state, &parts.method, &parts.headers).await?;
        if user.role != Role::Admin {
            return Err(ApiError::forbidden("administrator role required"));
        }
        Ok(Admin(user))
    }
}

/// Looks up the active sensor owning a sensor token.
pub async fn sensor_from_token(state: &AppState, token: &str) -> Result<Uuid7, ApiError> {
    if !token.starts_with(SENSOR_TOKEN_PREFIX) {
        return Err(ApiError::unauthorized());
    }
    let row: Option<(String,)> =
        sqlx::query_as("SELECT id FROM sensors WHERE token_hash = ? AND status <> 'revoked'")
            .bind(secret_hash(token))
            .fetch_optional(&state.pool)
            .await?;
    let (id,) = row.ok_or_else(ApiError::unauthorized)?;
    Uuid7::parse(&id, "sensor").map_err(|_| ApiError::unauthorized())
}

impl FromRequestParts<AppState> for SensorAuth {
    type Rejection = ApiError;

    async fn from_request_parts(parts: &mut Parts, state: &AppState) -> Result<Self, ApiError> {
        let token = bearer(&parts.headers).ok_or_else(ApiError::unauthorized)?;
        sensor_from_token(state, token).await.map(SensorAuth)
    }
}

#[cfg(test)]
mod tests {
    #![allow(clippy::unwrap_used)]
    use super::*;
    use axum::http::HeaderValue;

    #[test]
    fn password_hash_roundtrip() {
        let h = hash_password("correct horse battery").unwrap();
        assert!(h.starts_with("$argon2id$"));
        assert!(verify_password(&h, "correct horse battery"));
        assert!(!verify_password(&h, "correct horse batterz"));
        assert!(!verify_password("not a hash", "x"));
        assert!(!verify_password(&h, &"a".repeat(MAX_PASSWORD_BYTES + 1)));
    }

    #[test]
    fn policies() {
        assert!(check_password_policy("short").is_err());
        assert!(check_password_policy("twelve chars").is_ok());
        assert!(check_password_policy(&"a".repeat(300)).is_err());
        assert!(check_username("alice").is_ok());
        assert!(check_username("al").is_err());
        assert!(check_username("alice; drop").is_err());
    }

    #[test]
    fn cookie_parsing() {
        let mut h = HeaderMap::new();
        h.insert(
            COOKIE,
            HeaderValue::from_static("a=b; __Host-undenia_session=abc123; c=d"),
        );
        assert_eq!(session_cookie(&h).as_deref(), Some("abc123"));
        let c = session_set_cookie("v", 60);
        assert!(c.contains("HttpOnly") && c.contains("Secure") && c.contains("SameSite=Strict"));
    }

    #[test]
    fn bearer_parsing() {
        let mut h = HeaderMap::new();
        h.insert(AUTHORIZATION, HeaderValue::from_static("Bearer udn_x"));
        assert_eq!(bearer(&h), Some("udn_x"));
        h.insert(AUTHORIZATION, HeaderValue::from_static("Basic abc"));
        assert_eq!(bearer(&h), None);
    }
}
