"""Prod order, rehearsed: 0003 → create_roles.sql → create_roles_phase2.sql → migrator
upgrades to head → grants_phase2.sql → verify scripts."""

import argparse
import asyncio
import csv
import os
import re
import subprocess
import uuid
from datetime import date
from pathlib import Path

import asyncpg
import pytest
from alembic import command
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from app.data.repair import activity, dates, dedupe, experience, geocode, legacy_links, review, severity
from app.data.repair import r10_llm as r10_llm_mod
from app.data.repair.checks import record_check
from app.data.repair.framework import LOCATION, Change, run_step
from app.pipelines import accident_facts, cell_conditions, gnis, localday, mp_tick_aggregates, mp_ticks_quarantine
from app.pipelines import exposure
from app.pipelines.validate import ValidationReport
from tests.pgtest import requires_pg
from tests.test_gnis import HEADER as GNIS_HEADER
from tests.test_gnis import _line as gnis_line
from tests.test_mp_tick_aggregates import _export
from tests.test_migrations import (
    ANALYST_FIXTURE_SQL,
    OWNER_ROLE,
    PASSWORDS,
    PHASE2_PASSWORD_ENV,
    PHASE2_PASSWORDS,
    ROLE_PASSWORD_ENV,
    ROLES_DIR,
    _alembic_cfg_as,
    _as,
    _denied,
    _fetch_row,
    _owner_db,
    _owner_schema_model,
    _psql,
    _require_psql,
    _role_url,
    fresh_db,  # noqa: F401  (fixture)
    role_cleanup,  # noqa: F401  (fixture)
)

pytestmark = requires_pg
JOB_TODAY = date(2026, 9, 28)
CREATE_PHASE2 = ROLES_DIR / "create_roles_phase2.sql"
GRANTS_PHASE2 = ROLES_DIR / "grants_phase2.sql"
VERIFY_PHASE2 = ROLES_DIR / "verify_roles_phase2.sql"

# M4 (final review): the real R8 job, loader and repair writer run as ingest, so a grant the real SQL needs
# fails here rather than on the first prod run.
JOB_SEED_SQL = """
INSERT INTO mp_locations (mp_id, name) VALUES (900000100, 'Fixture Area');
INSERT INTO mp_routes (mp_route_id, name, location_id, type) VALUES (900000002, 'Fixture Ice', 900000100, 'Ice');
INSERT INTO mp_ticks (tick_id, route_id, climber_name, tick_date, created_at) VALUES
  (1, '900000002', 'c', '2025-01-04', '2026-02-08 10:00'),
  (2, '900000999', 'c', '2025-01-04', '2026-02-08 10:00');
INSERT INTO accidents (accident_id, source, date, latitude, longitude) VALUES
  (900000001, 'AAC', '2023-05-02', 40.0, -105.0), (900000002, 'NPS', '2010-07-01', 36.5, -118.3);
"""


def _view_write_refused(dbname: str, url: str, sql: str, *, role: str, view: str, priv: str) -> None:
    # From 0014 the clean views join a LATERAL subquery, so Postgres refuses any write as
    # "not automatically updatable" before it checks privileges; the privilege itself is
    # checked directly so a stray grant still fails the test.
    with pytest.raises((asyncpg.exceptions.InsufficientPrivilegeError,
                        asyncpg.exceptions.ObjectNotInPrerequisiteStateError)):
        _as(url, sql)
    assert _fetch_row(dbname, f"SELECT has_table_privilege('{role}', 'public.{view}', '{priv}')") == [False]


