ALTER TABLE session ADD COLUMN lease_until INTEGER;
ALTER TABLE session ADD COLUMN fault TEXT;
CREATE TABLE node_command (
    command_id TEXT PRIMARY KEY, command_no INTEGER NOT NULL, node_id TEXT NOT NULL REFERENCES node,
    node_instance_id TEXT NOT NULL, hub_epoch TEXT NOT NULL, session_id TEXT NOT NULL REFERENCES session,
    run_id TEXT REFERENCES run, type TEXT NOT NULL, stage TEXT NOT NULL,
    payload TEXT NOT NULL, deadline INTEGER NOT NULL,
    state TEXT NOT NULL CHECK(state IN ('queued','ack','void')),
    result TEXT, created_at INTEGER NOT NULL, answered_at INTEGER,
    UNIQUE(node_id,node_instance_id,command_no)
) STRICT;
CREATE INDEX command_run ON node_command(session_id,run_id,type,stage);
CREATE INDEX command_inbox ON node_command(node_id,node_instance_id,state,command_no);
CREATE TABLE receipt (
    package_id TEXT NOT NULL REFERENCES package, seq INTEGER NOT NULL, tx_us INTEGER NOT NULL,
    item_id TEXT NOT NULL REFERENCES item, PRIMARY KEY(package_id,seq,tx_us,item_id)
) STRICT;
