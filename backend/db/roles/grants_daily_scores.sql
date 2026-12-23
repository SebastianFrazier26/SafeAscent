-- Daily scores (spec 2026-12-22, owner Q1): the scorer role's grants, idempotent. Run as migrator (or an
-- owner holding SET on migrator) after create_role_scorer.sql, after 0018 and after grants_phase3.sql, then
-- verify_roles_daily.sql. This file, verify_roles_daily.sql and tests/test_roles_daily.py change together.
\set ON_ERROR_STOP on
\set VERBOSITY terse
\set SHOW_CONTEXT never

SELECT pg_has_role(current_user, 'migrator', 'SET') AS can_set_migrator \gset
\if :can_set_migrator
\else
  DO $$ BEGIN RAISE EXCEPTION 'run as migrator, or as an owner with SET on migrator: GRANT migrator TO CURRENT_USER WITH SET TRUE, INHERIT FALSE'; END $$;
\endif

BEGIN;
SET ROLE migrator;

-- Narrow first so a rerun removes stray grants; the allowlist is granted again below.
REVOKE ALL ON ALL TABLES IN SCHEMA public, internal, model FROM scorer;
REVOKE ALL ON ALL SEQUENCES IN SCHEMA public, internal, model FROM scorer;
GRANT USAGE ON SCHEMA public, model TO scorer;
-- Reads: the active model and its month rows, the active conditions model, each route's cell, lithology and
-- elevation, and the cell climatology the factors are defined against.
GRANT SELECT ON model.registry, model.route_scores, model.condition_models, model.condition_factors TO scorer;
GRANT SELECT (route_id, grid_bucket, point_key, lithology, elevation_m) ON public.route_static_features TO scorer;
GRANT SELECT (point_key, tz) ON public.feature_points TO scorer;
GRANT SELECT ON public.cell_climatology TO scorer;
-- The cell elevation training uses, so the lapse correction is the same at serve time.
GRANT SELECT (grid_bucket, month, ref_elevation_m) ON public.cell_climate_normals TO scorer;
-- Writes: forecast and stopgap rows through cell_conditions.upsert_rows. Owner ruling 2026-12-22: the nightly
-- job must not be able to write or overwrite ERA5 history. Grants go as far as grants can: column-level
-- INSERT and UPDATE on exactly the columns upsert_rows writes (never the key columns on UPDATE, never the
-- alert/AQI/SWE/snow-depth columns other jobs own), no DELETE or TRUNCATE. Grants cannot tell an ERA5 row
-- from a forecast row; the row-level part is 0018's trigger cell_daily_conditions_scorer_guard.
GRANT SELECT ON public.cell_daily_conditions TO scorer;
GRANT INSERT (grid_bucket, tz, date, tmax, tmin, precip_mm, snowfall_cm, wind_max_ms, gust_max_ms, freeze_thaw,
  record_kind, is_forecast, model, source, fetched_at, run_id) ON public.cell_daily_conditions TO scorer;
GRANT UPDATE (tmax, tmin, precip_mm, snowfall_cm, wind_max_ms, gust_max_ms, freeze_thaw, record_kind, is_forecast,
  model, source, fetched_at, run_id) ON public.cell_daily_conditions TO scorer;
GRANT SELECT, INSERT, UPDATE, DELETE ON public.forecast_cell_extras TO scorer;
GRANT SELECT, INSERT, UPDATE, DELETE ON model.daily_runs TO scorer;
GRANT SELECT, INSERT, DELETE ON model.route_daily_scores TO scorer;
-- Weekly scores are the long-term record (owner Q6): inserted, never changed or deleted by the job.
GRANT SELECT, INSERT ON model.route_weekly_scores TO scorer;

RESET ROLE;
COMMIT;
\echo 'daily-scores grants applied'
