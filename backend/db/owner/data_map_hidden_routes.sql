-- Owner session, after migration 0016 and before deploying the code that reads map_hidden_routes
-- (runbook docs/runbooks/2026-12-21-0016-map-hidden-routes.md). Hides exactly the routes the map
-- queries excluded by name until 0016: every mp_routes row with either name, case-insensitive.
-- Idempotent. Runs as migrator, which owns the table (app and analyst only read it).
\set ON_ERROR_STOP on
BEGIN;
SET LOCAL ROLE migrator;
INSERT INTO public.map_hidden_routes (mp_route_id, reason)
SELECT mp_route_id, 'bad_coordinates'
FROM public.mp_routes
WHERE lower(name) IN ('itchy bitchy', 'rompin'' with the rattlers')
ON CONFLICT (mp_route_id) DO NOTHING;
SELECT count(*) AS hidden_routes FROM public.map_hidden_routes WHERE reason = 'bad_coordinates';
COMMIT;
