DO $$
DECLARE
    tenant_table text;
BEGIN
    FOREACH tenant_table IN ARRAY ARRAY[
        'scopes', 'episodes', 'entities', 'entity_aliases', 'entity_alias_trigrams', 'entity_embeddings',
        'entity_candidates', 'predicates', 'predicate_embeddings', 'facts', 'fact_embeddings', 'fact_sources',
        'operations', 'reads', 'erasures', 'tombstones', 'erase_fences', 'idempotency_keys', 'jobs', 'runs',
        'project_policies', 'rate_buckets'
    ] LOOP
        EXECUTE format(
            'ALTER POLICY project_isolation ON %I '
            'USING (project_id = (SELECT agentmem_current_project()) OR (SELECT agentmem_is_system())) '
            'WITH CHECK (project_id = (SELECT agentmem_current_project()) OR (SELECT agentmem_is_system()))',
            tenant_table
        );
    END LOOP;
END
$$;

DROP INDEX entity_alias_trigrams_lookup_idx;
CREATE INDEX entity_alias_trigrams_lookup_idx
    ON entity_alias_trigrams (trigram, scope_id) INCLUDE (project_id, entity_id, alias_norm, trigrams);
