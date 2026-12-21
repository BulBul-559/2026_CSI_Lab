-- Queue snapshots reference plans and attempts, never duplicate recorded signal data.
CREATE TABLE queue (
    queue_id TEXT PRIMARY KEY, job_id TEXT NOT NULL REFERENCES job, operator_id TEXT NOT NULL REFERENCES operator,
    scope TEXT NOT NULL, preview_hash TEXT NOT NULL, plans TEXT NOT NULL,
    version INTEGER NOT NULL DEFAULT 1, created_at INTEGER NOT NULL, updated_at INTEGER NOT NULL,
    state TEXT NOT NULL CHECK (state IN ('planned','running','review','paused','faulted','completed')),
    active_visit TEXT, fault TEXT, owner TEXT, client_id TEXT, actor TEXT, lease_until INTEGER,
    confirmed_at INTEGER, arrival TEXT, bindings TEXT, stop_requested INTEGER NOT NULL DEFAULT 0
) STRICT;
CREATE UNIQUE INDEX queue_holder ON queue((1)) WHERE owner IS NOT NULL;
CREATE INDEX queues_by_job ON queue(job_id,updated_at);
CREATE TABLE queue_visit (
    visit_id TEXT PRIMARY KEY, queue_id TEXT NOT NULL REFERENCES queue ON DELETE CASCADE,
    ordinal INTEGER NOT NULL, setup TEXT NOT NULL,
    UNIQUE(queue_id,ordinal), UNIQUE(queue_id,visit_id)
) STRICT;
CREATE TABLE queue_line (
    line_id TEXT PRIMARY KEY, visit_id TEXT NOT NULL, queue_id TEXT NOT NULL, ordinal INTEGER NOT NULL,
    station_id TEXT NOT NULL, plan_version_id TEXT NOT NULL, task_id TEXT NOT NULL REFERENCES task,
    station_no INTEGER NOT NULL, original_version INTEGER NOT NULL, baseline_package TEXT,
    state TEXT NOT NULL CHECK (state IN ('waiting','connecting','recording','review','accepted','rejected','failed')),
    UNIQUE(queue_id,station_id), UNIQUE(visit_id,ordinal),
    FOREIGN KEY(queue_id,visit_id) REFERENCES queue_visit(queue_id,visit_id) ON DELETE CASCADE,
    FOREIGN KEY(plan_version_id,station_id) REFERENCES plan_station
) STRICT;
CREATE INDEX queue_line_task ON queue_line(task_id);
CREATE TABLE queue_attempt (
    attempt_id TEXT PRIMARY KEY, line_id TEXT NOT NULL REFERENCES queue_line ON DELETE CASCADE,
    operator_id TEXT NOT NULL REFERENCES operator, session_id TEXT UNIQUE REFERENCES session, run_id TEXT UNIQUE REFERENCES run,
    started_at INTEGER NOT NULL, ended_at INTEGER, stage TEXT NOT NULL, failure TEXT, placement TEXT NOT NULL
) STRICT;
CREATE INDEX attempt_line ON queue_attempt(line_id,attempt_id);
CREATE UNIQUE INDEX queue_active_attempt ON queue_attempt((1)) WHERE ended_at IS NULL;
