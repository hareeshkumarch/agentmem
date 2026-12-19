CREATE TABLE erase_fences (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    erasure_id uuid NOT NULL REFERENCES erasures (id) ON DELETE CASCADE,
    project_id uuid NOT NULL REFERENCES projects (id) ON DELETE CASCADE,
    scope_id uuid NOT NULL,
    kind text NOT NULL CHECK (kind IN ('episode', 'statement', 'claim', 'entity')),
    digest text NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (project_id, scope_id, kind, digest)
);
CREATE INDEX erase_fences_lookup_idx ON erase_fences (project_id, kind, digest);
