-- SPDX-License-Identifier: Apache-2.0
-- Initial schema of the Undenia Community server.
--
-- Evidence tables (events, checkpoints, purges) are append-only: triggers
-- reject every UPDATE and every DELETE, except deletions of events covered by
-- an open retention purge (see `purge_window`). This protects the evidence
-- from application bugs and SQL injection; it does not protect against
-- someone who can write the database file directly, which is why exports are
-- signed by the sensors and verifiable offline.

-- Enrolled sensors and gateways. Mutable bookkeeping, not evidence.
CREATE TABLE sensors (
    id               TEXT PRIMARY KEY NOT NULL,       -- UUID v7 (SPEC §3)
    name             TEXT NOT NULL DEFAULT '',
    enrolled_at      INTEGER NOT NULL,                -- unix ms
    current_key      TEXT NOT NULL,                   -- base64url Ed25519 key in force
    next_seq         INTEGER NOT NULL DEFAULT 0,      -- next expected seq
    head             TEXT NOT NULL,                   -- base64url entry hash of event next_seq - 1, or zero
    last_cp_seq      INTEGER,                         -- highest verified checkpoint
    last_cp_head     TEXT,
    last_seen_at     INTEGER,
    status           TEXT NOT NULL DEFAULT 'ok' CHECK (status IN ('ok', 'quarantined', 'revoked')),
    status_reason    TEXT NOT NULL DEFAULT '',
    silent_alerted   INTEGER NOT NULL DEFAULT 0,
    token_hash       BLOB,                            -- SHA-256 of the sensor bearer token
    cert_fingerprint TEXT UNIQUE                      -- hex SHA-256 of the mTLS client certificate (DER)
) STRICT;

-- Every key ever registered for a sensor: the enrolment key and rotations.
CREATE TABLE sensor_keys (
    sensor   TEXT NOT NULL REFERENCES sensors (id),
    key      TEXT NOT NULL,
    from_seq INTEGER NOT NULL,
    added_at INTEGER NOT NULL,
    PRIMARY KEY (sensor, key)
) STRICT;

CREATE TABLE events (
    pos         INTEGER PRIMARY KEY,                  -- storage order, used as pagination cursor
    sensor      TEXT NOT NULL REFERENCES sensors (id),
    seq         INTEGER NOT NULL,
    id          TEXT NOT NULL,
    time        TEXT NOT NULL,
    time_ns     INTEGER,
    kind        TEXT NOT NULL,
    agent_id    TEXT NOT NULL,
    agent_name  TEXT NOT NULL,
    entry_hash  TEXT NOT NULL,
    jcs         BLOB NOT NULL,                        -- canonical JSON exactly as hashed
    received_at INTEGER NOT NULL,
    UNIQUE (sensor, seq)
) STRICT;
CREATE INDEX events_kind ON events (kind, pos);
CREATE INDEX events_agent ON events (agent_id, pos);
CREATE INDEX events_time ON events (time_ns);
CREATE INDEX events_received ON events (received_at);

CREATE TABLE checkpoints (
    sensor      TEXT NOT NULL REFERENCES sensors (id),
    seq         INTEGER NOT NULL,
    head        TEXT NOT NULL,
    time        TEXT NOT NULL,
    key         TEXT NOT NULL,
    jcs         BLOB NOT NULL,
    received_at INTEGER NOT NULL,
    anchored    INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (sensor, seq)
) STRICT;

-- Retention purges. A purge opens a window, deletes events, closes it.
CREATE TABLE purges (
    id          INTEGER PRIMARY KEY,
    sensor      TEXT NOT NULL,
    up_to_seq   INTEGER NOT NULL,
    events      INTEGER NOT NULL,
    cutoff_ms   INTEGER NOT NULL,
    created_at  INTEGER NOT NULL
) STRICT;

CREATE TABLE purge_window (
    sensor    TEXT PRIMARY KEY NOT NULL,
    up_to_seq INTEGER NOT NULL
) STRICT;

CREATE TRIGGER events_no_update BEFORE UPDATE ON events
BEGIN
    SELECT RAISE(ABORT, 'events are append-only');
END;

CREATE TRIGGER events_delete_only_by_retention BEFORE DELETE ON events
WHEN NOT EXISTS (
    SELECT 1 FROM purge_window w WHERE w.sensor = OLD.sensor AND OLD.seq <= w.up_to_seq
)
BEGIN
    SELECT RAISE(ABORT, 'events can only be deleted by a retention purge');
END;

-- Only the `anchored` flag of a checkpoint may change, and only from 0 to 1.
CREATE TRIGGER checkpoints_no_update BEFORE UPDATE ON checkpoints
WHEN NEW.sensor IS NOT OLD.sensor OR NEW.seq IS NOT OLD.seq OR NEW.head IS NOT OLD.head
  OR NEW.time IS NOT OLD.time OR NEW.key IS NOT OLD.key OR NEW.jcs IS NOT OLD.jcs
  OR NEW.received_at IS NOT OLD.received_at OR NEW.anchored < OLD.anchored
BEGIN
    SELECT RAISE(ABORT, 'checkpoints are append-only');
END;

CREATE TRIGGER checkpoints_no_delete BEFORE DELETE ON checkpoints
BEGIN
    SELECT RAISE(ABORT, 'checkpoints are append-only');
END;

CREATE TRIGGER purges_no_update BEFORE UPDATE ON purges
BEGIN
    SELECT RAISE(ABORT, 'the purge journal is append-only');
END;

CREATE TRIGGER purges_no_delete BEFORE DELETE ON purges
BEGIN
    SELECT RAISE(ABORT, 'the purge journal is append-only');
END;

