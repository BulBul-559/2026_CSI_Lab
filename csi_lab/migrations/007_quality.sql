CREATE TABLE quality (
    quality_id TEXT PRIMARY KEY, item_id TEXT NOT NULL REFERENCES item,
    manifest_sha256 TEXT NOT NULL, algorithm TEXT NOT NULL, created_at INTEGER NOT NULL,
    metrics TEXT NOT NULL
) STRICT;
CREATE INDEX quality_by_item ON quality(item_id,quality_id);
CREATE TABLE review_quality (
    review_id TEXT NOT NULL REFERENCES review, item_id TEXT NOT NULL REFERENCES item,
    quality_id TEXT NOT NULL REFERENCES quality, PRIMARY KEY(review_id,item_id)
) STRICT;
