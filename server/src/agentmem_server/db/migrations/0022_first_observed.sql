SELECT set_config('agentmem.system', 'on', true);

ALTER TABLE facts ADD COLUMN first_observed_at timestamptz;

UPDATE facts AS f
SET first_observed_at = seen.first_at
FROM (
    SELECT s.fact_id, min(e.occurred_at) AS first_at
    FROM fact_sources AS s
    JOIN episodes AS e ON e.id = s.episode_id
    GROUP BY s.fact_id
) AS seen
WHERE seen.fact_id = f.id;
