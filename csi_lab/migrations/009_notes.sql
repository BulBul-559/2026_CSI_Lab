CREATE TABLE annotation (
    annotation_id TEXT PRIMARY KEY,
    package_id TEXT NOT NULL REFERENCES package,
    prior_annotation_id TEXT REFERENCES annotation,
    role TEXT, xyz_m TEXT, note TEXT NOT NULL,
    operator_id TEXT NOT NULL REFERENCES operator,client_id TEXT NOT NULL REFERENCES client,
    display_name TEXT NOT NULL, created_at INTEGER NOT NULL
) STRICT;
CREATE INDEX annotation_package ON annotation(package_id,annotation_id);
CREATE TABLE quality_work (
    work_id TEXT NOT NULL REFERENCES work,quality_id TEXT NOT NULL REFERENCES quality,
    PRIMARY KEY(work_id,quality_id)
) STRICT;
