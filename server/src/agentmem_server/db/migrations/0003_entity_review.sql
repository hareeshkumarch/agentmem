ALTER TABLE entities ADD COLUMN merged_into uuid REFERENCES entities (id) ON DELETE SET NULL;
CREATE INDEX entities_merged_idx ON entities (merged_into) WHERE merged_into IS NOT NULL;

CREATE TABLE entity_candidates (
    entity_id uuid NOT NULL REFERENCES entities (id) ON DELETE CASCADE,
    candidate_id uuid NOT NULL REFERENCES entities (id) ON DELETE CASCADE,
    method text NOT NULL,
    score double precision NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (entity_id, candidate_id),
    CHECK (entity_id <> candidate_id)
);
CREATE INDEX entity_candidates_candidate_idx ON entity_candidates (candidate_id);
