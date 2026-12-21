-- Existing Jobs intentionally keep their shared, pre-upgrade scene point sets.
ALTER TABLE job ADD COLUMN independent_layout INTEGER NOT NULL DEFAULT 0
    CHECK (independent_layout IN (0,1));
CREATE INDEX task_transmitter ON task(tx_site_id);
INSERT OR IGNORE INTO asset_usage
    SELECT model_asset_id, 'project', project_id, 'model', ''
    FROM scene_version WHERE model_asset_id IS NOT NULL;

-- Replace UNIQUE(scene_version_id, code) with uniqueness within each layout.
CREATE TABLE location_v10 (
    location_id TEXT PRIMARY KEY, scene_version_id TEXT NOT NULL REFERENCES scene_version,
    code TEXT NOT NULL, x REAL NOT NULL,y REAL NOT NULL,z REAL NOT NULL,
    reference TEXT NOT NULL, orientation TEXT, note TEXT NOT NULL,
    created_at INTEGER NOT NULL, job_id TEXT REFERENCES job,
    sort_order INTEGER NOT NULL CHECK(sort_order > 0)
) STRICT;
INSERT INTO location_v10
    SELECT *, NULL, row_number() OVER (PARTITION BY scene_version_id ORDER BY location_id)
    FROM location;
DROP TABLE location;
ALTER TABLE location_v10 RENAME TO location;
CREATE UNIQUE INDEX location_layout_code ON location(scene_version_id,coalesce(job_id,''),code);
CREATE INDEX location_layout_order ON location(scene_version_id,job_id,sort_order);

-- Replace UNIQUE(scene_version_id, code) with uniqueness within each layout.
CREATE TABLE tx_site_v10 (
    tx_site_id TEXT PRIMARY KEY, scene_version_id TEXT NOT NULL REFERENCES scene_version,
    code TEXT NOT NULL, x REAL NOT NULL,y REAL NOT NULL,z REAL NOT NULL,
    reference TEXT NOT NULL, orientation TEXT, note TEXT NOT NULL,
    created_at INTEGER NOT NULL, job_id TEXT REFERENCES job,
    sort_order INTEGER NOT NULL CHECK(sort_order > 0)
) STRICT;
INSERT INTO tx_site_v10
    SELECT *, NULL, row_number() OVER (PARTITION BY scene_version_id ORDER BY tx_site_id)
    FROM tx_site;
DROP TABLE tx_site;
ALTER TABLE tx_site_v10 RENAME TO tx_site;
CREATE UNIQUE INDEX tx_site_layout_code ON tx_site(scene_version_id,coalesce(job_id,''),code);
CREATE INDEX tx_site_layout_order ON tx_site(scene_version_id,job_id,sort_order);
CREATE INDEX location_height ON location(scene_version_id,z,location_id);