CREATE TRIGGER sensor_keys_no_update BEFORE UPDATE ON sensor_keys
BEGIN
    SELECT RAISE(ABORT, 'sensor keys are append-only');
END;

CREATE TRIGGER sensor_keys_no_delete BEFORE DELETE ON sensor_keys
BEGIN
    SELECT RAISE(ABORT, 'sensor keys are append-only');
END;

-- Agents seen in events (derived, rebuilt from events if needed).
CREATE TABLE agents (
    id          TEXT PRIMARY KEY NOT NULL,
    name        TEXT NOT NULL,
    first_seen  INTEGER NOT NULL,
    last_seen   INTEGER NOT NULL,
    events      INTEGER NOT NULL DEFAULT 0,
    last_sensor TEXT NOT NULL
) STRICT;

CREATE TABLE alerts (
    id          INTEGER PRIMARY KEY,
    created_at  INTEGER NOT NULL,
    source      TEXT NOT NULL CHECK (source IN ('rule', 'integrity')),
    code        TEXT NOT NULL,                        -- rule id or integrity code
    title       TEXT NOT NULL,
    level       TEXT NOT NULL CHECK (level IN ('informational', 'low', 'medium', 'high', 'critical')),
    sensor      TEXT,
    seq         INTEGER,
    agent_id    TEXT,
    details     TEXT NOT NULL DEFAULT '{}',           -- JSON object
    status      TEXT NOT NULL DEFAULT 'open' CHECK (status IN ('open', 'acknowledged', 'closed')),
    updated_at  INTEGER NOT NULL,
    updated_by  TEXT
) STRICT;
CREATE INDEX alerts_status ON alerts (status, id);

CREATE TABLE approvals (
    request_id     TEXT PRIMARY KEY NOT NULL,
    sensor         TEXT NOT NULL,
    action         TEXT NOT NULL,
    agent_id       TEXT NOT NULL,
    details        TEXT NOT NULL DEFAULT '{}',
    requested_at   INTEGER NOT NULL,
    requested_seq  INTEGER,
    expires_at     INTEGER NOT NULL,
    status         TEXT NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'approved', 'denied', 'expired')),
    decided_by     TEXT,
    decided_at     INTEGER,
    reason         TEXT NOT NULL DEFAULT '',
    recorded_seq   INTEGER                            -- seq of the approval.decided event, once in the chain
) STRICT;
CREATE INDEX approvals_status ON approvals (status, requested_at);

CREATE TABLE users (
    id            INTEGER PRIMARY KEY,
    username      TEXT NOT NULL UNIQUE COLLATE NOCASE,
    password_hash TEXT NOT NULL,
    role          TEXT NOT NULL CHECK (role IN ('admin', 'member')),
    created_at    INTEGER NOT NULL,
    disabled      INTEGER NOT NULL DEFAULT 0
) STRICT;

CREATE TABLE sessions (
    id_hash    BLOB PRIMARY KEY NOT NULL,             -- SHA-256 of the cookie value
    user_id    INTEGER NOT NULL REFERENCES users (id) ON DELETE CASCADE,
    csrf       TEXT NOT NULL,
    created_at INTEGER NOT NULL,
    last_seen  INTEGER NOT NULL,
    expires_at INTEGER NOT NULL
) STRICT;

CREATE TABLE api_tokens (
    id           INTEGER PRIMARY KEY,
    user_id      INTEGER NOT NULL REFERENCES users (id) ON DELETE CASCADE,
    name         TEXT NOT NULL,
    token_hash   BLOB NOT NULL UNIQUE,
    prefix       TEXT NOT NULL,
    created_at   INTEGER NOT NULL,
    expires_at   INTEGER NOT NULL,
    last_used_at INTEGER,
    revoked_at   INTEGER
) STRICT;

CREATE TABLE enrollment_tokens (
    id          INTEGER PRIMARY KEY,
    token_hash  BLOB NOT NULL UNIQUE,
    name        TEXT NOT NULL,
    created_by  TEXT NOT NULL,
    created_at  INTEGER NOT NULL,
    expires_at  INTEGER NOT NULL,
    used_at     INTEGER,
    used_by     TEXT
) STRICT;

CREATE TABLE anchors (
    id          INTEGER PRIMARY KEY,
    created_at  INTEGER NOT NULL,
    method      TEXT NOT NULL,
    root        TEXT NOT NULL,
    leaves      TEXT NOT NULL,                        -- JSON array of {sensor, seq}
    calendar    TEXT NOT NULL,
    proof       TEXT NOT NULL                         -- base64url of the .ots file
) STRICT;

CREATE TRIGGER anchors_no_update BEFORE UPDATE ON anchors
BEGIN
    SELECT RAISE(ABORT, 'anchors are append-only');
END;

CREATE TRIGGER anchors_no_delete BEFORE DELETE ON anchors
BEGIN
    SELECT RAISE(ABORT, 'anchors are append-only');
END;

-- Security-relevant actions of users and administrators (no personal data
-- beyond the username, no secrets).
CREATE TABLE audit_log (
    id         INTEGER PRIMARY KEY,
    at         INTEGER NOT NULL,
    actor      TEXT NOT NULL,
    action     TEXT NOT NULL,
    target     TEXT NOT NULL DEFAULT '',
    details    TEXT NOT NULL DEFAULT '{}'
) STRICT;

CREATE TRIGGER audit_log_no_update BEFORE UPDATE ON audit_log
BEGIN
    SELECT RAISE(ABORT, 'the audit log is append-only');
END;

CREATE TRIGGER audit_log_no_delete BEFORE DELETE ON audit_log
BEGIN
    SELECT RAISE(ABORT, 'the audit log is append-only');
END;
