-- Keep the original run IDs, segment IDs, asset bindings and sample metadata.
-- The first lane is the existing receiver. An additional lane shares its round.
CREATE TABLE iq_segment_lanes (
    run_id TEXT NOT NULL REFERENCES iq_run, round_no INTEGER NOT NULL CHECK(round_no>0),
    segment_id TEXT UNIQUE NOT NULL, asset_id TEXT NOT NULL REFERENCES asset,
    metadata TEXT NOT NULL, quality TEXT NOT NULL, error TEXT, created_at INTEGER NOT NULL,
    lane INTEGER NOT NULL DEFAULT 1 CHECK(lane>0),
    PRIMARY KEY(run_id,round_no,lane)
) STRICT;
INSERT INTO iq_segment_lanes
    SELECT run_id,round_no,segment_id,asset_id,metadata,quality,error,created_at,1
    FROM iq_segment;
DROP TABLE iq_segment;
ALTER TABLE iq_segment_lanes RENAME TO iq_segment;