def _run_real_jobs_as_ingest(ingest_url: str, owner_url: str, tmp_path, monkeypatch) -> None:
    sa_ingest = ingest_url.replace("postgresql://", "postgresql+asyncpg://", 1)

    async def r8() -> dict[str, int]:
        engine = create_async_engine(sa_ingest)
        try:
            async with engine.begin() as conn:
                return await mp_ticks_quarantine.run(conn, today=JOB_TODAY)
        finally:
            await engine.dispose()

    assert asyncio.run(r8()) == {"clean": 1, "orphan_route": 1}
    export = _export(tmp_path, [(900000002, "2025-01", "lead", 3)], [(900000002, 3, 1)])
    monkeypatch.setattr(mp_tick_aggregates, "ingest_engine", lambda: create_async_engine(sa_ingest))
    first = asyncio.run(mp_tick_aggregates.main(export, today=JOB_TODAY, max_quarantine_share=0.1, dry_run=False))
    again = asyncio.run(mp_tick_aggregates.main(export, today=JOB_TODAY, max_quarantine_share=0.1, dry_run=False))
    assert first["status"] == "ok" and first["rows_upserted"] == 2
    assert again["status"] == "noop"

    async def repair() -> dict[str, object]:
        engine = create_async_engine(sa_ingest)
        changes = [
            Change(900000001, "date_precision", "day", "fixture"),
            Change(900000001, LOCATION, None, "fixture"),
            Change(900000002, LOCATION, (36.6, -118.29), "fixture"),
        ]
        try:
            async with engine.begin() as conn:
                return await run_step(
                    conn, step="fixture", rule_version="fixture-v1", changes=changes,
                    report=ValidationReport(source="repair:fixture"), apply=True,
                )
        finally:
            await engine.dispose()

    assert asyncio.run(repair())["applied"] == 3

    async def r2r1() -> dict[str, object]:
        engine = create_async_engine(sa_ingest)
        try:
            async with engine.begin() as conn:
                return await dates.run_r2r1(conn, argparse.Namespace(apply=True))
        finally:
            await engine.dispose()

    # G15: the accidents_raw reads and the R1/R2 column writes, all as ingest.
    out = asyncio.run(r2r1())
    assert out["year_unverified"] == 1
    assert out["r2"]["applied"] == 1

    async def r9_and_check() -> tuple[dict[str, object], dict[str, object]]:
        engine = create_async_engine(sa_ingest)
        try:
            async with engine.begin() as conn:
                return (
                    await severity.run_r9(conn, argparse.Namespace(apply=True)),
                    await record_check(conn, "repair:r9-check", {900000001: "yes"}),
                )
        finally:
            await engine.dispose()

    r9, check = asyncio.run(r9_and_check())
    assert (r9["applied"], check["agreement"]) == (2, 1.0)

    # G15: the GNIS loader's upsert and replace-delete, as ingest.
    monkeypatch.setattr(gnis, "ingest_engine", lambda: create_async_engine(sa_ingest))
    summits = tmp_path / "gnis.txt"
    summits.write_text("\n".join([GNIS_HEADER, gnis_line("1", "Fixture Peak", "Summit", "Colorado", "40.25", "-105.6")]))
    assert asyncio.run(gnis.main(summits))["status"] == "ok"
    summits.write_text("\n".join([GNIS_HEADER, gnis_line("2", "Other Peak", "Summit", "Colorado", "40.2", "-105.6")]))
    assert asyncio.run(gnis.main(summits))["rows_upserted"] == 1

    # R3 and its check exports as ingest: snapshot, gnis_summits and revisions reads, the label writes.
    monkeypatch.setattr(review, "REVIEW_DIR", tmp_path)

    # R3 refuses without a usable MP crag area (coordinates and 1-400 routes); this one is far from
    # every fixture row and removed right after, so later jobs' counts never see it.
    _as(owner_url, "INSERT INTO mp_locations (mp_id, name, latitude, longitude) VALUES (900000960, 'Fixture Crag', 44.0, -71.0);"
        "INSERT INTO mp_routes (mp_route_id, name, location_id, type) VALUES (900000960, 'Fixture Crag Line', 900000960, 'Trad')")

    async def r3() -> tuple[dict[str, object], ...]:
        engine = create_async_engine(sa_ingest)
        try:
            async with engine.begin() as conn:
                out = await geocode.run_r3(conn, argparse.Namespace(apply=True))
                exports = argparse.Namespace(out=None, overwrite=False)
                return (
                    out,
                    await geocode.run_r3a_export(conn, exports),
                    await geocode.run_r3_plot_export(conn, exports),
                    await geocode.run_r3_ambiguous_export(conn, exports),
                )
        finally:
            await engine.dispose()

    r3_out, r3a, plot, ambiguous = asyncio.run(r3())
    _as(owner_url, "DELETE FROM mp_routes WHERE mp_route_id = 900000960; DELETE FROM mp_locations WHERE mp_id = 900000960")
    # The fixture repair above moved both points under an audited rule, so R3 keeps them but
    # cannot vouch for them: labels only, both untrusted.
    # 5, not 6, since r3-v6: 900000001 (AAC, blank state) carries the no_state_unverified country, NULL,
    # which the live row already holds, so its country write is unchanged. 900000002 is NPS (country US).
    assert r3_out["applied"] == 5 and r3_out["methods"] == {"moved_by_other_rule": 2}
    assert (r3a["exported"], plot["strata"]["unknown"], ambiguous["exported"]) == (0, 1, 0)

    # R4 and its exports as ingest: snapshot activity, the MP terrain columns, the class writes.
    async def r4() -> tuple[dict[str, object], ...]:
        engine = create_async_engine(sa_ingest)
        try:
            async with engine.begin() as conn:
                out = await activity.run_r4(conn, argparse.Namespace(apply=True))
                exports = argparse.Namespace(out=None, overwrite=False)
                return (
                    out,
                    await activity.run_r4_review_export(conn, exports),
                    await activity.run_r4_golden_export(conn, exports),
                )
        finally:
            await engine.dispose()

    r4_out, r4_review, r4_golden = asyncio.run(r4())
    # The seed's snapshot rows carry no activity: both wait for the owner, nothing is guessed.
    assert (r4_out["review_pending"], r4_review["exported"], sum(r4_golden["strata"].values())) == (2, 2, 0)

    # R5 and R12 as ingest (final review 2a-2 minor; G15): R5's snapshot/label reads, its
    # require_r3/require_r4 run-log reads and decisions upsert, R12's narrative read and writes.
    async def r5_r12() -> tuple[dict[str, object], dict[str, object]]:
        engine = create_async_engine(sa_ingest)
        try:
            async with engine.begin() as conn:
                return (
                    await dedupe.run_r5(conn, argparse.Namespace(apply=True, out=None, overwrite=False)),
                    await experience.run_r12(conn, argparse.Namespace(apply=True)),
                )
        finally:
            await engine.dispose()

    r5_out, r12_out = asyncio.run(r5_r12())
    assert (r5_out["mode"], r5_out["review_pending"], r5_out["path"]) == ("apply", 0, None)
    assert r12_out["mode"] == "apply"

    # Plan 3 Task 3: the conditions upsert as ingest — INSERT, then the ON CONFLICT UPDATE whose
    # precedence WHERE reads the stored row.
    async def conditions() -> list[int]:
        def row(kind: cell_conditions.RecordKind, source: str) -> cell_conditions.DayRow:
            return cell_conditions.DayRow(1, "America/Denver", date(2026, 9, 20), 5.0, -1.0, 0.0, 0.0, 4.0, 9.0,
                                          True, kind, "m", source)

        engine = create_async_engine(sa_ingest)
        try:
            async with engine.begin() as conn:
                return [
                    await cell_conditions.upsert_rows(conn, [row(kind, source)], run_id=uuid.uuid4())
                    for kind, source in [("stopgap", "open_meteo_forecast"), ("era5", "open_meteo_archive"),
                                         ("forecast", "open_meteo_forecast")]
                ]
        finally:
            await engine.dispose()

    assert asyncio.run(conditions()) == [1, 1, 0]

    # Plan 3 Task 4: the register job as ingest — accidents.tz through its column grant, the clean
    # views, mp_locations through its three-column grant, the registry and the ingest log.
    async def register() -> dict[str, object]:
        engine = create_async_engine(sa_ingest)
        try:
            async with engine.begin() as conn:
                # The repairs above leave no clean trusted point; promote one, as R3/R4 would.
                await conn.execute(text("UPDATE accidents SET activity_class = 'climbing', geocode_precision = 'crag' "
                                        "WHERE accident_id = 900000002"))
            return await localday.register_logged(engine)
        finally:
            await engine.dispose()

    registered = asyncio.run(register())
    assert registered["accident_tz_changed"] == registered["accident_tz_assigned"] == 1
    assert (registered["incident_series"], registered["route_series"]) == (1, 0)

    # Plan 3 Task 10: the R11 loader as ingest — the column-level INSERT (accident_id from the
    # column default), the route-match reads, the run log and quarantine, then --apply-route-ids.
    monkeypatch.setattr(accident_facts, "ingest_engine", lambda: create_async_engine(sa_ingest))

    def facts_csv(name: str, mp_route_id: str) -> object:
        path = tmp_path / name
        with path.open("w", newline="", encoding="utf-8") as fh:
            writer = csv.DictWriter(fh, fieldnames=accident_facts.COLUMNS)
            writer.writeheader()
            writer.writerow({
                "source": "AAC", "source_id": "R11-ROLE-1", "date": "2025-02-10", "date_precision": "day",
                "state": "CO", "route": "Fixture Ice", "mp_route_id": mp_route_id, "latitude": "40.0",
                "longitude": "-105.0", "geocode_precision": "crag", "activity": "ice climbing",
                "injury_severity": "minor", "source_url": "https://example.org/r11", "summary": "Fixture fall.",
            })
        return path

    loaded = asyncio.run(accident_facts.main(facts_csv("r11.csv", ""), today=JOB_TODAY, dry_run=False))
    assert (loaded["inserted"], loaded["review_pending"]) == (1, 1)
    dry = asyncio.run(accident_facts.main(facts_csv("r11.csv", ""), today=JOB_TODAY, dry_run=True))
    assert dry["report"]["quarantined"] == {"already_present": 1}
    fill = facts_csv("r11-fill.csv", "900000002")
    assert asyncio.run(accident_facts.main(fill, today=JOB_TODAY, dry_run=False, route_ids=True))["updated"] == 1

    # F6: a rock-scope route the ice-mixed fixture doesn't cover, so the loader's route_tick_scrapes
    # writes and exposure's reads/writes all run as ingest too. Last, so its located area can't
    # shift the register/R11 counts above.
    rock_seed = (
        "INSERT INTO mp_locations (mp_id, name, latitude, longitude) VALUES (900000951, 'Fixture Rock Area', 40.0, -105.0);"
        "INSERT INTO mp_routes (mp_route_id, name, location_id, type) VALUES (900000950, 'Fixture Rock', 900000951, 'Trad');"
        "INSERT INTO feature_points (point_key, lat, lon, grid_bucket, h3_r5, h3_r7, tz, feature_version) "
        "VALUES ('40.00000:-105.00000', 40.0, -105.0, 950, 'a', 'b', 'America/Denver', 'f-v1');"
        "INSERT INTO canonical_areas (area_id, parent_id, path, depth, tree_status, state_code, lat, lon, coord_precision, "
        "coord_source_id, point_key, catalog_version) VALUES (900000951, NULL, '900000951', 1, 'us', 'CO', 40.0, -105.0, "
        "'own', 900000951, '40.00000:-105.00000', 'v');"
        "INSERT INTO canonical_routes (route_id, area_id, type_group, is_boulder, disciplines, type_rule_version, "
        "scorable, unscorable_reason, facts_sha256, catalog_version) "
        "VALUES (900000950, 900000951, 'trad', false, '{trad}', 'rt-mp-v3', true, NULL, 'h', 'v');"
    )

    # The catalog is fixture data the owner's scrape load and refresh would write; ingest only runs the jobs.
    _as(owner_url, rock_seed)
    rock_export = _export(tmp_path, [(900000950, "2025-01", "lead", 2)], [(900000950, 2, 1)], name="rock.sqlite")
    rock_out = asyncio.run(
        mp_tick_aggregates.main(rock_export, today=JOB_TODAY, max_quarantine_share=1.0, dry_run=False, scope="rock")
    )
    assert rock_out["status"] == "ok"

    async def run_exposure() -> dict[str, object]:
        engine = create_async_engine(sa_ingest)
        try:
            async with engine.begin() as conn:
                built = await exposure.build(conn, today=JOB_TODAY, mp_enabled=True)
                checked = await exposure.validate(conn, as_of=JOB_TODAY, data_cutoff=JOB_TODAY)
                dropped = await exposure.drop_snapshot(conn, as_of=JOB_TODAY, data_cutoff=JOB_TODAY)
                return {"built": built, "checked": checked, "dropped": dropped}
        finally:
            await engine.dispose()

    exposure_out = asyncio.run(run_exposure())
    assert exposure_out["built"]["cells"] >= 12
    assert exposure_out["dropped"] == exposure_out["built"]["cells"]
    assert exposure_out["checked"]["cells"] == exposure_out["built"]["cells"]


