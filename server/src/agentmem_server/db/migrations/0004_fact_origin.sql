CREATE TYPE claim_origin AS ENUM ('stated', 'inferred');
ALTER TABLE facts ADD COLUMN origin claim_origin NOT NULL DEFAULT 'stated';
