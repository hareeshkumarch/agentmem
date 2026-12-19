CREATE EXTENSION IF NOT EXISTS vector;
CREATE EXTENSION IF NOT EXISTS btree_gist;
CREATE EXTENSION IF NOT EXISTS pg_trgm;

CREATE TYPE scope_kind AS ENUM ('project', 'user', 'agent', 'session');
CREATE TYPE episode_kind AS ENUM ('user_message', 'agent_message', 'tool_result', 'document', 'manual');
CREATE TYPE cardinality AS ENUM ('one', 'many');
CREATE TYPE predicate_origin AS ENUM ('declared', 'inferred');
CREATE TYPE fact_status AS ENUM ('asserted', 'contested', 'retracted');
CREATE TYPE end_reason AS ENUM ('superseded', 'expired', 'negated');
CREATE TYPE value_type AS ENUM ('string', 'number', 'boolean', 'date', 'entity');
CREATE TYPE time_precision AS ENUM ('exact', 'day', 'month', 'year', 'episode_time', 'unknown');

CREATE TABLE projects (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    name text NOT NULL UNIQUE CHECK (length(name) > 0),
    created_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE api_keys (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    project_id uuid NOT NULL REFERENCES projects (id) ON DELETE CASCADE,
    key_hash text NOT NULL UNIQUE,
    label text NOT NULL DEFAULT '',
    created_at timestamptz NOT NULL DEFAULT now(),
    revoked_at timestamptz
);

CREATE TABLE scopes (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    project_id uuid NOT NULL REFERENCES projects (id) ON DELETE CASCADE,
    kind scope_kind NOT NULL,
    parent_id uuid REFERENCES scopes (id) ON DELETE CASCADE,
    name text NOT NULL CHECK (length(name) > 0),
    created_at timestamptz NOT NULL DEFAULT now(),
    CHECK ((kind = 'project') = (parent_id IS NULL)),
    UNIQUE NULLS NOT DISTINCT (project_id, parent_id, kind, name)
);
CREATE INDEX scopes_parent_idx ON scopes (parent_id);

CREATE TABLE episodes (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    scope_id uuid NOT NULL REFERENCES scopes (id) ON DELETE CASCADE,
    kind episode_kind NOT NULL,
    author text,
    run_id text,
    step integer CHECK (step IS NULL OR step >= 0),
    content text NOT NULL,
    content_hash text NOT NULL,
    metadata jsonb NOT NULL DEFAULT '{}'::jsonb,
    occurred_at timestamptz NOT NULL,
    recorded_at timestamptz NOT NULL DEFAULT now(),
    redacted_at timestamptz,
    UNIQUE (scope_id, content_hash)
);
CREATE INDEX episodes_run_idx ON episodes (run_id, step);
CREATE INDEX episodes_content_trgm_idx ON episodes USING gin (content gin_trgm_ops);

CREATE TABLE entities (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    scope_id uuid NOT NULL REFERENCES scopes (id) ON DELETE CASCADE,
    name text NOT NULL CHECK (length(name) > 0),
    type text,
    created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX entities_scope_idx ON entities (scope_id);

CREATE TABLE entity_aliases (
    entity_id uuid NOT NULL REFERENCES entities (id) ON DELETE CASCADE,
    scope_id uuid NOT NULL REFERENCES scopes (id) ON DELETE CASCADE,
    alias text NOT NULL,
    alias_norm text NOT NULL CHECK (length(alias_norm) > 0),
    PRIMARY KEY (entity_id, alias_norm)
);
CREATE INDEX entity_aliases_lookup_idx ON entity_aliases (scope_id, alias_norm);
CREATE INDEX entity_aliases_trgm_idx ON entity_aliases USING gin (alias_norm gin_trgm_ops);

CREATE TABLE entity_embeddings (
    entity_id uuid NOT NULL REFERENCES entities (id) ON DELETE CASCADE,
    model text NOT NULL,
    embedding vector NOT NULL,
    PRIMARY KEY (entity_id, model)
);

CREATE TABLE predicates (
    project_id uuid NOT NULL REFERENCES projects (id) ON DELETE CASCADE,
    name text NOT NULL CHECK (length(name) > 0),
    cardinality cardinality NOT NULL,
    ttl interval CHECK (ttl IS NULL OR ttl > interval '0'),
    description text NOT NULL DEFAULT '',
    origin predicate_origin NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (project_id, name)
);

CREATE TABLE predicate_embeddings (
    project_id uuid NOT NULL,
    name text NOT NULL,
    model text NOT NULL,
    embedding vector NOT NULL,
    PRIMARY KEY (project_id, name, model),
    FOREIGN KEY (project_id, name) REFERENCES predicates (project_id, name) ON DELETE CASCADE ON UPDATE CASCADE
);

CREATE TABLE facts (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    lineage_id uuid NOT NULL,
    project_id uuid NOT NULL REFERENCES projects (id) ON DELETE CASCADE,
    scope_id uuid NOT NULL REFERENCES scopes (id) ON DELETE CASCADE,
    subject_id uuid NOT NULL REFERENCES entities (id) ON DELETE CASCADE,
    predicate text NOT NULL,
    cardinality cardinality NOT NULL,
    object_entity_id uuid REFERENCES entities (id) ON DELETE CASCADE,
    object_value jsonb,
    value_type value_type NOT NULL,
    statement text NOT NULL CHECK (length(statement) > 0),
    confidence double precision NOT NULL CHECK (confidence >= 0 AND confidence <= 1),
    trust smallint NOT NULL,
    status fact_status NOT NULL,
    end_reason end_reason,
    valid_from timestamptz,
    valid_to timestamptz,
    valid_from_precision time_precision NOT NULL,
    recorded_at timestamptz NOT NULL DEFAULT now(),
    superseded_at timestamptz,
    superseded_by uuid REFERENCES facts (id) ON DELETE SET NULL,
    last_confirmed_at timestamptz NOT NULL DEFAULT now(),
    reinforcement_count integer NOT NULL DEFAULT 0,
    CHECK ((value_type = 'entity') = (object_entity_id IS NOT NULL)),
    CHECK ((object_entity_id IS NULL) <> (object_value IS NULL)),
    CHECK (valid_to IS NULL OR valid_from IS NULL OR valid_to > valid_from),
    CHECK (superseded_at IS NULL OR superseded_at >= recorded_at),
    CHECK ((end_reason IS NULL) OR (valid_to IS NOT NULL)),
    FOREIGN KEY (project_id, predicate) REFERENCES predicates (project_id, name) ON UPDATE CASCADE
);

ALTER TABLE facts ADD CONSTRAINT one_current_value EXCLUDE USING gist (
    scope_id WITH =,
    subject_id WITH =,
    predicate WITH =,
    tstzrange(valid_from, valid_to) WITH &&
) WHERE (cardinality = 'one' AND status = 'asserted' AND superseded_at IS NULL);

CREATE INDEX facts_lineage_idx ON facts (lineage_id);
CREATE INDEX facts_current_idx ON facts (scope_id, subject_id, predicate) WHERE superseded_at IS NULL;
CREATE INDEX facts_object_entity_idx ON facts (object_entity_id) WHERE object_entity_id IS NOT NULL;
CREATE INDEX facts_recorded_idx ON facts (scope_id, recorded_at);
CREATE INDEX facts_fts_idx ON facts USING gin (to_tsvector('simple', statement));
CREATE INDEX facts_statement_trgm_idx ON facts USING gin (statement gin_trgm_ops);

CREATE TABLE fact_embeddings (
    fact_id uuid NOT NULL REFERENCES facts (id) ON DELETE CASCADE,
    model text NOT NULL,
    embedding vector NOT NULL,
    PRIMARY KEY (fact_id, model)
);

CREATE TABLE fact_sources (
    fact_id uuid NOT NULL REFERENCES facts (id) ON DELETE CASCADE,
    episode_id uuid NOT NULL REFERENCES episodes (id) ON DELETE CASCADE,
    span_start integer,
    span_end integer,
    extractor_version text NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (fact_id, episode_id),
    CHECK ((span_start IS NULL) = (span_end IS NULL)),
    CHECK (span_start IS NULL OR (span_start >= 0 AND span_end > span_start))
);
CREATE INDEX fact_sources_episode_idx ON fact_sources (episode_id);

CREATE TABLE operations (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    seq bigint GENERATED ALWAYS AS IDENTITY UNIQUE,
    project_id uuid NOT NULL REFERENCES projects (id) ON DELETE CASCADE,
    scope_id uuid REFERENCES scopes (id) ON DELETE CASCADE,
    kind text NOT NULL,
    actor text NOT NULL,
    run_id text,
    step integer,
    rule text NOT NULL,
    fact_ids uuid[] NOT NULL DEFAULT '{}',
    payload jsonb NOT NULL DEFAULT '{}'::jsonb,
    at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX operations_project_at_idx ON operations (project_id, at DESC);
CREATE INDEX operations_run_idx ON operations (project_id, run_id, step);
CREATE INDEX operations_fact_ids_idx ON operations USING gin (fact_ids);

CREATE TABLE reads (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    project_id uuid NOT NULL REFERENCES projects (id) ON DELETE CASCADE,
    scope_id uuid NOT NULL REFERENCES scopes (id) ON DELETE CASCADE,
    run_id text,
    step integer,
    query text NOT NULL,
    as_of timestamptz,
    known_at timestamptz,
    returned_fact_ids uuid[] NOT NULL DEFAULT '{}',
    at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX reads_run_idx ON reads (project_id, run_id, step);

CREATE TABLE erasures (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    project_id uuid NOT NULL REFERENCES projects (id) ON DELETE CASCADE,
    scope_id uuid,
    target_kind text NOT NULL,
    target_ref text NOT NULL,
    reason text NOT NULL DEFAULT '',
    verified boolean NOT NULL,
    report jsonb NOT NULL,
    run_id text,
    step integer,
    erased_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE tombstones (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    erasure_id uuid NOT NULL REFERENCES erasures (id) ON DELETE CASCADE,
    project_id uuid NOT NULL REFERENCES projects (id) ON DELETE CASCADE,
    scope_id uuid,
    target_kind text NOT NULL,
    target_id uuid NOT NULL,
    lineage_id uuid,
    subject_id uuid,
    predicate text,
    content_hash text NOT NULL,
    erased_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX tombstones_subject_idx ON tombstones (subject_id);
CREATE INDEX tombstones_lineage_idx ON tombstones (lineage_id);
