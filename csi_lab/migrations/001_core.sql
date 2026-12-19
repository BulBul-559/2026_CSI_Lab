CREATE TABLE schema_migration (
    version INTEGER PRIMARY KEY, sha256 TEXT NOT NULL, applied_at INTEGER NOT NULL
) STRICT;
CREATE TABLE operator (
    operator_id TEXT PRIMARY KEY, display_name TEXT NOT NULL,
    active INTEGER NOT NULL DEFAULT 1 CHECK(active IN (0,1)),
    is_default INTEGER NOT NULL DEFAULT 0 CHECK(is_default IN (0,1) AND is_default<=active),
    version INTEGER NOT NULL DEFAULT 1, created_at INTEGER NOT NULL, updated_at INTEGER NOT NULL
) STRICT;
CREATE UNIQUE INDEX one_default ON operator(is_default) WHERE is_default=1;
CREATE TABLE client (
    client_id TEXT PRIMARY KEY, name TEXT NOT NULL, local INTEGER NOT NULL,
    created_at INTEGER NOT NULL, revoked_at INTEGER, version INTEGER NOT NULL DEFAULT 1
) STRICT;
CREATE TABLE client_session (
    token_hash TEXT PRIMARY KEY, client_id TEXT NOT NULL REFERENCES client,
    operator_id TEXT NOT NULL REFERENCES operator, expires_at INTEGER NOT NULL,
    version INTEGER NOT NULL DEFAULT 1
) STRICT;
CREATE TABLE invitation (
    invitation_id TEXT PRIMARY KEY, code_hash TEXT NOT NULL UNIQUE,
    kind TEXT NOT NULL CHECK(kind IN ('client','node')), name TEXT NOT NULL,
    expires_at INTEGER NOT NULL, used_at INTEGER
) STRICT;
CREATE TABLE command (
    client_id TEXT NOT NULL REFERENCES client, key TEXT NOT NULL,
    request_hash TEXT NOT NULL, status INTEGER NOT NULL, reply TEXT NOT NULL,
    created_at INTEGER NOT NULL, PRIMARY KEY(client_id,key)
) STRICT;
CREATE TABLE audit (
    audit_id TEXT PRIMARY KEY, at INTEGER NOT NULL,
    operator_id TEXT REFERENCES operator, display_name TEXT, client_id TEXT REFERENCES client,
    action TEXT NOT NULL, entity_id TEXT NOT NULL, version INTEGER, request_id TEXT NOT NULL,
    result TEXT NOT NULL
) STRICT;
CREATE INDEX audit_entity ON audit(entity_id,at,audit_id);
CREATE TABLE event (
    event_id INTEGER PRIMARY KEY AUTOINCREMENT, at INTEGER NOT NULL, type TEXT NOT NULL,
    entity_id TEXT NOT NULL, version INTEGER, data TEXT NOT NULL
) STRICT;
CREATE TABLE project (
    project_id TEXT PRIMARY KEY, name TEXT NOT NULL, place TEXT NOT NULL, owner TEXT NOT NULL,
    description TEXT NOT NULL, note TEXT NOT NULL, archived INTEGER NOT NULL DEFAULT 0,
    version INTEGER NOT NULL DEFAULT 1, created_at INTEGER NOT NULL, updated_at INTEGER NOT NULL
) STRICT;
CREATE INDEX project_history ON project(created_at,project_id);
