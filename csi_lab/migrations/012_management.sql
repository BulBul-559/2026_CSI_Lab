-- Editable labels and notes are independent of the immutable measurement files.
ALTER TABLE task ADD COLUMN name TEXT NOT NULL DEFAULT '';
ALTER TABLE package ADD COLUMN note TEXT NOT NULL DEFAULT '';
ALTER TABLE item ADD COLUMN note TEXT NOT NULL DEFAULT '';
ALTER TABLE item ADD COLUMN version INTEGER NOT NULL DEFAULT 1;

CREATE INDEX usage_owner ON asset_usage(owner_type,owner_id);
CREATE INDEX chunk_asset ON chunk(asset_id);
CREATE INDEX session_task ON session(task_id);
CREATE INDEX selection_package ON selection(package_id);
CREATE INDEX run_previous ON run(previous_package_id);
CREATE INDEX package_previous ON package(previous_package_id);

-- A crash between commit and unlink must never leave a live reference dangling.
CREATE TABLE file_cleanup (
    relative_path TEXT PRIMARY KEY
) STRICT;
