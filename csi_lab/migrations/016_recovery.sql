-- Keep rows and asset usage in place until an explicit, audited purge.
CREATE TABLE recycle (
 recycle_id TEXT PRIMARY KEY, kind TEXT NOT NULL, entity_id TEXT NOT NULL, origin TEXT NOT NULL,
 summary TEXT NOT NULL, reason TEXT NOT NULL, operator_id TEXT NOT NULL REFERENCES operator,
 created_at INTEGER NOT NULL, expires_at INTEGER NOT NULL, retained INTEGER NOT NULL DEFAULT 0,
 version INTEGER NOT NULL DEFAULT 1, state TEXT NOT NULL CHECK (state IN ('stored','restored','purged')),
 resolved_at INTEGER, resolved_by TEXT REFERENCES operator
) STRICT;
CREATE INDEX recycle_state ON recycle(state,created_at);
CREATE TABLE hidden (
 kind TEXT NOT NULL, entity_id TEXT NOT NULL, recycle_id TEXT NOT NULL REFERENCES recycle,
 PRIMARY KEY (kind,entity_id)
) STRICT;
CREATE INDEX hidden_batch ON hidden(recycle_id);
CREATE INDEX usage_by_owner ON asset_usage(owner_type,owner_id,asset_id);
CREATE TABLE data_protection (
 kind TEXT NOT NULL, entity_id TEXT NOT NULL, reason TEXT NOT NULL, operator_id TEXT NOT NULL REFERENCES operator,
 created_at INTEGER NOT NULL, PRIMARY KEY(kind,entity_id)
) STRICT;
CREATE TABLE saved_filter (
 saved_filter_id TEXT PRIMARY KEY, operator_id TEXT NOT NULL REFERENCES operator,
 name TEXT NOT NULL, spec TEXT NOT NULL, created_at INTEGER NOT NULL, UNIQUE(operator_id,name)
) STRICT;
CREATE VIEW visible_project AS SELECT t.* FROM project t
 WHERE NOT EXISTS(SELECT 1 FROM hidden h WHERE h.kind='project' AND h.entity_id=t.project_id);
CREATE VIEW visible_scene_version AS SELECT t.* FROM scene_version t
 WHERE NOT EXISTS(SELECT 1 FROM hidden h WHERE h.kind='scene_version' AND h.entity_id=t.scene_version_id);
CREATE VIEW visible_job AS SELECT t.* FROM job t
 WHERE NOT EXISTS(SELECT 1 FROM hidden h WHERE h.kind='job' AND h.entity_id=t.job_id);
CREATE VIEW visible_task AS SELECT t.* FROM task t
 WHERE NOT EXISTS(SELECT 1 FROM hidden h WHERE h.kind='task' AND h.entity_id=t.task_id);
CREATE VIEW visible_plan_version AS SELECT t.* FROM plan_version t
 WHERE NOT EXISTS(SELECT 1 FROM hidden h WHERE h.kind='plan_version' AND h.entity_id=t.plan_version_id);
CREATE VIEW visible_station AS SELECT t.* FROM station t
 WHERE NOT EXISTS(SELECT 1 FROM hidden h WHERE h.kind='station' AND h.entity_id=t.station_id);
CREATE VIEW visible_run AS SELECT t.* FROM run t
 WHERE NOT EXISTS(SELECT 1 FROM hidden h WHERE h.kind='run' AND h.entity_id=t.run_id);
CREATE VIEW visible_package AS SELECT t.* FROM package t
 WHERE NOT EXISTS(SELECT 1 FROM hidden h WHERE h.kind='package' AND h.entity_id=t.package_id);
CREATE VIEW visible_item AS SELECT t.* FROM item t
 WHERE NOT EXISTS(SELECT 1 FROM hidden h WHERE h.kind='item' AND h.entity_id=t.item_id);
CREATE VIEW visible_location AS SELECT t.* FROM location t
 WHERE NOT EXISTS(SELECT 1 FROM hidden h WHERE h.kind='location' AND h.entity_id=t.location_id);
CREATE VIEW visible_tx_site AS SELECT t.* FROM tx_site t
 WHERE NOT EXISTS(SELECT 1 FROM hidden h WHERE h.kind='tx_site' AND h.entity_id=t.tx_site_id);
CREATE VIEW visible_dataset AS SELECT t.* FROM dataset t
 WHERE NOT EXISTS(SELECT 1 FROM hidden h WHERE h.kind='dataset' AND h.entity_id=t.dataset_id);
CREATE VIEW visible_queue AS SELECT t.* FROM queue t
 WHERE NOT EXISTS(SELECT 1 FROM hidden h WHERE h.kind='queue' AND h.entity_id=t.queue_id);
CREATE VIEW visible_quality AS SELECT t.* FROM quality t
 WHERE NOT EXISTS(SELECT 1 FROM hidden h WHERE h.kind='quality' AND h.entity_id=t.quality_id);
CREATE VIEW visible_release AS SELECT t.* FROM release t
 WHERE NOT EXISTS(SELECT 1 FROM hidden h WHERE h.kind='release' AND h.entity_id=t.release_id);
