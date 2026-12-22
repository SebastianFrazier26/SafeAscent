"""The scorer role (daily scores, owner Q1 2026-12-22): used only by the worker; reads what the nightly job
scores with, writes only the daily tables and forecast rows. Prod order: Phase 2 roles and grants -> upgrade
head -> trainer_login_phase3.sql -> grants_phase3.sql -> create_role_scorer.sql -> grants_daily_scores.sql
-> verify scripts."""

from tests.pgtest import requires_pg
from tests.test_migrations import (
    PASSWORDS,
    ROLES_DIR,
    _as,
    _denied,
    _fetch_row,
    _psql,
    _require_psql,
    _role_url,
    fresh_db,  # noqa: F401  (fixture)
    role_cleanup,  # noqa: F401  (fixture)
)
from tests.test_roles_phase3 import VERIFY_PHASE3, _phase3

pytestmark = requires_pg
CREATE_SCORER = ROLES_DIR / "create_role_scorer.sql"
GRANTS_DAILY = ROLES_DIR / "grants_daily_scores.sql"
VERIFY_DAILY = ROLES_DIR / "verify_roles_daily.sql"
SCORER_PASSWORD = "s" * 40


def test_scorer_writes_only_daily_tables_and_every_verify_passes(role_cleanup, fresh_db):  # noqa: F811
    _require_psql()
    owner, _trainer = _phase3(fresh_db)
    created = _psql(owner, CREATE_SCORER, {"SCORER_PASSWORD": SCORER_PASSWORD})
    assert created.returncode == 0, created.stderr
    assert SCORER_PASSWORD not in created.stdout + created.stderr
    again = _psql(owner, CREATE_SCORER, {"SCORER_PASSWORD": SCORER_PASSWORD})
    assert again.returncode != 0 and "already exists" in again.stderr
    for _ in range(2):  # idempotent
        grants = _psql(owner, GRANTS_DAILY, {})
        assert grants.returncode == 0, grants.stderr
    stored = _fetch_row(fresh_db, "SELECT rolpassword, rolconnlimit FROM pg_authid WHERE rolname = 'scorer'")
    assert str(stored[0]).startswith("SCRAM-SHA-256$") and stored[1] == 4

    scorer = _role_url(fresh_db, "scorer", SCORER_PASSWORD)
    for rel in ("model.registry", "model.route_scores", "model.condition_models", "model.condition_factors",
                "public.cell_climatology", "model.daily_runs", "model.route_daily_scores", "model.route_weekly_scores",
                "public.forecast_cell_extras", "public.cell_daily_conditions"):
        _as(scorer, f"SELECT count(*) FROM {rel}")
    _as(scorer, "SELECT route_id, grid_bucket, point_key, lithology, elevation_m FROM route_static_features")
    _as(scorer, "SELECT point_key, tz FROM feature_points")
    _as(scorer, "UPDATE model.daily_runs SET note = note WHERE false")
    _as(scorer, "DELETE FROM model.route_daily_scores WHERE false")
    _as(scorer, "UPDATE cell_daily_conditions SET tmax = tmax WHERE false")
    for sql in ("SELECT count(*) FROM accidents", "SELECT count(*) FROM accidents_clean",
                "SELECT count(*) FROM internal.exposure_index", "SELECT aspect_deg FROM route_static_features",
                "DELETE FROM cell_daily_conditions WHERE false", "UPDATE model.route_daily_scores SET cm = cm WHERE false",
                "DELETE FROM model.route_weekly_scores WHERE false",
                "UPDATE model.route_weekly_scores SET cm_max = cm_max WHERE false",
                "INSERT INTO model.condition_factors SELECT * FROM model.condition_factors WHERE false",
                "UPDATE model.registry SET status = status WHERE false", "DELETE FROM model.route_scores WHERE false",
                "CREATE TABLE model.nope (x int)", "CREATE TABLE public.nope (x int)"):
        _denied(scorer, sql)
    # The ERA5 guard (0018 trigger): scorer writes forecast and stopgap rows, never an ERA5 row.
    _as(owner, "SET ROLE migrator; INSERT INTO cell_daily_conditions (grid_bucket, tz, date, tmax, record_kind, "
               "is_forecast, source) VALUES (1, 'America/Denver', '2026-01-01', 1, 'era5', false, "
               "'open_meteo_archive'); RESET ROLE")
    fc = ("INSERT INTO cell_daily_conditions (grid_bucket, tz, date, tmax, record_kind, is_forecast, source) VALUES "
          "(1, 'America/Denver', '{d}', 2, '{k}', {f}, '{s}')")
    _as(scorer, fc.format(d="2026-07-01", k="forecast", f="true", s="open_meteo_forecast"))
    _as(scorer, "UPDATE cell_daily_conditions SET tmax = 3 WHERE date = '2026-07-01'")
    _denied(scorer, fc.format(d="2026-07-02", k="era5", f="false", s="open_meteo_archive"))
    _denied(scorer, fc.format(d="2026-07-03", k="stopgap", f="false", s="open_meteo_archive"))
    _denied(scorer, "UPDATE cell_daily_conditions SET tmax = 9 WHERE date = '2026-01-01'")
    _denied(scorer, "UPDATE cell_daily_conditions SET record_kind = 'era5', is_forecast = false, "
                    "source = 'open_meteo_archive' WHERE date = '2026-07-01'")
    # Grant level (owner ruling 2026-12-22): no key-column UPDATE, no other jobs' columns, no DELETE/TRUNCATE.
    _denied(scorer, "UPDATE cell_daily_conditions SET date = date WHERE false")
    _denied(scorer, "UPDATE cell_daily_conditions SET grid_bucket = grid_bucket WHERE false")
    _denied(scorer, "UPDATE cell_daily_conditions SET nws_alert_codes = nws_alert_codes WHERE false")
    _denied(scorer, "INSERT INTO cell_daily_conditions (grid_bucket, tz, date, aqi, record_kind, is_forecast, source) "
                    "VALUES (1, 'America/Denver', '2026-07-09', 5, 'forecast', true, 'open_meteo_forecast')")
    _denied(scorer, "DELETE FROM cell_daily_conditions WHERE false")
    _denied(scorer, "TRUNCATE cell_daily_conditions")
    # The real nightly upsert still works: a forecast row inserted, then superseded by a stopgap re-fetch.
    from app.pipelines.cell_conditions import _UPSERT_TAIL, _COLUMNS
    up = (f"INSERT INTO cell_daily_conditions ({', '.join(_COLUMNS)}, fetched_at, run_id) VALUES "
          "(1, 'America/Denver', '{d}', 3, 1, 0, 0, 2, 4, false, '{k}', {f}, 'best_match', 'open_meteo_forecast', "
          "now(), NULL) " + _UPSERT_TAIL)
    _as(scorer, up.format(d="2026-07-05", k="forecast", f="true"))
    _as(scorer, up.format(d="2026-07-05", k="stopgap", f="false"))
    # ...and the same upsert against the ERA5 day is a no-op (precedence), never an error or an overwrite.
    _as(scorer, up.format(d="2026-01-01", k="forecast", f="true"))
    assert tuple(_fetch_row(fresh_db, "SELECT record_kind, tmax FROM cell_daily_conditions WHERE date = '2026-01-01'")) == \
        ("era5", 1.0)
    _as(scorer, "SELECT grid_bucket, month, ref_elevation_m FROM cell_climate_normals")
    _denied(scorer, "SELECT tmax_mean FROM cell_climate_normals")
    app = _role_url(fresh_db, "app", PASSWORDS["app"])
    _as(app, "SELECT count(*) FROM model.daily_runs; SELECT count(*) FROM model.route_daily_scores; "
             "SELECT count(*) FROM model.route_weekly_scores; SELECT count(*) FROM forecast_cell_extras")
    _denied(app, "DELETE FROM model.route_daily_scores WHERE false")

    for script in (VERIFY_DAILY, VERIFY_PHASE3, ROLES_DIR / "verify_roles.sql", ROLES_DIR / "verify_roles_phase2.sql"):
        verify = _psql(owner, script, {})
        assert verify.returncode == 0, f"{script.name}: {verify.stdout}{verify.stderr}"
    assert "ALL DAILY SCORES ROLE CHECKS PASSED" in _psql(owner, VERIFY_DAILY, {}).stdout


def test_verify_daily_catches_a_stray_grant(role_cleanup, fresh_db):  # noqa: F811
    _require_psql()
    owner, _ = _phase3(fresh_db)
    assert _psql(owner, CREATE_SCORER, {"SCORER_PASSWORD": SCORER_PASSWORD}).returncode == 0
    assert _psql(owner, GRANTS_DAILY, {}).returncode == 0
    _as(owner, "SET ROLE migrator; GRANT DELETE ON model.route_weekly_scores TO scorer; RESET ROLE")
    verify = _psql(owner, VERIFY_DAILY, {})
    assert verify.returncode != 0 and "scorer table privileges match the allowlist on model.route_weekly_scores" in (
        verify.stdout + verify.stderr)
    # grants_daily_scores.sql narrows it again.
    assert _psql(owner, GRANTS_DAILY, {}).returncode == 0
    assert _psql(owner, VERIFY_DAILY, {}).returncode == 0
