SELECT set_config('agentmem.system', 'on', true);

CREATE TABLE entity_alias_trigrams (
    project_id uuid NOT NULL DEFAULT agentmem_current_project(),
    scope_id uuid NOT NULL,
    entity_id uuid NOT NULL,
    alias_norm text NOT NULL,
    trigram text NOT NULL,
    trigrams integer NOT NULL CHECK (trigrams > 0),
    PRIMARY KEY (entity_id, alias_norm, trigram),
    FOREIGN KEY (scope_id, project_id) REFERENCES scopes (id, project_id) ON DELETE CASCADE,
    FOREIGN KEY (entity_id, project_id) REFERENCES entities (id, project_id) ON DELETE CASCADE
);
CREATE INDEX entity_alias_trigrams_lookup_idx
    ON entity_alias_trigrams (trigram, scope_id) INCLUDE (entity_id, alias_norm, trigrams);

ALTER TABLE entity_alias_trigrams ENABLE ROW LEVEL SECURITY;
ALTER TABLE entity_alias_trigrams FORCE ROW LEVEL SECURITY;
CREATE POLICY project_isolation ON entity_alias_trigrams
    USING (project_id = agentmem_current_project() OR agentmem_is_system())
    WITH CHECK (project_id = agentmem_current_project() OR agentmem_is_system());
GRANT SELECT, INSERT, UPDATE, DELETE ON entity_alias_trigrams TO agentmem_app;

CREATE FUNCTION agentmem_sync_alias_trigrams() RETURNS trigger
    LANGUAGE plpgsql
    AS $$
BEGIN
    IF TG_OP IN ('UPDATE', 'DELETE') THEN
        DELETE FROM entity_alias_trigrams WHERE entity_id = OLD.entity_id AND alias_norm = OLD.alias_norm;
    END IF;
    IF TG_OP IN ('INSERT', 'UPDATE') THEN
        INSERT INTO entity_alias_trigrams (project_id, scope_id, entity_id, alias_norm, trigram, trigrams)
        SELECT NEW.project_id, NEW.scope_id, NEW.entity_id, NEW.alias_norm, gram.trigram, cardinality(found.grams)
        FROM (SELECT show_trgm(NEW.alias_norm) AS grams) AS found, unnest(found.grams) AS gram (trigram);
    END IF;
    RETURN NULL;
END
$$;

CREATE TRIGGER entity_aliases_trigrams
    AFTER INSERT OR UPDATE OR DELETE ON entity_aliases
    FOR EACH ROW EXECUTE FUNCTION agentmem_sync_alias_trigrams();

INSERT INTO entity_alias_trigrams (project_id, scope_id, entity_id, alias_norm, trigram, trigrams)
SELECT a.project_id, a.scope_id, a.entity_id, a.alias_norm, gram.trigram, cardinality(found.grams)
FROM entity_aliases a
CROSS JOIN LATERAL (SELECT show_trgm(a.alias_norm) AS grams) AS found
CROSS JOIN LATERAL unnest(found.grams) AS gram (trigram);