# PostGIS grants PUBLIC SELECT on spatial_ref_sys and its views; those belong to the
# extension, not to any grant this project makes, so the check skips them as verify_roles.sql does.
TRAINER_STATE_SQL = (
    "SELECT r.rolcanlogin, "
    "EXISTS (SELECT 1 FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
    "        WHERE n.nspname IN ('public', 'internal') AND c.relkind IN ('r', 'p', 'v', 'm') "
    "          AND NOT EXISTS (SELECT 1 FROM pg_depend d WHERE d.classid = 'pg_class'::regclass "
    "                          AND d.objid = c.oid AND d.deptype = 'e') "
    "          AND has_table_privilege('trainer', c.oid, 'SELECT')) "
    "FROM pg_roles r WHERE r.rolname = 'trainer'"
)


def test_phase2_roles_least_privilege(role_cleanup, fresh_db, tmp_path, monkeypatch):  # noqa: F811
    _require_psql()
    owner_url = _owner_db(fresh_db)
    cfg = _alembic_cfg_as(fresh_db, owner_url)
    command.upgrade(cfg, "0003_hist_insufficient_data")
    _as(owner_url, ANALYST_FIXTURE_SQL)

    early = _psql(owner_url, CREATE_PHASE2, PHASE2_PASSWORD_ENV)
    assert early.returncode != 0
    assert "run create_roles.sql first" in early.stderr

    ok = _psql(owner_url, ROLES_DIR / "create_roles.sql", ROLE_PASSWORD_ENV)
    assert ok.returncode == 0, ok.stderr

    for bad in ("short-pw", "SCRAM-SHA-256$4096:c2FsdA==$c3RvcmVk:c2VydmVy" + "x" * 8, "md5" + "0" * 32):
        refused = _psql(owner_url, CREATE_PHASE2, {"INGEST_PASSWORD": bad})
        assert refused.returncode != 0
        assert "INGEST_PASSWORD must be a plaintext password of at least 32 characters" in refused.stderr
        assert bad not in refused.stdout + refused.stderr

    unset = subprocess.run(
        [_require_psql(), owner_url, "-X", "-q", "-f", str(CREATE_PHASE2)],
        env={k: v for k, v in os.environ.items() if k != "INGEST_PASSWORD"},
        capture_output=True,
        text=True,
        check=False,
    )
    assert unset.returncode != 0
    assert "INGEST_PASSWORD is not set" in unset.stderr
    assert _fetch_row(fresh_db, "SELECT count(*) FROM pg_roles WHERE rolname IN ('ingest', 'trainer')") == [0]

    created = _psql(owner_url, CREATE_PHASE2, PHASE2_PASSWORD_ENV)
    assert created.returncode == 0, created.stderr
    assert "roles ingest and trainer created" in created.stdout
    for plaintext in PHASE2_PASSWORDS.values():
        assert plaintext not in created.stdout + created.stderr
    stored = _fetch_row(fresh_db, "SELECT rolpassword FROM pg_authid WHERE rolname = 'ingest'")
    assert str(stored[0]).startswith("SCRAM-SHA-256$")
    assert _fetch_row(fresh_db, "SELECT rolpassword FROM pg_authid WHERE rolname = 'trainer'") == [None]

    # -e echoes every statement psql sends, so this proves a rerun stops at the secret-free
    # guard and no CREATE ROLE ... PASSWORD reaches the server log.
    rerun = subprocess.run(
        [_require_psql(), owner_url, "-X", "-q", "-e", "-f", str(CREATE_PHASE2)],
        env={**os.environ, **PHASE2_PASSWORD_ENV},
        capture_output=True,
        text=True,
        check=False,
    )
    assert rerun.returncode != 0
    assert "ingest/trainer already exist; do not rerun create_roles_phase2.sql" in rerun.stderr
    for plaintext in PHASE2_PASSWORDS.values():
        assert plaintext not in rerun.stdout + rerun.stderr

    _owner_schema_model(owner_url)
    migrator_url = _role_url(fresh_db, "migrator", PASSWORDS["migrator"])
    command.upgrade(_alembic_cfg_as(fresh_db, migrator_url), "head")

    granted = _psql(owner_url, GRANTS_PHASE2, {})
    assert granted.returncode == 0, granted.stderr
    again = _psql(owner_url, GRANTS_PHASE2, {})
    assert again.returncode == 0, again.stderr  # idempotent

    for script in ("verify_roles.sql", "verify_roles_phase2.sql"):
        verified = _psql(owner_url, ROLES_DIR / script, {})
        assert verified.returncode == 0, verified.stdout + verified.stderr
        assert "PASSED" in verified.stdout

    ingest = _role_url(fresh_db, "ingest", PHASE2_PASSWORDS["ingest"])
    app = _role_url(fresh_db, "app", PASSWORDS["app"])
    analyst = _role_url(fresh_db, "analyst", "test-analyst-pw")

    _as(ingest, "INSERT INTO source_ingest_log (run_id, source, status) VALUES (gen_random_uuid(), 't', 'running')")
    _as(ingest, "UPDATE source_ingest_log SET status = 'ok' WHERE source = 't'")
    _as(
        ingest,
        "INSERT INTO internal.ingest_quarantine (run_id, source, row_ref, reason) "
        "SELECT run_id, source, 'r1', 'x' FROM source_ingest_log",
    )
    _as(
        ingest,
        "INSERT INTO internal.mp_tick_aggregates (mp_route_id, period, style, tick_count) "
        "VALUES (900000001, 'total', 'all', 1)",
    )
    _denied(ingest, "UPDATE internal.mp_tick_aggregates SET tick_count = 2 WHERE false")
    _denied(ingest, "DELETE FROM internal.ingest_quarantine")
    _as(ingest, "SELECT accident_id, source, source_id, date, year, mountain, state, latitude, longitude, mp_route_id, "
        "activity FROM internal.accidents_raw")
    _denied(ingest, "SELECT location FROM internal.accidents_raw")
    _denied(ingest, "SELECT route FROM internal.accidents_raw")
    _denied(ingest, "SELECT description FROM internal.accidents_raw")
    _denied(ingest, "SELECT * FROM internal.accidents_raw")
    _as(ingest, "UPDATE mp_ticks SET quarantine_reason = NULL WHERE false")
    _as(owner_url, JOB_SEED_SQL)
    # The seed lands after 0004's snapshot; the migrator owns accidents_raw, so it stands in for it.
    _as(migrator_url, "INSERT INTO internal.accidents_raw (accident_id, source, source_id, date, year, latitude, longitude) "
        "SELECT accident_id, source, source_id, date, year, latitude, longitude FROM accidents")
    _run_real_jobs_as_ingest(ingest, owner_url, tmp_path, monkeypatch)
    # The loader, as ingest, also wrote the tick-source seam for its one complete route per scope.
    assert _fetch_row(fresh_db, "SELECT array_agg(mp_route_id ORDER BY 1), array_agg(complete_through::text ORDER BY 1), "
                      "array_agg(total_ticks ORDER BY 1) FROM internal.route_tick_scrapes") == [
        [900000002, 900000950], ["2026-08-31", "2026-08-31"], [3, 2]]
    _as(ingest, "SELECT count(*) FROM accidents")
    _as(ingest, "SELECT mp_id, parent_id, name, latitude, longitude FROM mp_locations")
    _denied(ingest, "SELECT url FROM mp_locations")
    _denied(ingest, "SELECT created_at FROM mp_locations")
    _denied(ingest, "SELECT * FROM mp_locations")
    _as(ingest, "UPDATE accidents SET date_precision = 'day' WHERE false")
    _as(ingest, "INSERT INTO internal.accident_revisions (accident_id, field, method, rule_version, run_id) SELECT accident_id, 'f', 'm', 'v', gen_random_uuid() FROM accidents WHERE false")
    _denied(ingest, "UPDATE accidents SET description = 'x' WHERE false")
    _denied(ingest, "UPDATE accidents SET source_id = 'x' WHERE false")
    _as(ingest, "UPDATE accidents SET tz = NULL WHERE tz IS NOT NULL AND false")
    _denied(ingest, "DELETE FROM accidents WHERE false")
    # R11 (D15): the INSERT probe commits nothing. Never accident_id or a narrative column.
    _as(ingest, "BEGIN; INSERT INTO accidents (source, source_id, description) VALUES ('AAC', 'probe', 'x'); ROLLBACK")
    assert _fetch_row(fresh_db, "SELECT count(*) FROM accidents WHERE source_id = 'probe'") == [0]
    _denied(ingest, "INSERT INTO accidents (accident_id, source) VALUES (1, 'AAC')")
    _denied(ingest, "INSERT INTO accidents (source, location) VALUES ('AAC', 'x')")
    _denied(ingest, "INSERT INTO accidents (source, tags) VALUES ('AAC', 'x')")
    _as(ingest, "UPDATE accidents SET mp_route_id = NULL WHERE false")
    _denied(ingest, "UPDATE accidents SET route = 'x' WHERE false")
    _denied(ingest, "UPDATE internal.accident_revisions SET method = 'x' WHERE false")
    _as(ingest, "INSERT INTO internal.duplicate_decisions (low_id, high_id, score, decision, decided_by, rule_version) "
        "VALUES (1, 2, 0.9, 'merge', 'auto', 'r5-v1') ON CONFLICT (low_id, high_id) DO UPDATE SET score = EXCLUDED.score")
    _as(ingest, "UPDATE internal.duplicate_decisions SET decision = 'distinct' WHERE low_id = 1")
    _denied(ingest, "DELETE FROM internal.duplicate_decisions")
    _denied(ingest, "TRUNCATE gnis_summits")
    _denied(ingest, "SELECT climber_name FROM mp_ticks")
    _denied(ingest, "SELECT * FROM mp_ticks")
    _denied(ingest, "UPDATE mp_ticks SET climber_name = 'x' WHERE false")
    _denied(ingest, "UPDATE accidents SET accident_id = accident_id WHERE false")
    _denied(ingest, "DELETE FROM source_ingest_log")
    _denied(ingest, "UPDATE historical_predictions SET risk_score = 1 WHERE false")
    _denied(ingest, "CREATE TABLE internal.nope (x int)")
    _denied(ingest, "CREATE TABLE public.nope (x int)")

    # trainer cannot log in and holds no table privilege anywhere until Phase 3 (D13).
    assert _fetch_row(fresh_db, TRAINER_STATE_SQL) == [False, False]

    # 0006: app and analyst read the clean views (default privileges); ingest since plan 3 (0007),
    # trainer in Phase 3 (D13, TRAINER_STATE_SQL above covers views).
    clean_views = "SELECT count(*) FROM accidents_clean; SELECT count(*) FROM accidents_clean_daily"
    _as(app, clean_views)
    _as(analyst, clean_views)
    _as(ingest, clean_views)
    _as(ingest, "SELECT count(*) FROM accident_conditions")
    _view_write_refused(fresh_db, ingest, "DELETE FROM accidents_clean WHERE false",
                        role="ingest", view="accidents_clean", priv="DELETE")

    # Plan 3 (0007): ingest writes conditions and upserts the series registry and normals, which it never
    # deletes; app and analyst only read. At head (0021) the prune deletes only through 0021's functions: no
    # table DELETE, and an ERA5 year not verified in the archive is refused.
    _as(ingest, "INSERT INTO cell_daily_conditions (grid_bucket, tz, date, record_kind, source) "
        "VALUES (1, 'UTC', '2020-01-01', 'era5', 'open_meteo_archive') "
        "ON CONFLICT (grid_bucket, tz, date) DO UPDATE SET tmax = EXCLUDED.tmax")
    _denied(ingest, "DELETE FROM cell_daily_conditions WHERE grid_bucket = 1")
    _as(ingest, "SELECT internal.prune_stale_conditions('2000-01-01')")
    refused = subprocess.run([_require_psql(), ingest, "-X", "-q", "-c",
                              "SELECT internal.prune_archived_year(1, 'UTC', 2020)"], capture_output=True, text=True)
    assert refused.returncode != 0 and "holds 1 of 366 ERA5 days" in refused.stderr, refused.stderr
    for role in (app, analyst):
        _denied(role, "SELECT internal.prune_stale_conditions('2000-01-01')")
    _as(owner_url, "DELETE FROM cell_daily_conditions WHERE grid_bucket = 1")
    _as(ingest, "INSERT INTO grid_bucket_series (grid_bucket, tz) VALUES (1, 'UTC') "
        "ON CONFLICT (grid_bucket, tz) DO UPDATE SET first_era5_date = NULL")
    _as(ingest, "INSERT INTO cell_normals_status (grid_bucket, status) VALUES (1, 'pending') "
        "ON CONFLICT (grid_bucket) DO UPDATE SET status = EXCLUDED.status")
    _as(ingest, "UPDATE cell_climate_normals SET n_years = 1 WHERE false; "
        "UPDATE cell_climatology SET n_years = 1 WHERE false")
    for table in ("grid_bucket_series", "cell_normals_status", "cell_climate_normals", "cell_climatology"):
        _denied(ingest, f"DELETE FROM {table} WHERE false")
    _denied(ingest, "TRUNCATE cell_daily_conditions")
    _as(app, "SELECT count(*) FROM cell_daily_conditions; SELECT count(*) FROM accident_conditions")
    _denied(app, "DELETE FROM cell_daily_conditions WHERE false")

    # Plan 3 (R7): ingest reads area_weekly_weather and can flip longitude only.
    _as(ingest, "SELECT count(*) FROM area_weekly_weather")
    _as(ingest, "UPDATE area_weekly_weather SET longitude = -longitude WHERE false")
    _denied(ingest, "UPDATE area_weekly_weather SET temp_avg = 0 WHERE false")
    _denied(ingest, "INSERT INTO area_weekly_weather (latitude, longitude, week_start, week_end) "
        "VALUES (0, 0, '2020-01-06', '2020-01-12')")
    _denied(ingest, "DELETE FROM area_weekly_weather WHERE false")
    _denied(analyst, "BEGIN READ WRITE; DELETE FROM grid_bucket_series WHERE false; COMMIT")
    _view_write_refused(fresh_db, app, "UPDATE accidents_clean SET source_url = 'x' WHERE false",
                        role="app", view="accidents_clean", priv="UPDATE")
    _view_write_refused(fresh_db, analyst, "BEGIN READ WRITE; DELETE FROM accidents_clean_daily WHERE false; COMMIT",
                        role="analyst", view="accidents_clean_daily", priv="DELETE")

    # MP catalog plan (0008): ingest upserts the catalog and the tick-source seam, never deletes;
    # app and analyst read the catalog, and app never reads the seam.
    _as(ingest, "INSERT INTO canonical_areas (area_id, tree_status, coord_precision, catalog_version) "
        "VALUES (900000100, 'cycle', 'none', 'v') "
        "ON CONFLICT (area_id) DO UPDATE SET catalog_version = EXCLUDED.catalog_version")
    _as(ingest, "INSERT INTO canonical_routes (route_id, area_id, type_group, is_boulder, disciplines, "
        "type_rule_version, scorable, unscorable_reason, facts_sha256, catalog_version) "
        "VALUES (900000002, 900000100, 'ice', false, '{ice}', 'v', false, 'not_us', 'h', 'v') "
        "ON CONFLICT (route_id) DO UPDATE SET facts_sha256 = EXCLUDED.facts_sha256")
    _as(ingest, "SELECT count(*) FROM scorable_routes")
    _denied(ingest, "DELETE FROM canonical_routes WHERE false")
    _denied(ingest, "DELETE FROM canonical_areas WHERE false")
    _as(ingest, "SELECT tick_status FROM internal.route_tick_coverage; SELECT count(*) FROM internal.route_tick_months")
    _as(ingest, "UPDATE internal.route_tick_scrapes SET updated_at = now() WHERE false")
    _denied(ingest, "DELETE FROM internal.route_tick_scrapes WHERE false")
    _as(app, "SELECT count(*) FROM canonical_routes; SELECT count(*) FROM scorable_routes")
    _as(analyst, "SELECT count(*) FROM canonical_areas; SELECT count(*) FROM internal.route_tick_coverage")
    _denied(app, "UPDATE canonical_routes SET scorable = scorable WHERE false")
    _denied(app, "SELECT count(*) FROM internal.route_tick_scrapes")
    _denied(analyst, "BEGIN READ WRITE; DELETE FROM internal.route_tick_scrapes WHERE false; COMMIT")

    # MP similarity features (0009): ingest upserts points (never deletes them) and rebuilds the
    # route rows; app and analyst only read the features and the scoring-unit view.
    _as(ingest, "INSERT INTO feature_points (point_key, lat, lon, grid_bucket, h3_r5, h3_r7, feature_version) "
        "VALUES ('900000100:k', 40, -105, 1, 'a', 'b', 'f') "
        "ON CONFLICT (point_key) DO UPDATE SET tz = 'America/Denver'")
    _denied(ingest, "DELETE FROM feature_points WHERE false")
    _as(ingest, "UPDATE route_static_features SET feature_version = 'f' WHERE false; "
        "DELETE FROM route_static_features WHERE false; SELECT count(*) FROM scoring_unit_features")
    _as(app, "SELECT count(*) FROM scoring_unit_features; SELECT count(*) FROM route_static_features")
    _as(analyst, "SELECT count(*) FROM feature_points")
    _denied(app, "UPDATE feature_points SET tz = NULL WHERE false")
    _denied(analyst, "BEGIN READ WRITE; DELETE FROM route_static_features WHERE false; COMMIT")

    # R10 (0010): ingest reads only the legacy link columns, never writes accidents; the LLM audit
    # and gates are append-only; app and analyst read the links, app never the residue.
    _as(ingest, "SELECT route_id, name, grade, type, latitude, longitude, mp_route_id FROM routes; "
        "SELECT mountain_id, name, latitude, longitude FROM mountains")
    _denied(ingest, "SELECT mountain_name FROM routes")
    _denied(ingest, "SELECT elevation_ft FROM mountains")
    _denied(ingest, "UPDATE routes SET name = name WHERE false")
    _denied(ingest, "UPDATE accidents SET route_id = route_id WHERE false")
    _as(ingest, "SELECT count(*) FROM internal.r10_llm_calls; SELECT count(*) FROM internal.r10_llm_gates")
    _denied(ingest, "UPDATE internal.r10_llm_calls SET status = status WHERE false")
    _denied(ingest, "DELETE FROM internal.r10_llm_gates WHERE false")
    _as(owner_url, "INSERT INTO routes (route_id, name, latitude, longitude, mp_route_id) "
        "VALUES (900000055, 'Fixture Legacy', 40.0, -105.0, NULL); "
        "UPDATE accidents SET route_id = 900000055 WHERE accident_id = 900000001")
    monkeypatch.setattr(review, "REVIEW_DIR", tmp_path)
    r10_csv = tmp_path / "r10-roles.csv"

    async def r10() -> tuple[dict[str, object], ...]:
        engine = create_async_engine(ingest.replace("postgresql://", "postgresql+asyncpg://", 1))
        try:
            async with engine.begin() as conn:
                first = await legacy_links.run_r10(conn, argparse.Namespace(apply=True))
                exported = await legacy_links.run_r10_export(conn, argparse.Namespace(out=str(r10_csv), overwrite=False))
            r10_csv.write_text("accident_id,owner_decision\n900000001,no_link\n", encoding="utf-8")
            async with engine.begin() as conn:
                imported = await legacy_links.run_r10_import(conn, argparse.Namespace(review_file=str(r10_csv),
                                                                                      apply=True))
                again = await legacy_links.run_r10(conn, argparse.Namespace(apply=True))
            return first, exported, imported, again
        finally:
            await engine.dispose()

    r10_first, r10_export, r10_import, r10_again = asyncio.run(r10())
    assert r10_first["unresolved"] == {"legacy_route_no_mp_id": 1} and r10_export["rows"] == 1
    assert r10_import == {"link": 0, "no_link": 1, "applied": True} and r10_again["owner_decided"] == 1

    # R10 LLM pass as ingest, fake allocator (no API): the case read, the pre-send spend ledger in
    # source_ingest_log, the append-only audit row, and apply's reads all fit the existing grants.
    async def r10_llm() -> tuple[int, dict[str, object], dict[str, object]]:
        engine = create_async_engine(ingest.replace("postgresql://", "postgresql+asyncpg://", 1))
        case = r10_llm_mod.Case(900000001, "route", (900000055,), {"candidates": [{"label": "A"}]})

        class Fake:
            model = r10_llm_mod.MODELS["haiku"]

            async def allocate(self, c: r10_llm_mod.Case) -> r10_llm_mod.Allocation:
                return r10_llm_mod.Allocation("ok", 0, False, 0.9, "name_match", 10, 10, self.model)

        try:
            async with engine.connect() as conn:
                n_cases = len(await r10_llm_mod.build_cases(conn))
            ran = await r10_llm_mod.run_calls(engine, Fake(), [case], run_id=uuid.uuid4(), is_sample=True,
                                              max_usd=1.0)
            async with engine.begin() as conn:
                applied = await r10_llm_mod.apply_picks(conn, model=Fake.model, apply=False)
            return n_cases, ran, applied
        finally:
            await engine.dispose()

    llm_cases, llm_ran, llm_applied = asyncio.run(r10_llm())
    assert llm_cases == 0 and llm_ran["status_counts"] == {"ok": 1} and llm_applied["applied"] is False
    _denied(ingest, "UPDATE internal.r10_llm_calls SET status = status WHERE false")
    _as(app, "SELECT count(*) FROM accident_route_links; SELECT count(*) FROM accident_legacy_links")
    _as(analyst, "SELECT count(*) FROM accident_route_links; SELECT count(*) FROM internal.r10_unresolved")
    _denied(app, "SELECT count(*) FROM internal.r10_unresolved")
    _denied(app, "UPDATE accident_legacy_links SET method = method WHERE false")
    _denied(analyst, "BEGIN READ WRITE; DELETE FROM accident_legacy_links WHERE false; COMMIT")

    # Exposure (0011): ingest clears, reinserts and prunes snapshots; analyst reads; app holds nothing in internal.
    _as(ingest, "SELECT count(*) FROM internal.exposure_index; DELETE FROM internal.exposure_index WHERE false")
    _denied(ingest, "UPDATE internal.exposure_index SET run_id = NULL WHERE false")
    _denied(ingest, "TRUNCATE internal.exposure_index")
    _as(analyst, "SELECT count(*) FROM internal.exposure_index")
    _denied(app, "SELECT count(*) FROM internal.exposure_index")
    _denied(analyst, "BEGIN READ WRITE; DELETE FROM internal.exposure_index WHERE false; COMMIT")

    # Weather archive (0021): ingest inserts and updates, never deletes (owner ruling 2026-12-22); app holds nothing.
    _as(ingest, "SELECT count(*) FROM internal.weather_archive; "
        "UPDATE internal.weather_archive SET run_id = NULL WHERE false")
    _denied(ingest, "DELETE FROM internal.weather_archive WHERE false")
    _denied(ingest, "TRUNCATE internal.weather_archive")
    _as(analyst, "SELECT count(*) FROM internal.weather_archive")
    _denied(app, "SELECT count(*) FROM internal.weather_archive")

    _denied(app, "SELECT count(*) FROM internal.mp_tick_aggregates")
    _denied(app, "SELECT count(*) FROM internal.accidents_raw")
    _as(app, "SELECT count(*) FROM source_ingest_log")

    _as(analyst, "SELECT count(*) FROM internal.accidents_raw; SELECT count(*) FROM internal.mp_tick_aggregates")
    # READ WRITE overrides the analyst's read-only default, so only the grants stop it.
    _denied(analyst, "BEGIN READ WRITE; DELETE FROM internal.mp_tick_aggregates; COMMIT")

    # The schema belongs to migrator, so the stray grant is made as migrator.
    _as(owner_url, "SET ROLE migrator; GRANT USAGE ON SCHEMA internal TO app; RESET ROLE;")
    stray = _psql(owner_url, VERIFY_PHASE2, {})
    assert stray.returncode != 0
    assert "app has no USAGE on schema internal" in stray.stderr


