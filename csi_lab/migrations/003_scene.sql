CREATE TABLE scene_version (
    scene_version_id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL REFERENCES project, revision_no INTEGER NOT NULL,
    model_asset_id TEXT REFERENCES asset, description TEXT NOT NULL,
    frame TEXT NOT NULL, registration TEXT, conditions TEXT NOT NULL,
    created_at INTEGER NOT NULL,
    UNIQUE(project_id,revision_no)
) STRICT;
CREATE TABLE location (
    location_id TEXT PRIMARY KEY, scene_version_id TEXT NOT NULL REFERENCES scene_version,
    code TEXT NOT NULL, x REAL NOT NULL,y REAL NOT NULL,z REAL NOT NULL,
    reference TEXT NOT NULL, orientation TEXT, note TEXT NOT NULL,
    created_at INTEGER NOT NULL, UNIQUE(scene_version_id,code)
) STRICT;
CREATE TABLE tx_site (
    tx_site_id TEXT PRIMARY KEY, scene_version_id TEXT NOT NULL REFERENCES scene_version,
    code TEXT NOT NULL, x REAL NOT NULL,y REAL NOT NULL,z REAL NOT NULL,
    reference TEXT NOT NULL, orientation TEXT, note TEXT NOT NULL,
    created_at INTEGER NOT NULL, UNIQUE(scene_version_id,code)
) STRICT;
CREATE INDEX location_height ON location(scene_version_id,z,location_id);
