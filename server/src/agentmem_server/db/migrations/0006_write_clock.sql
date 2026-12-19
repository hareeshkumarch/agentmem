ALTER TABLE facts ALTER COLUMN recorded_at SET DEFAULT clock_timestamp();
ALTER TABLE facts ALTER COLUMN last_confirmed_at SET DEFAULT clock_timestamp();
ALTER TABLE operations ALTER COLUMN at SET DEFAULT clock_timestamp();
ALTER TABLE reads ALTER COLUMN at SET DEFAULT clock_timestamp();