def test_after_relaunch_revoke_owner_regrants_set_and_migrator_runs_grants(role_cleanup, fresh_db):  # noqa: F811
    _require_psql()
    owner_url = _owner_db(fresh_db)
    command.upgrade(_alembic_cfg_as(fresh_db, owner_url), "0003_hist_insufficient_data")
    _as(owner_url, ANALYST_FIXTURE_SQL)
    assert _psql(owner_url, ROLES_DIR / "create_roles.sql", ROLE_PASSWORD_ENV).returncode == 0

    # Phase 1 relaunch step 3; the owner keeps only its creator ADMIN grant, which has no SET.
    _as(owner_url, "REVOKE migrator FROM CURRENT_USER")
    refused = _psql(owner_url, CREATE_PHASE2, PHASE2_PASSWORD_ENV)
    assert refused.returncode != 0
    assert "owner needs SET on migrator: GRANT migrator TO CURRENT_USER WITH SET TRUE, INHERIT FALSE" in refused.stderr
    assert PHASE2_PASSWORDS["ingest"] not in refused.stdout + refused.stderr
    assert _fetch_row(fresh_db, "SELECT count(*) FROM pg_roles WHERE rolname IN ('ingest', 'trainer')") == [0]

    _as(owner_url, "GRANT migrator TO CURRENT_USER WITH SET TRUE, INHERIT FALSE")
    created = _psql(owner_url, CREATE_PHASE2, PHASE2_PASSWORD_ENV)
    assert created.returncode == 0, created.stderr

    _owner_schema_model(owner_url)
    migrator_url = _role_url(fresh_db, "migrator", PASSWORDS["migrator"])
    command.upgrade(_alembic_cfg_as(fresh_db, migrator_url), "head")
    granted = _psql(migrator_url, GRANTS_PHASE2, {})
    assert granted.returncode == 0, granted.stderr
    for script in ("verify_roles.sql", "verify_roles_phase2.sql"):
        verified = _psql(owner_url, ROLES_DIR / script, {})
        assert verified.returncode == 0, verified.stdout + verified.stderr

    _as(owner_url, "REVOKE migrator FROM CURRENT_USER")
    no_set = _psql(owner_url, GRANTS_PHASE2, {})
    assert no_set.returncode != 0
    assert "run as migrator, or as an owner with SET on migrator" in no_set.stderr


