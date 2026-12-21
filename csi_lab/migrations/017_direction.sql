-- A physical station can have one downlink and one uplink per UE.
ALTER TABLE run ADD COLUMN leg TEXT NOT NULL DEFAULT 'DL';
CREATE TABLE next_line (
    line_id TEXT PRIMARY KEY, visit_id TEXT NOT NULL, queue_id TEXT NOT NULL, ordinal INTEGER NOT NULL,
    station_id TEXT NOT NULL, plan_version_id TEXT NOT NULL, task_id TEXT NOT NULL REFERENCES task,
    station_no INTEGER NOT NULL, original_version INTEGER NOT NULL, baseline_package TEXT,
    state TEXT NOT NULL CHECK (state IN ('waiting','connecting','recording','review','accepted','rejected','failed')),
    leg TEXT NOT NULL DEFAULT 'DL', UNIQUE(queue_id,station_id,leg), UNIQUE(visit_id,ordinal),
    FOREIGN KEY(queue_id,visit_id) REFERENCES queue_visit(queue_id,visit_id) ON DELETE CASCADE,
    FOREIGN KEY(plan_version_id,station_id) REFERENCES plan_station
) STRICT;
INSERT INTO next_line SELECT *, 'DL' FROM queue_line;
CREATE TEMP TABLE old_attempts AS SELECT * FROM queue_attempt;
DROP TABLE queue_attempt;
DROP TABLE queue_line;
ALTER TABLE next_line RENAME TO queue_line;
CREATE INDEX queue_line_task ON queue_line(task_id);
CREATE TABLE queue_attempt (
    attempt_id TEXT PRIMARY KEY, line_id TEXT NOT NULL REFERENCES queue_line ON DELETE CASCADE,
    operator_id TEXT NOT NULL REFERENCES operator, session_id TEXT UNIQUE REFERENCES session, run_id TEXT UNIQUE REFERENCES run,
    started_at INTEGER NOT NULL, ended_at INTEGER, stage TEXT NOT NULL, failure TEXT, placement TEXT NOT NULL
) STRICT;
CREATE INDEX attempt_line ON queue_attempt(line_id,attempt_id);
CREATE UNIQUE INDEX queue_active_attempt ON queue_attempt((1)) WHERE ended_at IS NULL;
INSERT INTO queue_attempt SELECT * FROM old_attempts;
DROP TABLE old_attempts;
