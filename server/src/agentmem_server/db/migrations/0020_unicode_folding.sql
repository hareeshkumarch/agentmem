DELETE FROM entity_aliases AS later
USING entity_aliases AS earlier
WHERE later.entity_id = earlier.entity_id
  AND later.ctid > earlier.ctid
  AND normalize(later.alias_norm, NFKC) = normalize(earlier.alias_norm, NFKC);

UPDATE entity_aliases
SET alias_norm = normalize(alias_norm, NFKC)
WHERE alias_norm IS NOT NFKC NORMALIZED;

SELECT set_config('agentmem.system', 'on', true);

ALTER TABLE facts DROP COLUMN search_vector;
ALTER TABLE facts ADD COLUMN search_vector tsvector
    GENERATED ALWAYS AS (to_tsvector('simple', normalize(statement, NFKC))) STORED;
CREATE INDEX facts_search_vector_idx ON facts USING gin (search_vector);
