CREATE TABLE dataset (
 dataset_id TEXT PRIMARY KEY, scene_version_id TEXT NOT NULL REFERENCES scene_version,
 name TEXT NOT NULL, spec TEXT NOT NULL, version INTEGER NOT NULL DEFAULT 1,
 operator_id TEXT NOT NULL REFERENCES operator, created_at INTEGER NOT NULL, updated_at INTEGER NOT NULL
) STRICT;
CREATE INDEX dataset_scene ON dataset(scene_version_id, dataset_id);
CREATE TABLE selection (
 dataset_id TEXT NOT NULL REFERENCES dataset, package_id TEXT NOT NULL REFERENCES package,
 review_id TEXT NOT NULL REFERENCES review, round_no INTEGER NOT NULL CHECK(round_no>=1),
 PRIMARY KEY(dataset_id, package_id)
) STRICT;
CREATE TABLE work (
 work_id TEXT PRIMARY KEY, state TEXT NOT NULL CHECK(state IN ('queued','running','failed','cancelled','ready')),
 kind TEXT NOT NULL, total INTEGER NOT NULL, completed INTEGER NOT NULL DEFAULT 0,
 version INTEGER NOT NULL DEFAULT 1, cancel INTEGER NOT NULL DEFAULT 0, error TEXT,
 created_at INTEGER NOT NULL, updated_at INTEGER NOT NULL
) STRICT;
CREATE TABLE release (
 release_id TEXT PRIMARY KEY, work_id TEXT NOT NULL UNIQUE REFERENCES work, dataset_id TEXT NOT NULL REFERENCES dataset,
 revision_no INTEGER NOT NULL, dataset_version INTEGER NOT NULL, validation_hash TEXT NOT NULL,
 completeness TEXT NOT NULL, note TEXT NOT NULL, snapshot TEXT NOT NULL, operator_id TEXT NOT NULL REFERENCES operator,
 created_at INTEGER NOT NULL, size_bytes INTEGER, sha256 TEXT, UNIQUE(dataset_id,revision_no)
) STRICT;
CREATE INDEX accepted_packages ON package(status,run_id);
