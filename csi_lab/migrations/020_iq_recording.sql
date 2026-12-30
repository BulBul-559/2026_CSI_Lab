-- A one-time host confirmation is not an RF command. Its validity ends with
-- the Hub epoch, the lease or consumption, whichever occurs first.
CREATE TABLE iq_confirmation (
    confirmation_id TEXT PRIMARY KEY, station_id TEXT NOT NULL, plan_version_id TEXT NOT NULL,
    client_id TEXT NOT NULL REFERENCES client, operator_id TEXT NOT NULL REFERENCES operator,
    hub_epoch TEXT NOT NULL, fingerprint TEXT NOT NULL,
    expires_at INTEGER NOT NULL, consumed_at INTEGER,
    FOREIGN KEY (plan_version_id,station_id) REFERENCES plan_station ON DELETE CASCADE
) STRICT;
CREATE INDEX iq_expiry ON iq_confirmation(expires_at);

-- One wired receiver per run, multiple discrete rounds. CSI run counters,
-- paired frames, CSI indices and CSI quality records do not apply.
CREATE TABLE iq_run (
    run_id TEXT PRIMARY KEY, package_id TEXT UNIQUE NOT NULL, item_id TEXT UNIQUE NOT NULL,
    station_id TEXT NOT NULL, plan_version_id TEXT NOT NULL, plan_hash TEXT NOT NULL,
    device_id TEXT NOT NULL REFERENCES device, client_id TEXT NOT NULL REFERENCES client,
    operator_id TEXT NOT NULL REFERENCES operator, hub_epoch TEXT NOT NULL,
    rounds INTEGER NOT NULL CHECK(rounds>0), snapshot TEXT NOT NULL,
    state TEXT NOT NULL CHECK(state IN ('queued','recording','stopping','pending_review',
        'accepted','rejected','incomplete','interrupted')),
    version INTEGER NOT NULL DEFAULT 1, error TEXT, recovery TEXT NOT NULL DEFAULT '{}',
    created_at INTEGER NOT NULL, updated_at INTEGER NOT NULL, deadline INTEGER NOT NULL,
    FOREIGN KEY (plan_version_id,station_id) REFERENCES plan_station
) STRICT;
CREATE UNIQUE INDEX iq_one_active ON iq_run((1)) WHERE state IN ('queued','recording','stopping');
CREATE INDEX iq_station_history ON iq_run(station_id,run_id);
CREATE TABLE iq_segment (
    run_id TEXT NOT NULL REFERENCES iq_run, round_no INTEGER NOT NULL CHECK(round_no>0),
    segment_id TEXT UNIQUE NOT NULL, asset_id TEXT NOT NULL REFERENCES asset,
    metadata TEXT NOT NULL, quality TEXT NOT NULL, error TEXT, created_at INTEGER NOT NULL,
    PRIMARY KEY(run_id,round_no)
) STRICT;
CREATE TABLE iq_review (
    run_id TEXT PRIMARY KEY REFERENCES iq_run, operator_id TEXT NOT NULL REFERENCES operator,
    decision TEXT NOT NULL CHECK(decision IN ('accepted','rejected')),
    note TEXT NOT NULL, created_at INTEGER NOT NULL
) STRICT;
