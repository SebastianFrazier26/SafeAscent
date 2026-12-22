-- Read-only exact-privilege checks for the scorer role (daily scores, spec 2026-12-22). Exits non-zero on any
-- failure. Run as the owner after grants_daily_scores.sql, alongside verify_roles_phase3.sql.
\set ON_ERROR_STOP on

CREATE TEMP TABLE role_checks (check_name text PRIMARY KEY, ok boolean NOT NULL);

-- Table-level allowlist; column-level grants are checked separately below.
CREATE TEMP TABLE scorer_privs (tbl text, priv text);
INSERT INTO scorer_privs
SELECT t, 'SELECT' FROM unnest(ARRAY['model.registry', 'model.route_scores', 'model.condition_models',
  'model.condition_factors', 'public.cell_climatology', 'public.cell_daily_conditions', 'public.forecast_cell_extras',
  'model.daily_runs', 'model.route_daily_scores', 'model.route_weekly_scores']) AS t;
INSERT INTO scorer_privs VALUES
  ('public.forecast_cell_extras', 'INSERT'), ('public.forecast_cell_extras', 'UPDATE'),
  ('public.forecast_cell_extras', 'DELETE'),
  ('model.daily_runs', 'INSERT'), ('model.daily_runs', 'UPDATE'), ('model.daily_runs', 'DELETE'),
  ('model.route_daily_scores', 'INSERT'), ('model.route_daily_scores', 'DELETE'),
  ('model.route_weekly_scores', 'INSERT');
CREATE TEMP TABLE scorer_cols (tbl text, col text);
INSERT INTO scorer_cols VALUES
  ('public.route_static_features', 'route_id'), ('public.route_static_features', 'grid_bucket'),
  ('public.route_static_features', 'point_key'), ('public.route_static_features', 'lithology'),
  ('public.route_static_features', 'elevation_m'), ('public.feature_points', 'point_key'),
  ('public.feature_points', 'tz'), ('public.cell_climate_normals', 'grid_bucket'),
  ('public.cell_climate_normals', 'month'), ('public.cell_climate_normals', 'ref_elevation_m');

-- cell_daily_conditions writes are column-level only (owner ruling 2026-12-22, grants_daily_scores.sql).
CREATE TEMP TABLE scorer_write_cols (priv text, col text);
INSERT INTO scorer_write_cols
SELECT 'INSERT', c FROM unnest(ARRAY['grid_bucket', 'tz', 'date', 'tmax', 'tmin', 'precip_mm', 'snowfall_cm',
  'wind_max_ms', 'gust_max_ms', 'freeze_thaw', 'record_kind', 'is_forecast', 'model', 'source', 'fetched_at',
  'run_id']) AS c
UNION ALL
SELECT 'UPDATE', c FROM unnest(ARRAY['tmax', 'tmin', 'precip_mm', 'snowfall_cm', 'wind_max_ms', 'gust_max_ms',
  'freeze_thaw', 'record_kind', 'is_forecast', 'model', 'source', 'fetched_at', 'run_id']) AS c;

CREATE TEMP TABLE rels AS
SELECT c.oid, n.nspname || '.' || c.relname AS tbl, n.nspname AS schema, c.relkind
FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
WHERE n.nspname IN ('public', 'internal', 'model') AND c.relkind IN ('r', 'p', 'v', 'm', 'S')
  AND NOT EXISTS (SELECT 1 FROM pg_depend d WHERE d.classid = 'pg_class'::regclass AND d.objid = c.oid AND d.deptype = 'e');

INSERT INTO role_checks VALUES
  ('scorer exists and can log in', coalesce((SELECT rolcanlogin FROM pg_roles WHERE rolname = 'scorer'), false)),
  ('scorer is not a superuser and cannot create roles or databases',
     coalesce((SELECT NOT (rolsuper OR rolcreaterole OR rolcreatedb) FROM pg_roles WHERE rolname = 'scorer'), false)),
  ('scorer has USAGE on public and model', has_schema_privilege('scorer', 'public', 'USAGE')
                                          AND has_schema_privilege('scorer', 'model', 'USAGE')),
  ('scorer has no USAGE on internal', NOT has_schema_privilege('scorer', 'internal', 'USAGE')),
  ('scorer cannot CREATE anywhere', NOT (has_schema_privilege('scorer', 'public', 'CREATE')
                                        OR has_schema_privilege('scorer', 'model', 'CREATE')
                                        OR has_schema_privilege('scorer', 'internal', 'CREATE'))),
  ('scorer is a member of no role', NOT EXISTS (SELECT 1 FROM pg_auth_members WHERE member = to_regrole('scorer'))),
  ('scorer ERA5 guard trigger exists and is enabled',
     EXISTS (SELECT 1 FROM pg_trigger WHERE tgname = 'cell_daily_conditions_scorer_guard'
             AND tgrelid = 'public.cell_daily_conditions'::regclass AND tgenabled = 'O')),
  ('scorer connection limit is 4', coalesce((SELECT rolconnlimit = 4 FROM pg_roles WHERE rolname = 'scorer'), false)),
  ('no default privileges grant scorer anything',
     NOT EXISTS (SELECT 1 FROM pg_default_acl d CROSS JOIN LATERAL aclexplode(d.defaclacl) a
                 WHERE a.grantee = to_regrole('scorer')));

