import asyncio
import importlib.util
import uuid
from pathlib import Path

from alembic import command

from app.ml import incidents
from tests.pgtest import fetch, migrated_db, requires_pg, run_sql
from tests.test_migration_0006 import CLEAN_COLUMNS
from tests.test_migrations import ADMIN_URL, _alembic_cfg, _execute

REV_PREV = "0010s_supplemental_catalog"  # re-chained after 0010s (2026-12-22)
REV_0014 = "0014_multi_fatal_severity"
VERSIONS = Path(__file__).resolve().parents[1] / "alembic" / "versions"

# Group 10: three park-service decedents (one loaded twice) and the AAC report of the same
# accident, which is the head. Group 20: one decedent plus its AAC report. 30: a lone decedent.
# 9: a lone AAC fatal whose narrative may name several deaths: no structured count. Group 50: an
# AAC head with no severity, merged with a park-service death record, is fatal.
SEED = """
INSERT INTO accidents (accident_id, source, source_id, injury_severity, incident_group_id, is_canonical,
  activity_class, country, date_precision) VALUES
  (1, 'AAC', 'a1', 'Fatal', 10, true,  'climbing', 'US', 'day'),
  (2, 'NPS', '7',  'fatal', 10, false, 'climbing', 'US', 'day'),
  (3, 'NPS', '8',  'fatal', 10, false, 'climbing', 'US', 'day'),
  (4, 'NPS', '8',  'fatal', 10, false, 'climbing', 'US', 'day'),
  (5, 'nps', NULL, 'fatal', 10, false, 'climbing', 'US', 'day'),
  (6, 'NPS', '9',  'fatal', 20, true,  'climbing', 'US', 'month'),
  (7, 'AAC', 'a2', 'fatal', 20, false, 'climbing', 'US', 'month'),
  (8, 'NPS', '11', 'fatal', NULL, true, 'climbing', 'US', 'day'),
  (9, 'AAC', 'a3', ' Fatal ', NULL, true, 'climbing', 'US', 'day'),
  (11, 'AAC', 'a4', '', NULL, true, 'climbing', 'US', 'day'),
  (12, 'AAC', 'a5', NULL, 50, true, 'climbing', 'US', 'day'),
  (13, 'NPS', '12', 'fatal', 50, false, 'climbing', 'US', 'day');
"""


def _load(name: str):
    spec = importlib.util.spec_from_file_location(name, VERSIONS / f"{name}.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_0014_literals_match_the_model_and_0006():
    m = _load(REV_0014)
    assert (m.MULTI_FATAL_LEVEL, m.MULTI_FATAL_MIN_DEATHS) == (incidents.MULTI_FATAL_LEVEL,
                                                               incidents.MULTI_FATAL_MIN_DEATHS)
    m6 = _load("0006_accidents_clean")
    assert m.COLUMNS_0006 == m6.COLUMNS
    assert m.down_revision == REV_PREV and len(REV_0014) <= 32


@requires_pg
def test_0014_counts_park_service_decedents_and_tags_multi_fatal():
    with migrated_db(REV_0014, SEED) as name:
        rows = fetch(name, "SELECT accident_id, death_count, severity_level FROM accidents_clean ORDER BY 1")
        # 1: ids 7 and 8 (8 loaded twice) and the id-less row 5 make three; 6: one; 8: one; 9 and 11: no count.
        assert rows == [(1, 3, "multi_fatal"), (6, 1, "fatal"), (8, 1, "fatal"), (9, None, "fatal"),
                        (11, None, None), (12, 1, "fatal")]
        assert fetch(name, "SELECT accident_id FROM accidents_clean_daily ORDER BY 1") == [(1,), (8,), (9,), (11,), (12,)]
        for view in ("accidents_clean", "accidents_clean_daily"):
            cols = fetch(name, "SELECT column_name::text FROM information_schema.columns "
                               f"WHERE table_schema = 'public' AND table_name = '{view}' ORDER BY ordinal_position")
            assert [c for (c,) in cols] == [*CLEAN_COLUMNS, "death_count", "severity_level"]


@requires_pg
def test_0014_downgrade_restores_the_0006_views():
    with migrated_db(REV_0014, SEED) as name:
        command.downgrade(_alembic_cfg(name), REV_PREV)
        cols = fetch(name, "SELECT column_name::text FROM information_schema.columns "
                           "WHERE table_schema = 'public' AND table_name = 'accidents_clean' ORDER BY ordinal_position")
        assert [c for (c,) in cols] == CLEAN_COLUMNS
        assert fetch(name, "SELECT accident_id FROM accidents_clean ORDER BY 1") == [(1,), (6,), (8,), (9,), (11,), (12,)]


VIEWDEFS = ("SELECT c.relname::text, pg_get_viewdef(c.oid) FROM pg_class c "
            "WHERE c.relnamespace = 'public'::regnamespace "
            "AND c.relname IN ('accidents_clean', 'accidents_clean_daily', 'accident_conditions') ORDER BY 1")
ACLS = ("SELECT c.relname::text, coalesce(r.rolname, 'PUBLIC')::text, a.privilege_type::text, a.is_grantable "
        "FROM pg_class c CROSS JOIN LATERAL aclexplode(c.relacl) a LEFT JOIN pg_roles r ON r.oid = a.grantee "
        "WHERE c.relnamespace = 'public'::regnamespace AND a.grantee <> c.relowner "
        "AND c.relname IN ('accidents_clean', 'accidents_clean_daily', 'accident_conditions') ORDER BY 1, 2, 3")


@requires_pg
def test_0014_round_trip_keeps_accident_conditions_and_the_views_grants():
    # accident_conditions (0007) reads accidents_clean_daily: upgrade must replace in place under
    # it, downgrade must drop and rebuild it with 0007's definition and every grant.
    assert ADMIN_URL is not None
    role = f"t0014_{uuid.uuid4().hex[:10]}"
    asyncio.run(_execute(ADMIN_URL, f'CREATE ROLE "{role}" NOLOGIN'))
    try:
        with migrated_db(REV_PREV, SEED) as name:
            before = fetch(name, VIEWDEFS)
            assert [v for v, _ in before] == ["accident_conditions", "accidents_clean", "accidents_clean_daily"]
            command.upgrade(_alembic_cfg(name), REV_0014)
            after_up = dict(fetch(name, VIEWDEFS))
            assert after_up["accident_conditions"] == dict(before)["accident_conditions"]
            run_sql(name, f'GRANT SELECT ON accidents_clean, accident_conditions TO "{role}"; '
                          f'GRANT SELECT ON accidents_clean_daily TO "{role}" WITH GRANT OPTION; '
                          "GRANT SELECT ON accident_conditions TO PUBLIC")
            granted = fetch(name, ACLS)
            assert {("accident_conditions", role, "SELECT", False), ("accidents_clean_daily", role, "SELECT", True),
                    ("accident_conditions", "PUBLIC", "SELECT", False)} <= set(granted)

            command.downgrade(_alembic_cfg(name), REV_PREV)
            assert fetch(name, VIEWDEFS) == before
            assert fetch(name, ACLS) == granted
            assert fetch(name, "SELECT count(*) FROM accident_conditions") == [(0,)]
    finally:
        asyncio.run(_execute(ADMIN_URL, f'DROP ROLE IF EXISTS "{role}"'))
