-- Current lease only. Preview arrays and IQ8 bytes never enter SQLite or assets.
CREATE TABLE iq_observation (
    singleton INTEGER PRIMARY KEY CHECK(singleton=1),
    observation_id TEXT UNIQUE NOT NULL,
    hub_epoch TEXT NOT NULL,
    client_id TEXT NOT NULL REFERENCES client,
    operator_id TEXT NOT NULL REFERENCES operator,
    device_id TEXT NOT NULL REFERENCES device,
    device_version INTEGER NOT NULL,
    preflight TEXT NOT NULL,
    duration_s INTEGER NOT NULL CHECK(duration_s BETWEEN 1 AND 600),
    state TEXT NOT NULL CHECK(state IN ('prepared','queued','observing','stopping','ended','failed')),
    expires_at INTEGER NOT NULL, started_at INTEGER, lease_until INTEGER, deadline INTEGER,
    error TEXT, recovery TEXT
) STRICT;
