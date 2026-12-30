-- CSI retains its mandatory single BS. IQ binds zero or more BS in the
-- immutable plan_version.inputs, without introducing placeholder devices.
ALTER TABLE job ADD COLUMN kind TEXT NOT NULL DEFAULT 'csi'
    CHECK(kind IN ('csi','iq'));
CREATE UNIQUE INDEX job_kind ON job(job_id,kind);

CREATE TABLE task_new (
    task_id TEXT PRIMARY KEY, job_id TEXT NOT NULL,
    tx_site_id TEXT REFERENCES tx_site, tx_device_id TEXT REFERENCES device,
    channel INTEGER, mode_id INTEGER, center_hz INTEGER NOT NULL,
    radio TEXT NOT NULL, capture TEXT NOT NULL, quality_policy TEXT NOT NULL, install TEXT NOT NULL,
    combination TEXT NOT NULL, active_plan_version_id TEXT,
    version INTEGER NOT NULL DEFAULT 1, created_at INTEGER NOT NULL, updated_at INTEGER NOT NULL,
    name TEXT NOT NULL DEFAULT '', kind TEXT NOT NULL DEFAULT 'csi',
    CHECK ((kind='csi' AND tx_site_id IS NOT NULL AND tx_device_id IS NOT NULL
            AND channel IS NOT NULL AND mode_id IS NOT NULL)
        OR (kind='iq' AND tx_site_id IS NULL AND tx_device_id IS NULL
            AND channel IS NULL AND mode_id IS NULL)),
    UNIQUE(job_id,combination),
    FOREIGN KEY(job_id,kind) REFERENCES job(job_id,kind),
    FOREIGN KEY(task_id,active_plan_version_id) REFERENCES plan_version(task_id,plan_version_id)
) STRICT;
INSERT INTO task_new SELECT *, 'csi' FROM task;

-- Verify identity before dropping the old copy, in the same transaction.
CREATE TEMP TABLE iq_migration_check (ok INTEGER NOT NULL CHECK(ok=1)) STRICT;
INSERT INTO iq_migration_check SELECT
   (SELECT count(*) FROM task)=(SELECT count(*) FROM task_new)
   AND NOT EXISTS(SELECT task_id FROM task EXCEPT SELECT task_id FROM task_new);
DROP VIEW visible_task;
DROP TABLE task;
ALTER TABLE task_new RENAME TO task;
CREATE INDEX task_transmitter ON task(tx_site_id);
CREATE VIEW visible_task AS SELECT t.* FROM task t
 WHERE NOT EXISTS(SELECT 1 FROM hidden h WHERE h.kind='task' AND h.entity_id=t.task_id);
INSERT INTO iq_migration_check SELECT
    EXISTS(SELECT 1 FROM pragma_index_list('task') WHERE name='task_transmitter')
    AND EXISTS(SELECT 1 FROM pragma_index_list('task') WHERE origin='u' AND "unique"=1);
DROP TABLE iq_migration_check;
