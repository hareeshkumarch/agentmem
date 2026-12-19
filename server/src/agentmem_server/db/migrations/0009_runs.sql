CREATE TABLE runs (
    project_id uuid NOT NULL REFERENCES projects (id) ON DELETE CASCADE,
    run_id text NOT NULL CHECK (length(run_id) BETWEEN 1 AND 200),
    parent_run_id text CHECK (parent_run_id IS NULL OR parent_run_id <> run_id),
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY (project_id, run_id)
);
CREATE INDEX runs_parent_idx ON runs (project_id, parent_run_id) WHERE parent_run_id IS NOT NULL;

INSERT INTO runs (project_id, run_id)
SELECT DISTINCT project_id, run_id FROM operations WHERE run_id IS NOT NULL
UNION SELECT DISTINCT project_id, run_id FROM reads WHERE run_id IS NOT NULL
ON CONFLICT DO NOTHING;

ALTER TABLE jobs ADD COLUMN parent_run_id text;
