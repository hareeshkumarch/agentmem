CREATE EXTENSION IF NOT EXISTS btree_gin;

CREATE INDEX facts_scope_search_idx ON facts USING gin (scope_id, search_vector);
DROP INDEX facts_search_vector_idx;
