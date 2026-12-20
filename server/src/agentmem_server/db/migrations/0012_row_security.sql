CREATE FUNCTION agentmem_current_project() RETURNS uuid
    LANGUAGE sql STABLE PARALLEL SAFE
    AS $$ SELECT nullif(current_setting('agentmem.project_id', true), '')::uuid $$;

CREATE FUNCTION agentmem_is_system() RETURNS boolean
    LANGUAGE sql STABLE PARALLEL SAFE
    AS $$ SELECT coalesce(current_setting('agentmem.system', true), '') = 'on' $$;

ALTER TABLE episodes ADD COLUMN project_id uuid;
UPDATE episodes e SET project_id = s.project_id FROM scopes s WHERE s.id = e.scope_id;
ALTER TABLE entities ADD COLUMN project_id uuid;
UPDATE entities e SET project_id = s.project_id FROM scopes s WHERE s.id = e.scope_id;
ALTER TABLE entity_aliases ADD COLUMN project_id uuid;
UPDATE entity_aliases a SET project_id = s.project_id FROM scopes s WHERE s.id = a.scope_id;
ALTER TABLE entity_embeddings ADD COLUMN project_id uuid;
UPDATE entity_embeddings x SET project_id = e.project_id FROM entities e WHERE e.id = x.entity_id;
ALTER TABLE fact_embeddings ADD COLUMN project_id uuid;
UPDATE fact_embeddings x SET project_id = f.project_id FROM facts f WHERE f.id = x.fact_id;
ALTER TABLE fact_sources ADD COLUMN project_id uuid;
UPDATE fact_sources x SET project_id = f.project_id FROM facts f WHERE f.id = x.fact_id;
ALTER TABLE entity_candidates ADD COLUMN project_id uuid;
UPDATE entity_candidates x SET project_id = e.project_id FROM entities e WHERE e.id = x.entity_id;

ALTER TABLE scopes ADD CONSTRAINT scopes_id_project_key UNIQUE (id, project_id);
ALTER TABLE episodes ADD CONSTRAINT episodes_id_project_key UNIQUE (id, project_id);
ALTER TABLE entities ADD CONSTRAINT entities_id_project_key UNIQUE (id, project_id);
ALTER TABLE facts ADD CONSTRAINT facts_id_project_key UNIQUE (id, project_id);

ALTER TABLE episodes
    ALTER COLUMN project_id SET NOT NULL,
    ADD FOREIGN KEY (scope_id, project_id) REFERENCES scopes (id, project_id) ON DELETE CASCADE;
ALTER TABLE entities
    ALTER COLUMN project_id SET NOT NULL,
    ADD FOREIGN KEY (scope_id, project_id) REFERENCES scopes (id, project_id) ON DELETE CASCADE;
ALTER TABLE entity_aliases
    ALTER COLUMN project_id SET NOT NULL,
    ADD FOREIGN KEY (entity_id, project_id) REFERENCES entities (id, project_id) ON DELETE CASCADE,
    ADD FOREIGN KEY (scope_id, project_id) REFERENCES scopes (id, project_id) ON DELETE CASCADE;
ALTER TABLE entity_embeddings
    ALTER COLUMN project_id SET NOT NULL,
    ADD FOREIGN KEY (entity_id, project_id) REFERENCES entities (id, project_id) ON DELETE CASCADE;
ALTER TABLE fact_embeddings
    ALTER COLUMN project_id SET NOT NULL,
    ADD FOREIGN KEY (fact_id, project_id) REFERENCES facts (id, project_id) ON DELETE CASCADE;
ALTER TABLE fact_sources
    ALTER COLUMN project_id SET NOT NULL,
    ADD FOREIGN KEY (fact_id, project_id) REFERENCES facts (id, project_id) ON DELETE CASCADE,
    ADD FOREIGN KEY (episode_id, project_id) REFERENCES episodes (id, project_id) ON DELETE CASCADE;
ALTER TABLE entity_candidates
    ALTER COLUMN project_id SET NOT NULL,
    ADD FOREIGN KEY (entity_id, project_id) REFERENCES entities (id, project_id) ON DELETE CASCADE,
    ADD FOREIGN KEY (candidate_id, project_id) REFERENCES entities (id, project_id) ON DELETE CASCADE;
ALTER TABLE facts
    ADD FOREIGN KEY (scope_id, project_id) REFERENCES scopes (id, project_id) ON DELETE CASCADE,
    ADD FOREIGN KEY (subject_id, project_id) REFERENCES entities (id, project_id) ON DELETE CASCADE,
    ADD FOREIGN KEY (object_entity_id, project_id) REFERENCES entities (id, project_id) ON DELETE CASCADE;
ALTER TABLE operations
    ADD FOREIGN KEY (scope_id, project_id) REFERENCES scopes (id, project_id) ON DELETE CASCADE;
ALTER TABLE reads
    ADD FOREIGN KEY (scope_id, project_id) REFERENCES scopes (id, project_id) ON DELETE CASCADE;

DO $$
DECLARE
    tenant_table text;
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'agentmem_app') THEN
        CREATE ROLE agentmem_app NOLOGIN NOBYPASSRLS;
    END IF;
    FOREACH tenant_table IN ARRAY ARRAY[
        'scopes', 'episodes', 'entities', 'entity_aliases', 'entity_embeddings', 'entity_candidates',
        'predicates', 'predicate_embeddings', 'facts', 'fact_embeddings', 'fact_sources', 'operations',
        'reads', 'erasures', 'tombstones', 'erase_fences', 'idempotency_keys', 'jobs', 'runs',
        'project_policies', 'rate_buckets'
    ] LOOP
        EXECUTE format(
            'ALTER TABLE %I ALTER COLUMN project_id SET DEFAULT agentmem_current_project()', tenant_table
        );
        EXECUTE format('ALTER TABLE %I ENABLE ROW LEVEL SECURITY', tenant_table);
        EXECUTE format('ALTER TABLE %I FORCE ROW LEVEL SECURITY', tenant_table);
        EXECUTE format(
            'CREATE POLICY project_isolation ON %I '
            'USING (project_id = agentmem_current_project() OR agentmem_is_system()) '
            'WITH CHECK (project_id = agentmem_current_project() OR agentmem_is_system())',
            tenant_table
        );
    END LOOP;
END
$$;

GRANT agentmem_app TO CURRENT_USER;
GRANT USAGE ON SCHEMA public TO agentmem_app;
GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO agentmem_app;
GRANT USAGE, SELECT, UPDATE ON ALL SEQUENCES IN SCHEMA public TO agentmem_app;
ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO agentmem_app;
ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT USAGE, SELECT, UPDATE ON SEQUENCES TO agentmem_app;

CREATE INDEX fact_embeddings_project_model_idx ON fact_embeddings (project_id, model);
CREATE INDEX entity_embeddings_project_model_idx ON entity_embeddings (project_id, model);
