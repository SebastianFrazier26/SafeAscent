-- DRAFT, pending owner question Q1 (spec docs/superpowers/specs/2026-12-22-daily-scores.md). Not run by any
-- runbook and not checked by a verify script yet. Option (a): a scorer role for the nightly daily-scores job,
-- its credential only on the celery-worker service. Run as the owner after 0015, after grants_phase3.sql
-- (which revokes everything in schema model from app, so the app SELECT below must follow it).
-- The role itself is created like the others (owner SQL, password via \getenv, never the Neon console).
\set ON_ERROR_STOP on

BEGIN;
SET ROLE migrator;

GRANT USAGE ON SCHEMA public, model TO scorer;
-- Reads: the active version, its month rows, and each route's cell and lithology.
GRANT SELECT ON model.registry, model.route_scores TO scorer;
GRANT SELECT (route_id, grid_bucket, point_key, lithology) ON public.route_static_features TO scorer;
GRANT SELECT (point_key, tz) ON public.feature_points TO scorer;
-- Writes: forecast and stopgap rows through cell_conditions.upsert_rows (its ON CONFLICT needs SELECT,
-- INSERT, UPDATE); no DELETE, so the 3-year prune and ERA5 stay ingest's.
GRANT SELECT, INSERT, UPDATE ON public.cell_daily_conditions TO scorer;
GRANT SELECT, INSERT, UPDATE, DELETE ON public.forecast_cell_extras TO scorer;
GRANT SELECT, INSERT, UPDATE, DELETE ON model.daily_runs, model.route_daily_scores TO scorer;

GRANT SELECT ON model.daily_runs, model.route_daily_scores TO app, analyst;
GRANT SELECT ON public.forecast_cell_extras TO app, analyst;

RESET ROLE;
COMMIT;
