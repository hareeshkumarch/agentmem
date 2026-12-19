CREATE TABLE rate_buckets (
    project_id uuid PRIMARY KEY REFERENCES projects (id) ON DELETE CASCADE,
    tokens double precision NOT NULL,
    updated_at timestamptz NOT NULL
);
