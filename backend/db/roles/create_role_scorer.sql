-- Daily scores (spec 2026-12-22, owner Q1): the scorer role, used only by the celery-worker for the nightly
-- daily-scores job. Run once as the database owner after create_roles_phase2.sql, then grants_phase3.sql and
-- grants_daily_scores.sql. Same mechanism as create_roles_phase2.sql: SCORER_PASSWORD comes via \getenv,
-- never argv, and reaches the server as plaintext over verify-full TLS; the server stores SCRAM-SHA-256.
-- Run with psql -X; never with -L (the session log records statements with the password in them).
\set ON_ERROR_STOP on
\set VERBOSITY terse
\set SHOW_CONTEXT never

-- Secret-free, so a rerun stops here instead of sending a CREATE ROLE ... PASSWORD that fails and lands
-- in the server log via log_min_error_statement.
SELECT to_regrole('scorer') IS NULL AS scorer_absent \gset
\if :scorer_absent
\else
  DO $$ BEGIN RAISE EXCEPTION 'scorer already exists; do not rerun create_role_scorer.sql'; END $$;
\endif
SELECT to_regrole('migrator') IS NOT NULL AND to_regrole('trainer') IS NOT NULL AS earlier_roles_ok \gset
\if :earlier_roles_ok
\else
  DO $$ BEGIN RAISE EXCEPTION 'run create_roles.sql and create_roles_phase2.sql first'; END $$;
\endif

-- -e/-a/-b would echo every statement after this point with the password interpolated.
\set ECHO none
\set ECHO_HIDDEN off
\getenv scorer_password SCORER_PASSWORD
\if :{?scorer_password}
\else
  DO $$ BEGIN RAISE EXCEPTION 'SCORER_PASSWORD is not set'; END $$;
\endif

SELECT length(:'scorer_password') >= 32
   AND :'scorer_password' !~ '^SCRAM-SHA-256\$'
   AND :'scorer_password' !~ '^md5[0-9a-f]{32}$' AS password_ok \gset
\if :password_ok
\else
  DO $$ BEGIN RAISE EXCEPTION 'SCORER_PASSWORD must be a plaintext password of at least 32 characters, not a SCRAM or md5 verifier'; END $$;
\endif

-- CONNECTION LIMIT 4: a run holds 2 (its advisory-lock connection and one writer; fetch_all serializes
-- writes), so a redelivered task that exits on the lock and a manual run still fit.
CREATE ROLE scorer LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT CONNECTION LIMIT 4 PASSWORD :'scorer_password';
\echo 'role scorer created'
