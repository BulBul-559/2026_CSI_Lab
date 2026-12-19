CREATE TABLE device (
    device_id TEXT PRIMARY KEY, firmware_id INTEGER NOT NULL UNIQUE,
    model TEXT NOT NULL, label TEXT NOT NULL, hardware_id TEXT UNIQUE,
    created_at INTEGER NOT NULL
) STRICT;
CREATE TABLE job (
    job_id TEXT PRIMARY KEY, scene_version_id TEXT NOT NULL REFERENCES scene_version,
    name TEXT NOT NULL, scope TEXT NOT NULL, version INTEGER NOT NULL DEFAULT 1,
    created_at INTEGER NOT NULL, updated_at INTEGER NOT NULL
) STRICT;
CREATE INDEX job_scene ON job(scene_version_id,job_id);
CREATE TABLE task (
    task_id TEXT PRIMARY KEY, job_id TEXT NOT NULL REFERENCES job,
    tx_site_id TEXT NOT NULL REFERENCES tx_site, tx_device_id TEXT NOT NULL REFERENCES device,
    channel INTEGER NOT NULL, mode_id INTEGER NOT NULL, center_hz INTEGER NOT NULL,
    radio TEXT NOT NULL, capture TEXT NOT NULL, quality_policy TEXT NOT NULL, install TEXT NOT NULL,
    combination TEXT NOT NULL, active_plan_version_id TEXT,
    version INTEGER NOT NULL DEFAULT 1, created_at INTEGER NOT NULL, updated_at INTEGER NOT NULL,
    UNIQUE(job_id,combination),
    FOREIGN KEY(task_id,active_plan_version_id) REFERENCES plan_version(task_id,plan_version_id)
) STRICT;
CREATE TABLE task_rx (
    task_id TEXT NOT NULL REFERENCES task, role TEXT NOT NULL,
    device_id TEXT NOT NULL REFERENCES device, purpose TEXT NOT NULL, movement TEXT NOT NULL,
    path TEXT NOT NULL, PRIMARY KEY(task_id,role), UNIQUE(task_id,device_id)
) STRICT;
CREATE TABLE plan_version (
    plan_version_id TEXT PRIMARY KEY, task_id TEXT NOT NULL REFERENCES task,
    revision_no INTEGER NOT NULL, state TEXT NOT NULL CHECK(state IN ('draft','published')),
    base_plan_version_id TEXT REFERENCES plan_version, reason TEXT NOT NULL,
    inputs TEXT NOT NULL, preview_hash TEXT NOT NULL, created_at INTEGER NOT NULL,
    UNIQUE(task_id,revision_no), UNIQUE(task_id,plan_version_id)
) STRICT;
CREATE TABLE station (
    station_id TEXT PRIMARY KEY, task_id TEXT NOT NULL REFERENCES task,
    skip_reason TEXT, first_triggered_at INTEGER,
    version INTEGER NOT NULL DEFAULT 1, created_at INTEGER NOT NULL, updated_at INTEGER NOT NULL
) STRICT;
CREATE INDEX station_task ON station(task_id);
CREATE TABLE plan_station (
    plan_version_id TEXT NOT NULL REFERENCES plan_version, station_id TEXT NOT NULL REFERENCES station,
    ordinal INTEGER NOT NULL CHECK(ordinal>0), required INTEGER NOT NULL CHECK(required IN (0,1)),
    instruction TEXT NOT NULL, PRIMARY KEY(plan_version_id,station_id), UNIQUE(plan_version_id,ordinal)
) STRICT;
CREATE INDEX plan_station_history ON plan_station(station_id);
CREATE TABLE station_rx (
    plan_version_id TEXT NOT NULL, station_id TEXT NOT NULL, role TEXT NOT NULL,
    location_id TEXT NOT NULL REFERENCES location, orientation TEXT, note TEXT NOT NULL,
    PRIMARY KEY(plan_version_id,station_id,role),
    FOREIGN KEY(plan_version_id,station_id) REFERENCES plan_station
) STRICT;
CREATE INDEX station_rx_point ON station_rx(location_id,plan_version_id,station_id);
