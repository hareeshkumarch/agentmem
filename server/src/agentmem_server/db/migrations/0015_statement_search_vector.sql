SELECT set_config('agentmem.system', 'on', true);

ALTER TABLE facts ADD COLUMN search_vector tsvector GENERATED ALWAYS AS (to_tsvector('simple', statement)) STORED;
CREATE INDEX facts_search_vector_idx ON facts USING gin (search_vector);
DROP INDEX facts_fts_idx;
