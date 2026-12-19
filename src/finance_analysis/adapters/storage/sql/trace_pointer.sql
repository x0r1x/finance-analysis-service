
CREATE TABLE IF NOT EXISTS trace_pointer (
    analysis_id VARCHAR NOT NULL,
    execution_id VARCHAR NOT NULL,
    object_key VARCHAR NOT NULL,
    evidence_complete BOOLEAN NOT NULL,
    dropped_cell_count INTEGER NOT NULL,
    retained_until VARCHAR,
    state VARCHAR NOT NULL DEFAULT 'committed',
    PRIMARY KEY (analysis_id, execution_id)
)
