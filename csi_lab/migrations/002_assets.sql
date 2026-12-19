CREATE TABLE asset (
    asset_id TEXT PRIMARY KEY, sha256 TEXT NOT NULL UNIQUE CHECK(length(sha256)=64),
    size_bytes INTEGER NOT NULL CHECK(size_bytes>=0), relative_path TEXT UNIQUE NOT NULL,
    media_type TEXT NOT NULL, created_at INTEGER NOT NULL
) STRICT;
CREATE TABLE asset_usage (
    asset_id TEXT NOT NULL REFERENCES asset, owner_type TEXT NOT NULL,
    owner_id TEXT NOT NULL, purpose TEXT NOT NULL, name TEXT NOT NULL,
    PRIMARY KEY(asset_id,owner_type,owner_id,purpose)
) STRICT;
CREATE TABLE import_batch (
    batch_id TEXT PRIMARY KEY, hub_uid TEXT NOT NULL, source_hash TEXT NOT NULL,
    created_at INTEGER NOT NULL, summary TEXT NOT NULL
) STRICT;
CREATE TABLE legacy_record (
    legacy_record_id TEXT PRIMARY KEY, batch_id TEXT NOT NULL REFERENCES import_batch,
    hub_uid TEXT NOT NULL, point_id INTEGER NOT NULL, task_id INTEGER NOT NULL,
    source_status TEXT NOT NULL CHECK(source_status IN ('review','saved')),
    source_hash TEXT NOT NULL, archive_asset_id TEXT NOT NULL REFERENCES asset,
    manifest_asset_id TEXT NOT NULL REFERENCES asset, group_key TEXT NOT NULL,
    state TEXT NOT NULL DEFAULT 'unverified',
    UNIQUE(hub_uid,point_id)
) STRICT;
CREATE INDEX legacy_group ON legacy_record(hub_uid,task_id,group_key);
CREATE TABLE legacy_map (
    legacy_record_id TEXT NOT NULL REFERENCES legacy_record,
    target_type TEXT NOT NULL, part TEXT NOT NULL, target_id TEXT NOT NULL,
    PRIMARY KEY(legacy_record_id,target_type,part)
) STRICT;