def test_grants_phase2_narrows_a_preexisting_table_level_grant(role_cleanup, fresh_db):  # noqa: F811
    _require_psql()
    owner_url = _owner_db(fresh_db)
    command.upgrade(_alembic_cfg_as(fresh_db, owner_url), "0003_hist_insufficient_data")
    _as(owner_url, ANALYST_FIXTURE_SQL)
    assert _psql(owner_url, ROLES_DIR / "create_roles.sql", ROLE_PASSWORD_ENV).returncode == 0
    assert _psql(owner_url, CREATE_PHASE2, PHASE2_PASSWORD_ENV).returncode == 0
    _owner_schema_model(owner_url)
    migrator_url = _role_url(fresh_db, "migrator", PASSWORDS["migrator"])
    command.upgrade(_alembic_cfg_as(fresh_db, migrator_url), "head")

    # Simulates an older grants script, or a by-hand grant, that gave ingest the whole table
    # (climber_name included) before this script's REVOKE-then-column-GRANT existed.
    _as(migrator_url, "GRANT SELECT ON public.mp_ticks TO ingest; GRANT INSERT ON public.accidents TO ingest; "
        "GRANT UPDATE ON internal.exposure_index TO ingest")
    ingest = _role_url(fresh_db, "ingest", PHASE2_PASSWORDS["ingest"])
    _as(ingest, "SELECT climber_name FROM mp_ticks")

    assert _psql(owner_url, GRANTS_PHASE2, {}).returncode == 0
    _denied(ingest, "SELECT climber_name FROM mp_ticks")
    _as(ingest, "SELECT tick_id FROM mp_ticks")
    _denied(ingest, "BEGIN; INSERT INTO accidents (source, tags) VALUES ('AAC', 'x'); ROLLBACK")
    _as(ingest, "BEGIN; INSERT INTO accidents (source, source_id) VALUES ('AAC', 'probe'); ROLLBACK")
    _denied(ingest, "UPDATE internal.exposure_index SET run_id = NULL WHERE false")
    verified = _psql(owner_url, VERIFY_PHASE2, {})
    assert verified.returncode == 0, verified.stdout + verified.stderr


