-- Measurements are outside the immutable raw/manifest formats. Historical runs have no trace.
CREATE TABLE run_trace (
    run_id TEXT PRIMARY KEY REFERENCES run ON DELETE CASCADE,
    trace_id TEXT NOT NULL UNIQUE,
    recording_ns INTEGER, draining_ns INTEGER, finalizing_ns INTEGER, committed_ns INTEGER
) STRICT;
CREATE TABLE item_trace (
    item_id TEXT PRIMARY KEY REFERENCES item ON DELETE CASCADE,
    first_ns INTEGER, end_ns INTEGER
) STRICT;
