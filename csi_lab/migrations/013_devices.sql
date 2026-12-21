-- Device identity is independent of transport (USB adapter, COM port, relay).
ALTER TABLE device ADD COLUMN physical_id TEXT;
ALTER TABLE device ADD COLUMN alias TEXT;
ALTER TABLE device ADD COLUMN version INTEGER NOT NULL DEFAULT 1;
CREATE UNIQUE INDEX physical_device ON device(physical_id) WHERE physical_id IS NOT NULL;

CREATE TABLE wiring (
    wiring_id TEXT PRIMARY KEY, name TEXT NOT NULL, rules TEXT NOT NULL,
    version INTEGER NOT NULL DEFAULT 1, updated_at INTEGER NOT NULL
) STRICT;

CREATE TABLE device_check (
    device_check_id TEXT PRIMARY KEY, session_id TEXT UNIQUE REFERENCES session,
    kind TEXT NOT NULL CHECK(kind IN ('inspect','trial')), state TEXT NOT NULL,
    fingerprint TEXT, request TEXT NOT NULL, report TEXT NOT NULL,
    operator_id TEXT NOT NULL REFERENCES operator, created_at INTEGER NOT NULL,
    finished_at INTEGER, invalid_reason TEXT, version INTEGER NOT NULL DEFAULT 1
) STRICT;
CREATE INDEX check_scope ON device_check(fingerprint,finished_at);