def run_phase2_roles(dbname: str) -> str:
    """Prod order through grants_phase2.sql, for Phase 3 tests; returns the owner URL. Assumes _owner_db ran."""
    owner_url = _role_url(dbname, OWNER_ROLE, PASSWORDS["owner"])
    command.upgrade(_alembic_cfg_as(dbname, owner_url), "0003_hist_insufficient_data")
    _as(owner_url, ANALYST_FIXTURE_SQL)
    assert _psql(owner_url, ROLES_DIR / "create_roles.sql", ROLE_PASSWORD_ENV).returncode == 0
    assert _psql(owner_url, CREATE_PHASE2, PHASE2_PASSWORD_ENV).returncode == 0
    _owner_schema_model(owner_url)
    migrator_url = _role_url(dbname, "migrator", PASSWORDS["migrator"])
    command.upgrade(_alembic_cfg_as(dbname, migrator_url), "head")
    granted = _psql(owner_url, GRANTS_PHASE2, {})
    assert granted.returncode == 0, granted.stderr
    return owner_url


def test_verify_phase2_catches_stray_grants(role_cleanup, fresh_db):  # noqa: F811
    _require_psql()
    owner_url = _owner_db(fresh_db)
    command.upgrade(_alembic_cfg_as(fresh_db, owner_url), "0003_hist_insufficient_data")
    _as(owner_url, ANALYST_FIXTURE_SQL)
    assert _psql(owner_url, ROLES_DIR / "create_roles.sql", ROLE_PASSWORD_ENV).returncode == 0
    assert _psql(owner_url, CREATE_PHASE2, PHASE2_PASSWORD_ENV).returncode == 0
    _owner_schema_model(owner_url)
    migrator_url = _role_url(fresh_db, "migrator", PASSWORDS["migrator"])
    command.upgrade(_alembic_cfg_as(fresh_db, migrator_url), "head")
    assert _psql(owner_url, GRANTS_PHASE2, {}).returncode == 0

    _as(
        migrator_url,
        "GRANT DELETE ON public.source_ingest_log TO ingest;"
        "GRANT UPDATE ON internal.mp_tick_aggregates TO ingest;"
        "GRANT DELETE ON internal.duplicate_decisions TO ingest;"
        "REVOKE DELETE ON public.gnis_summits FROM ingest;"
        "GRANT SELECT ON internal.accidents_raw TO ingest;"
        "GRANT SELECT (url) ON public.mp_locations TO ingest;"
        "GRANT SELECT (climber_name) ON public.mp_ticks TO ingest;"
        "GRANT USAGE ON SEQUENCE public.mp_ticks_tick_id_seq TO ingest;"
        "ALTER DEFAULT PRIVILEGES IN SCHEMA internal GRANT SELECT ON TABLES TO ingest;"
        "GRANT SELECT ON public.accidents TO trainer;"
        "REVOKE SELECT ON public.accidents_clean_daily FROM ingest;"
        "GRANT DELETE ON public.grid_bucket_series TO ingest;"
        "GRANT TRUNCATE ON public.cell_daily_conditions TO ingest;"
        "GRANT INSERT ON public.cell_daily_conditions TO app;"
        "GRANT SELECT ON public.accidents_clean_daily TO trainer;"
        "GRANT UPDATE ON public.accidents_clean TO app;"
        "REVOKE SELECT ON public.accidents_clean_daily FROM analyst;"
        "GRANT CREATE ON SCHEMA internal TO app;"
        "REVOKE SELECT ON internal.accident_revisions FROM analyst;"
        "REVOKE UPDATE (tz) ON public.accidents FROM ingest;"
        "GRANT INSERT (location) ON public.accidents TO ingest;"
        "REVOKE INSERT (description) ON public.accidents FROM ingest;"
        "GRANT SELECT ON SEQUENCE public.accidents_accident_id_seq TO ingest;"
        "GRANT DELETE ON public.canonical_routes TO ingest;"
        "REVOKE UPDATE ON internal.route_tick_scrapes FROM ingest;"
        "GRANT INSERT ON public.canonical_areas TO app;"
        "GRANT DELETE ON public.feature_points TO ingest;"
        "GRANT INSERT ON public.route_static_features TO app;"
        "GRANT SELECT (mountain_name) ON public.routes TO ingest;"
        "GRANT SELECT ON public.mountains TO ingest;"
        "GRANT UPDATE ON internal.r10_llm_calls TO ingest;"
        "GRANT DELETE ON internal.r10_llm_gates TO ingest;"
        "GRANT INSERT ON public.accident_legacy_links TO app;"
        "GRANT TRUNCATE ON internal.exposure_index TO ingest;"
        "GRANT UPDATE ON internal.exposure_index TO ingest;"
        "ALTER TABLE internal.r10_unresolved DISABLE TRIGGER r10_unresolved_keep_decisions;",
    )
    _as(owner_url, "GRANT ingest TO analyst")
    # CREATE without USAGE is enough to create a table, which is why verify checks both.
    _as(_role_url(fresh_db, "app", PASSWORDS["app"]), "CREATE TABLE internal.app_stray (x int)")

    stray = _psql(owner_url, VERIFY_PHASE2, {})
    assert stray.returncode != 0
    for check in (
        "ingest DELETE on public.source_ingest_log matches the expected set",
        "r10_unresolved keep-decisions trigger exists and is enabled",
        "ingest UPDATE on internal.mp_tick_aggregates matches the expected set",
        "ingest DELETE on internal.duplicate_decisions matches the expected set",
        "ingest DELETE on public.gnis_summits matches the expected set",
        "ingest SELECT on internal.accidents_raw matches the expected set",
        "ingest accidents_raw column privileges match the expected set: description",
        "ingest mp_locations column privileges match the expected set: url",
        "ingest accidents column privileges match the expected set: tz",
        "ingest mp_ticks column privileges match the expected set: climber_name",
        "ingest has nothing on sequence public.mp_ticks_tick_id_seq",
        "no default privileges grant ingest or trainer anything",
        "trainer holds no privilege on public.accidents",
        "ingest SELECT on public.accidents_clean_daily matches the expected set",
        "ingest DELETE on public.grid_bucket_series matches the expected set",
        "ingest TRUNCATE on public.cell_daily_conditions matches the expected set",
        "app can SELECT public.cell_daily_conditions and nothing else",
        "trainer holds no privilege on public.accidents_clean_daily",
        "app can SELECT public.accidents_clean and nothing else",
        "analyst can SELECT public.accidents_clean_daily and nothing else",
        "app has no CREATE on schema internal",
        "analyst can SELECT internal.accident_revisions",
        "nobody can SET or INHERIT ingest",
        "nobody but CURRENT_USER holds ADMIN on ingest",
        "ingest accidents column privileges match the expected set: location",
        "ingest accidents column privileges match the expected set: description",
        "ingest has nothing on sequence public.accidents_accident_id_seq",
        "ingest DELETE on public.canonical_routes matches the expected set",
        "ingest UPDATE on internal.route_tick_scrapes matches the expected set",
        "app can SELECT public.canonical_areas and nothing else",
        "ingest DELETE on public.feature_points matches the expected set",
        "app can SELECT public.route_static_features and nothing else",
        "ingest routes column privileges match the expected set: mountain_name",
        "ingest SELECT on public.mountains matches the expected set",
        "ingest UPDATE on internal.r10_llm_calls matches the expected set",
        "ingest DELETE on internal.r10_llm_gates matches the expected set",
        "app can SELECT public.accident_legacy_links and nothing else",
        "ingest TRUNCATE on internal.exposure_index matches the expected set",
        "ingest UPDATE on internal.exposure_index matches the expected set",
    ):
        assert check in stray.stderr, check