INSERT INTO role_checks
SELECT 'scorer allowlist relation exists: ' || t, EXISTS (SELECT 1 FROM rels WHERE tbl = t)
FROM (SELECT tbl AS t FROM scorer_privs UNION SELECT tbl FROM scorer_cols) e;

-- Table-level privileges exactly the allowlist on every relation.
WITH privs AS (
  SELECT r.tbl, p.priv, has_table_privilege('scorer', r.oid, p.priv) AS held
  FROM rels r
  CROSS JOIN unnest(ARRAY['SELECT', 'INSERT', 'UPDATE', 'DELETE', 'TRUNCATE', 'REFERENCES', 'TRIGGER']) AS p(priv)
  WHERE r.relkind <> 'S'
)
INSERT INTO role_checks
SELECT 'scorer table privileges match the allowlist on ' || tbl,
       bool_and(held = EXISTS (SELECT 1 FROM scorer_privs e WHERE e.tbl = privs.tbl AND e.priv = privs.priv))
FROM privs GROUP BY tbl;

-- Column privileges: SELECT on exactly the listed columns where the table is not wholly granted, and no
-- column-level write anywhere.
INSERT INTO role_checks
SELECT 'scorer column SELECT matches the allowlist on ' || r.tbl,
       bool_and(has_column_privilege('scorer', r.oid, a.attname, 'SELECT')
                = (EXISTS (SELECT 1 FROM scorer_cols c WHERE c.tbl = r.tbl AND c.col = a.attname)
                   OR EXISTS (SELECT 1 FROM scorer_privs e WHERE e.tbl = r.tbl AND e.priv = 'SELECT')))
FROM rels r JOIN pg_attribute a ON a.attrelid = r.oid AND a.attnum > 0 AND NOT a.attisdropped
WHERE r.relkind <> 'S'
GROUP BY r.tbl;
INSERT INTO role_checks
SELECT 'scorer has no column-level write on ' || r.tbl,
       NOT EXISTS (SELECT 1 FROM pg_attribute a CROSS JOIN LATERAL aclexplode(a.attacl) x
                   WHERE a.attrelid = r.oid AND x.grantee = to_regrole('scorer') AND x.privilege_type <> 'SELECT')
FROM rels r WHERE r.relkind <> 'S' AND r.tbl <> 'public.cell_daily_conditions';
-- Exactly the listed columns, for each write privilege, on cell_daily_conditions (no key column on UPDATE).
INSERT INTO role_checks
SELECT 'scorer ' || p.priv || ' columns on cell_daily_conditions match the allowlist',
       bool_and(has_column_privilege('scorer', 'public.cell_daily_conditions'::regclass, a.attname, p.priv)
                = EXISTS (SELECT 1 FROM scorer_write_cols w WHERE w.priv = p.priv AND w.col = a.attname))
FROM unnest(ARRAY['INSERT', 'UPDATE', 'REFERENCES']) AS p(priv)
JOIN pg_attribute a ON a.attrelid = 'public.cell_daily_conditions'::regclass AND a.attnum > 0 AND NOT a.attisdropped
GROUP BY p.priv;

INSERT INTO role_checks
SELECT 'scorer has nothing on sequence ' || tbl,
       NOT (has_sequence_privilege('scorer', oid, 'USAGE') OR has_sequence_privilege('scorer', oid, 'SELECT')
            OR has_sequence_privilege('scorer', oid, 'UPDATE'))
FROM rels WHERE relkind = 'S';

SELECT check_name, ok FROM role_checks ORDER BY ok, check_name;

DO $$
DECLARE failed text;
BEGIN
  SELECT string_agg(check_name, '; ') INTO failed FROM role_checks WHERE NOT ok;
  IF failed IS NOT NULL THEN RAISE EXCEPTION 'DAILY SCORES ROLE CHECKS FAILED: %', failed; END IF;
END $$;

\echo 'ALL DAILY SCORES ROLE CHECKS PASSED'
