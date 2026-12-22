ALTER TABLE operations DROP CONSTRAINT operations_kind_known;
ALTER TABLE operations ADD CONSTRAINT operations_kind_known CHECK (kind IN ('add', 'backfill', 'close', 'correct', 'hold', 'negate_held', 'negate_unmatched', 'override', 'reinforce', 'reinforce_contested', 'restate', 'retract', 'supersede', 'noop', 'expire', 'erase', 'erase_override', 'episode', 'entity_create', 'entity_merge', 'entity_split', 'entity_rename', 'entity_alias', 'entity_distinct', 'predicate', 'publish', 'policy')) NOT VALID;
ALTER TABLE operations VALIDATE CONSTRAINT operations_kind_known;