# K1 (runbook 2026-11-15): prod runs the role scripts at every stage's revision, not only at head. Each
# entry: a grant broken by hand, the verify check that must catch it, and how it is put back (None:
# rerunning grants_phase2.sql restores it; otherwise the SQL that undoes it, as migrator).
STAGED_MUTATIONS: dict[str, list[tuple[str, str, str | None]]] = {
    "0004_phase2a_foundation": [
        ("REVOKE SELECT ON public.source_ingest_log FROM ingest",
         "ingest SELECT on public.source_ingest_log matches the expected set", None),
        # Block 0005's widening (R3's crag exemption), before 0005: an older table, so only the block
        # guard keeps it out.
        ("GRANT SELECT (parent_id) ON public.mp_locations TO ingest",
         "ingest mp_locations column privileges match the expected set: parent_id", None),
        # Block 0005's R3 link clear (r3-v5): no grants run revokes it, so the undo is explicit.
        ("GRANT UPDATE (mp_route_id) ON public.accidents TO ingest",
         "ingest accidents column privileges match the expected set: mp_route_id",
         "REVOKE UPDATE (mp_route_id) ON public.accidents FROM ingest"),
    ],
    "0006_accidents_clean": [
        ("REVOKE DELETE ON public.gnis_summits FROM ingest",
         "ingest DELETE on public.gnis_summits matches the expected set", None),
        ("REVOKE SELECT (name) ON public.mp_locations FROM ingest",
         "ingest mp_locations column privileges match the expected set: name", None),
        ("REVOKE UPDATE (mp_route_id) ON public.accidents FROM ingest",
         "ingest accidents column privileges match the expected set: mp_route_id", None),
        ("GRANT SELECT ON public.area_weekly_weather TO ingest",
         "ingest SELECT on public.area_weekly_weather matches the expected set",
         "REVOKE SELECT ON public.area_weekly_weather FROM ingest"),
    ],
    "0007_cell_daily_conditions": [
        ("REVOKE UPDATE (tz) ON public.accidents FROM ingest",
         "ingest accidents column privileges match the expected set: tz", None),
        # K6: the owner's temporary grant for R6; rerunning the grants revokes it.
        ("GRANT SELECT ON public.weather TO ingest", "ingest SELECT on public.weather matches the expected set", None),
        ("GRANT SELECT ON public.routes TO ingest", "ingest SELECT on public.routes matches the expected set", None),
    ],
    "0010_accident_route_links": [
        ("GRANT UPDATE ON internal.r10_llm_calls TO ingest",
         "ingest UPDATE on internal.r10_llm_calls matches the expected set",
         "REVOKE UPDATE ON internal.r10_llm_calls FROM ingest"),
        ("ALTER TABLE internal.r10_unresolved DISABLE TRIGGER r10_unresolved_keep_decisions",
         "r10_unresolved keep-decisions trigger exists and is enabled",
         "ALTER TABLE internal.r10_unresolved ENABLE TRIGGER r10_unresolved_keep_decisions"),
        # D3's state backfill (d3-states) is block 0010's.
        ("REVOKE UPDATE (state) ON public.accidents FROM ingest",
         "ingest accidents column privileges match the expected set: state", None),
    ],
    "0010s_supplemental_catalog": [
        # Withdrawn by status, never deleted: no grants run revokes a stray DELETE, so the undo is explicit.
        ("GRANT DELETE ON public.supplemental_routes TO ingest",
         "ingest DELETE on public.supplemental_routes matches the expected set",
         "REVOKE DELETE ON public.supplemental_routes FROM ingest"),
        ("GRANT DELETE ON public.supplemental_areas TO ingest",
         "ingest DELETE on public.supplemental_areas matches the expected set",
         "REVOKE DELETE ON public.supplemental_areas FROM ingest"),
    ],
    # 0021 runs after 0020 and before 0011 (re-chain 2026-12-23): verify ranks it 10.7, so at 0021 an absent 0011
    # is expected. Nothing bought is deleted; rerunning the grants revokes a stray DELETE.
    "0021_weather_archive": [
        ("GRANT DELETE ON internal.weather_archive TO ingest",
         "ingest DELETE on internal.weather_archive matches the expected set", None),
        # From 0021 the prune deletes conditions only through the verified-delete functions.
        ("GRANT DELETE ON public.cell_daily_conditions TO ingest",
         "ingest DELETE on public.cell_daily_conditions matches the expected set", None),
        ("GRANT EXECUTE ON FUNCTION internal.prune_archived_year(integer, text, integer) TO app",
         "prune function prune_archived_year(p_bucket integer, p_tz text, p_year integer) is SECURITY DEFINER, "
         "owned by migrator, executable by ingest only",
         "REVOKE EXECUTE ON FUNCTION internal.prune_archived_year(integer, text, integer) FROM app"),
    ],
    "0011_exposure_index": [
        ("GRANT UPDATE ON internal.exposure_index TO ingest",
         "ingest UPDATE on internal.exposure_index matches the expected set", None),
    ],
    "0012_model_registry": [
        ("REVOKE SELECT ON public.canonical_routes FROM ingest",
         "ingest SELECT on public.canonical_routes matches the expected set", None),
    ],
    "head": [
        ("REVOKE SELECT (mp_id) ON public.mp_locations FROM ingest",
         "ingest mp_locations column privileges match the expected set: mp_id", None),
        ("GRANT SELECT (description) ON internal.accidents_raw TO ingest",
         "ingest accidents_raw column privileges match the expected set: description",
         "REVOKE SELECT (description) ON internal.accidents_raw FROM ingest"),
        # Block 0015: the tag table is written by mf-tags-import, never truncated.
        ("GRANT TRUNCATE ON internal.story_death_tags TO ingest",
         "ingest TRUNCATE on internal.story_death_tags matches the expected set",
         "REVOKE TRUNCATE ON internal.story_death_tags FROM ingest"),
        ("REVOKE DELETE ON internal.story_death_tags FROM ingest",
         "ingest DELETE on internal.story_death_tags matches the expected set", None),
    ],
}
PHASE3_FROM = ("0012_model_registry", "head")


