-- A durable reservation, separate from measurement sessions. Never replay
-- a committed command after a process restart or loss of the initiating client.
CREATE TABLE mode_operation (
    operation_id TEXT PRIMARY KEY,
    hub_epoch TEXT NOT NULL, generation INTEGER NOT NULL UNIQUE,
    client_id TEXT NOT NULL REFERENCES client,
    operator_id TEXT NOT NULL REFERENCES operator,
    request_hash TEXT NOT NULL, targets TEXT NOT NULL,
    state TEXT NOT NULL CHECK (state IN ('queued','switching','completed','failed','isolated')),
    results TEXT NOT NULL DEFAULT '[]', error TEXT,
    version INTEGER NOT NULL DEFAULT 1, created_at INTEGER NOT NULL,
    updated_at INTEGER NOT NULL, deadline INTEGER NOT NULL
) STRICT;
CREATE UNIQUE INDEX one_mode_operation ON mode_operation((1)) WHERE state IN ('queued','switching');
