CREATE TABLE node (
    node_id TEXT PRIMARY KEY, name TEXT NOT NULL, token_hash TEXT NOT NULL UNIQUE,
    node_instance_id TEXT, last_seen_at INTEGER, capabilities TEXT,
    version INTEGER NOT NULL DEFAULT 1, revoked_at INTEGER, created_at INTEGER NOT NULL
) STRICT;
CREATE TABLE session (
    session_id TEXT PRIMARY KEY, task_id TEXT REFERENCES task, client_id TEXT NOT NULL REFERENCES client,
    state TEXT NOT NULL CHECK(state IN ('configuring','ready','stopping','closed','faulted')),
    hub_epoch TEXT NOT NULL, generation INTEGER NOT NULL UNIQUE, frame_epoch INTEGER NOT NULL UNIQUE,
    config TEXT NOT NULL, config_hash TEXT NOT NULL, evidence TEXT,
    version INTEGER NOT NULL DEFAULT 1, created_at INTEGER NOT NULL, ended_at INTEGER
) STRICT;
CREATE UNIQUE INDEX single_session ON session((1)) WHERE state IN ('configuring','ready','stopping');
CREATE TABLE session_device (
    session_id TEXT NOT NULL REFERENCES session, device_id TEXT NOT NULL REFERENCES device,
    role TEXT NOT NULL, node_id TEXT NOT NULL REFERENCES node,
    node_instance_id TEXT NOT NULL, path TEXT NOT NULL, mapping TEXT NOT NULL,
    PRIMARY KEY(session_id,device_id), UNIQUE(session_id,role)
) STRICT;
CREATE TABLE run (
    run_id TEXT PRIMARY KEY, session_id TEXT NOT NULL REFERENCES session, plan_version_id TEXT NOT NULL,
    station_id TEXT NOT NULL, operator_id TEXT NOT NULL REFERENCES operator, client_id TEXT NOT NULL REFERENCES client,
    state TEXT NOT NULL CHECK(state IN ('settling','arming','recording','draining','finalizing','cancelled','completed','interrupted','failed')),
    frame_epoch INTEGER UNIQUE CHECK(frame_epoch BETWEEN 1 AND 4294967295),
    arrival TEXT NOT NULL, settle_ms INTEGER NOT NULL, target_count INTEGER NOT NULL CHECK(target_count>0),
    previous_package_id TEXT REFERENCES package, reason TEXT NOT NULL, failure TEXT, intent TEXT,
    version INTEGER NOT NULL DEFAULT 1, created_at INTEGER NOT NULL, updated_at INTEGER NOT NULL,
    FOREIGN KEY(plan_version_id,station_id) REFERENCES plan_station
) STRICT;
CREATE UNIQUE INDEX single_run ON run((1)) WHERE state IN ('settling','arming','recording','draining','finalizing');
CREATE INDEX run_history ON run(station_id,run_id);
CREATE TABLE package (
    package_id TEXT PRIMARY KEY, run_id TEXT NOT NULL UNIQUE REFERENCES run,
    previous_package_id TEXT REFERENCES package,
    status TEXT NOT NULL CHECK(status IN ('collecting','incomplete','pending_review','accepted','rejected')),
    manifest_asset_id TEXT REFERENCES asset, index_asset_id TEXT REFERENCES asset,
    matched INTEGER NOT NULL DEFAULT 0, version INTEGER NOT NULL DEFAULT 1,
    triggered_at INTEGER NOT NULL, ended_at INTEGER
) STRICT;
CREATE INDEX package_queue ON package(status,package_id);
CREATE TABLE item (
    item_id TEXT PRIMARY KEY, package_id TEXT NOT NULL REFERENCES package,
    device_id TEXT NOT NULL REFERENCES device, role TEXT NOT NULL, location_id TEXT NOT NULL REFERENCES location,
    placement TEXT NOT NULL, record_count INTEGER NOT NULL DEFAULT 0, chunk_count INTEGER NOT NULL DEFAULT 0,
    valid_count INTEGER, unmatched_count INTEGER, missing_reason TEXT,
    UNIQUE(package_id,role), UNIQUE(package_id,device_id)
) STRICT;
CREATE INDEX item_location ON item(location_id,item_id);
CREATE TABLE chunk (
    item_id TEXT NOT NULL REFERENCES item, chunk_no INTEGER NOT NULL CHECK(chunk_no>=0),
    source_index INTEGER NOT NULL, record_count INTEGER NOT NULL,
    last_seq INTEGER NOT NULL, last_tx_us INTEGER NOT NULL,
    asset_id TEXT NOT NULL REFERENCES asset, created_at INTEGER NOT NULL,
    PRIMARY KEY(item_id,chunk_no)
) STRICT;
CREATE TABLE item_end (
    item_id TEXT PRIMARY KEY REFERENCES item, summary TEXT NOT NULL, created_at INTEGER NOT NULL
) STRICT;
CREATE TABLE review (
    review_id TEXT PRIMARY KEY, package_id TEXT NOT NULL REFERENCES package,
    revision_no INTEGER NOT NULL, prior_review_id TEXT REFERENCES review,
    operator_id TEXT NOT NULL REFERENCES operator, client_id TEXT NOT NULL REFERENCES client,
    decision TEXT NOT NULL CHECK(decision IN ('accepted','rejected')),
    reason TEXT NOT NULL, evidence TEXT NOT NULL, created_at INTEGER NOT NULL,
    UNIQUE(package_id,revision_no)
) STRICT;