def _grants_and_verify(owner_url: str, *, phase3: bool) -> None:
    for grants in [GRANTS_PHASE2] * 2 + ([ROLES_DIR / "grants_phase3.sql"] * 2 if phase3 else []):
        granted = _psql(owner_url, grants, {})
        assert granted.returncode == 0, granted.stdout + granted.stderr
    for script in ("verify_roles.sql", "verify_roles_phase2.sql") + (("verify_roles_phase3.sql",) if phase3 else ()):
        verified = _psql(owner_url, ROLES_DIR / script, {})
        assert verified.returncode == 0, script + verified.stdout + verified.stderr
        assert "PASSED" in verified.stdout


def test_role_scripts_at_each_rollout_revision(role_cleanup, fresh_db):  # noqa: F811
    _require_psql()
    owner_url = _owner_db(fresh_db)
    command.upgrade(_alembic_cfg_as(fresh_db, owner_url), "0003_hist_insufficient_data")
    _as(owner_url, ANALYST_FIXTURE_SQL)
    assert _psql(owner_url, ROLES_DIR / "create_roles.sql", ROLE_PASSWORD_ENV).returncode == 0
    assert _psql(owner_url, CREATE_PHASE2, PHASE2_PASSWORD_ENV).returncode == 0
    _owner_schema_model(owner_url)
    migrator_url = _role_url(fresh_db, "migrator", PASSWORDS["migrator"])
    migrator_cfg = _alembic_cfg_as(fresh_db, migrator_url)

    early = _psql(owner_url, GRANTS_PHASE2, {})
    assert early.returncode != 0
    assert "0004 incomplete (run at 0004_phase2a_foundation or later)" in early.stderr

    ingest = _role_url(fresh_db, "ingest", PHASE2_PASSWORDS["ingest"])
    for revision, mutations in STAGED_MUTATIONS.items():
        command.upgrade(migrator_cfg, revision)
        phase3 = revision in PHASE3_FROM
        if revision == PHASE3_FROM[0]:
            login = _psql(owner_url, ROLES_DIR / "trainer_login_phase3.sql", {"TRAINER_PASSWORD": "t" * 40})
            assert login.returncode == 0, login.stderr
        _grants_and_verify(owner_url, phase3=phase3)

        for broken, check, undo in mutations:
            _as(migrator_url, broken)
            caught = _psql(owner_url, VERIFY_PHASE2, {})
            assert caught.returncode != 0, (revision, broken)
            assert check in caught.stderr, (revision, check, caught.stderr)
            if undo is not None:
                _as(migrator_url, undo)
            _grants_and_verify(owner_url, phase3=phase3)

        if revision == "0004_phase2a_foundation":
            _as(ingest, "SELECT mp_id, latitude, longitude FROM mp_locations")
            _denied(ingest, "SELECT parent_id FROM mp_locations")
            _denied(ingest, "SELECT route_id FROM routes")
            _denied(ingest, "UPDATE accidents SET mp_route_id = NULL WHERE false")

        if revision == "0006_accidents_clean":
            # R3 runs here (Stage B), before 0008: its exact MP reads, and still never url.
            _as(ingest, geocode.MP_LOCATIONS_SQL)
            _as(ingest, geocode.MP_ROUTE_COUNTS_SQL)
            _as(ingest, geocode.STATE_LEVEL_ROUTES_SQL.replace(":ids", "'{}'"))
            _denied(ingest, "SELECT url FROM mp_locations")
            # R3's link clear (r3-v5) runs here too, before R11's block 0007.
            _as(ingest, "UPDATE accidents SET mp_route_id = NULL WHERE false")
            # A partial block (0007's registry without the rest) STOPs the grants with nothing applied.
            _as(migrator_url, "REVOKE DELETE ON public.gnis_summits FROM ingest; "
                "CREATE TABLE public.grid_bucket_series (x int)")
            partial = _psql(owner_url, GRANTS_PHASE2, {})
            assert partial.returncode != 0
            assert "0007 partial" in partial.stderr and "no grant applied" in partial.stderr
            assert _fetch_row(fresh_db, "SELECT has_table_privilege('ingest', 'public.gnis_summits', 'DELETE')") == [
                False]
            caught = _psql(owner_url, VERIFY_PHASE2, {})
            assert caught.returncode != 0
            assert "migration block 0007 is complete or absent" in caught.stderr
            _as(migrator_url, "DROP TABLE public.grid_bucket_series")
            _grants_and_verify(owner_url, phase3=False)

            # A block present after an absent one (one 0008 table, no 0007) STOPs too.
            _as(migrator_url, "REVOKE DELETE ON public.gnis_summits FROM ingest; "
                "CREATE TABLE public.canonical_areas (x int)")
            ahead = _psql(owner_url, GRANTS_PHASE2, {})
            assert ahead.returncode != 0
            assert "0008 present after an absent block" in ahead.stderr and "no grant applied" in ahead.stderr
            assert _fetch_row(fresh_db, "SELECT has_table_privilege('ingest', 'public.gnis_summits', 'DELETE')") == [
                False]
            caught = _psql(owner_url, VERIFY_PHASE2, {})
            assert caught.returncode != 0
            for check in ("migration block 0008 is absent, or every earlier block is present",
                          "migration block 0008 presence matches alembic_version"):
                assert check in caught.stderr, check
            _as(migrator_url, "DROP TABLE public.canonical_areas")
            _grants_and_verify(owner_url, phase3=False)

    # A trailing block missing at head (a bad stamp, a hand drop) looks like an earlier revision to the
    # schema alone; alembic_version says otherwise, so verify fails.
    _as(migrator_url, "DROP TABLE internal.exposure_index")
    missing = _psql(owner_url, VERIFY_PHASE2, {})
    assert missing.returncode != 0
    assert "migration block 0011 presence matches alembic_version" in missing.stderr


def test_grants_and_verify_share_one_block_list():
    def blocks(script: Path) -> list[tuple[str, str]]:
        text_ = script.read_text(encoding="utf-8")
        return re.findall(r"\('(\d{4})', '((?:public|internal)\.\w+)'", text_)

    grants, verify = blocks(GRANTS_PHASE2), blocks(VERIFY_PHASE2)
    assert grants == verify
    assert sorted({rev for rev, _ in grants}) == [*(f"{n:04d}" for n in range(4, 12)), "0015", "0021"]
