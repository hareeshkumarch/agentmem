CREATE TABLE project_policies (
    project_id uuid NOT NULL REFERENCES projects (id) ON DELETE CASCADE,
    version integer NOT NULL CHECK (version >= 1),
    policy jsonb NOT NULL,
    actor text NOT NULL,
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY (project_id, version)
);
