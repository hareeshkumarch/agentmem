ALTER TABLE operations ADD COLUMN xid xid8 NOT NULL DEFAULT pg_current_xact_id();
CREATE INDEX operations_feed_idx ON operations (project_id, xid, seq);
