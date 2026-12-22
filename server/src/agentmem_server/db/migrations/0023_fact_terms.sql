SELECT set_config('agentmem.system', 'on', true);

CREATE TABLE fact_terms (
    project_id uuid NOT NULL DEFAULT agentmem_current_project(),
    scope_id uuid NOT NULL,
    fact_id uuid NOT NULL,
    term text NOT NULL,
    PRIMARY KEY (fact_id, term),
    FOREIGN KEY (fact_id, project_id) REFERENCES facts (id, project_id) ON DELETE CASCADE
);
CREATE INDEX fact_terms_lookup_idx ON fact_terms (term, scope_id, fact_id) INCLUDE (project_id);

ALTER TABLE fact_terms ENABLE ROW LEVEL SECURITY;
ALTER TABLE fact_terms FORCE ROW LEVEL SECURITY;
CREATE POLICY project_isolation ON fact_terms
    USING (project_id = (SELECT agentmem_current_project()) OR (SELECT agentmem_is_system()))
    WITH CHECK (project_id = (SELECT agentmem_current_project()) OR (SELECT agentmem_is_system()));
GRANT SELECT, INSERT, UPDATE, DELETE ON fact_terms TO agentmem_app;

CREATE FUNCTION agentmem_sync_fact_terms() RETURNS trigger
    LANGUAGE plpgsql
    AS $$
BEGIN
    IF TG_OP = 'UPDATE' THEN
        DELETE FROM fact_terms WHERE fact_id = OLD.id;
    END IF;
    INSERT INTO fact_terms (project_id, scope_id, fact_id, term)
    SELECT NEW.project_id, NEW.scope_id, NEW.id, found.term
    FROM unnest(tsvector_to_array(NEW.search_vector)) AS found (term);
    RETURN NULL;
END
$$;

CREATE TRIGGER facts_terms_inserted
    AFTER INSERT ON facts
    FOR EACH ROW EXECUTE FUNCTION agentmem_sync_fact_terms();
CREATE TRIGGER facts_terms_changed
    AFTER UPDATE OF statement, scope_id ON facts
    FOR EACH ROW EXECUTE FUNCTION agentmem_sync_fact_terms();

INSERT INTO fact_terms (project_id, scope_id, fact_id, term)
SELECT f.project_id, f.scope_id, f.id, found.term
FROM facts f
CROSS JOIN LATERAL unnest(tsvector_to_array(f.search_vector)) AS found (term);

DROP INDEX facts_scope_search_idx;
