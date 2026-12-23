import importlib.util
from pathlib import Path

import pytest
from alembic import command

from app.ml.dataset import DatePolicy, daily_eligible
from tests.pgtest import fetch, migrated_db, requires_pg, run_sql
from tests.test_migration_0006 import CLEAN_COLUMNS
from tests.test_migrations import _alembic_cfg

REV_BEFORE = "0021_weather_archive"  # re-chain 2026-12-23
REV_0019 = "0019_accident_date_confidence"
# The view 0020 leaves (re-chain 2026-12-23).
BEFORE_COLUMNS = [*CLEAN_COLUMNS, "death_count", "severity_level", "coord_source"]

SEED = """
INSERT INTO accidents (accident_id, source, date, is_canonical, activity_class, country, date_precision, date_confidence)
VALUES
  (1, 'AAC', '2010-07-02', true, 'climbing', 'US', 'day',   NULL),
  (2, 'AAC', '2010-07-03', true, 'climbing', 'US', 'day',   'exact'),
  (3, 'AAC', '2010-07-04', true, 'climbing', 'US', 'day',   'likely'),
  (4, 'AAC', '2010-07-15', true, 'climbing', 'US', 'month', 'assumed_mid_month'),
  (5, 'AAC', '2010-08-15', true, 'climbing', 'US', 'month', NULL);
"""


def _load():
    path = Path(__file__).resolve().parents[1] / "alembic" / "versions" / f"{REV_0019}.py"
    spec = importlib.util.spec_from_file_location("m0019", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _columns(name: str, view: str) -> list[str]:
    return [r[0] for r in fetch(name, "SELECT column_name::text FROM information_schema.columns "
                                      f"WHERE table_schema = 'public' AND table_name = '{view}' ORDER BY ordinal_position")]


def test_0019_fits_alembic_version_and_extends_0020s_view_verbatim():
    m = _load()
    assert len(REV_0019) <= 32
    assert list(m.EXPECTED_BEFORE) == BEFORE_COLUMNS
    spec20 = importlib.util.spec_from_file_location(
        "m0020", Path(__file__).resolve().parents[1] / "alembic" / "versions" / "0020_accident_coord_source.py")
    assert spec20 is not None and spec20.loader is not None
    m20 = importlib.util.module_from_spec(spec20)
    spec20.loader.exec_module(m20)
    assert "CREATE OR REPLACE VIEW accidents_clean AS " + m.CLEAN_SELECT_0020 == m20.clean_view_sql(m20.NAMES_0014, True)
    spec = importlib.util.spec_from_file_location(
        "m0006", Path(__file__).resolve().parents[1] / "alembic" / "versions" / "0006_accidents_clean.py")
    assert spec is not None and spec.loader is not None
    m6 = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m6)
    assert m.COLUMNS_0006 == m6.COLUMNS


@requires_pg
def test_0019_views_carry_the_tag_and_the_daily_view_keeps_only_day_rows():
    with migrated_db(REV_0019, SEED) as name:
        for view in ("accidents_clean", "accidents_clean_daily"):
            assert _columns(name, view) == [*BEFORE_COLUMNS, "date_confidence"]
        assert fetch(name, "SELECT accident_id, date_confidence FROM accidents_clean_daily ORDER BY 1") == [
            (1, None), (2, "exact"), (3, "likely")]
        assert fetch(name, "SELECT count(*) FROM accidents_clean") == [(5,)]


@requires_pg
@pytest.mark.parametrize(
    "bad",
    [
        "UPDATE accidents SET date_confidence = 'guessed' WHERE accident_id = 1",
        "UPDATE accidents SET date_confidence = 'assumed_mid_month' WHERE accident_id = 1",
        "UPDATE accidents SET date = '2010-07-16' WHERE accident_id = 4",
        "UPDATE accidents SET date_precision = 'day' WHERE accident_id = 4",
    ],
)
def test_0019_checks_refuse_a_bad_tag(bad):
    with migrated_db(REV_0019, SEED) as name:
        with pytest.raises(Exception, match="check"):
            run_sql(name, bad)


@requires_pg
def test_0019_downgrade_refuses_while_tagged_then_restores_0020s_views():
    with migrated_db(REV_0019, SEED) as name:
        with pytest.raises(Exception, match="refusing to downgrade 0019"):
            command.downgrade(_alembic_cfg(name), REV_BEFORE)
        run_sql(name, "UPDATE accidents SET date_confidence = NULL")
        command.downgrade(_alembic_cfg(name), REV_BEFORE)
        for view in ("accidents_clean", "accidents_clean_daily"):
            assert _columns(name, view) == BEFORE_COLUMNS
        assert _columns(name, "accident_conditions")[:2] == ["accident_id", "day_offset"]
        command.upgrade(_alembic_cfg(name), REV_0019)


@requires_pg
def test_0019_upgrade_keeps_the_view_grants():
    views = ("accidents_clean", "accidents_clean_daily", "accident_conditions")
    acl = ("SELECT relname::text, relacl::text FROM pg_class WHERE relnamespace = 'public'::regnamespace "
           "AND relname IN ('accidents_clean', 'accidents_clean_daily', 'accident_conditions') ORDER BY 1")
    with migrated_db(REV_BEFORE) as name:
        run_sql(name, f"GRANT SELECT ON {', '.join(views)} TO PUBLIC")
        before = fetch(name, acl)
        assert all("=r/" in str(a) for _, a in before)
        command.upgrade(_alembic_cfg(name), REV_0019)
        assert fetch(name, acl) == before


@requires_pg
def test_0019_refuses_to_extend_a_view_it_does_not_know():
    with migrated_db(REV_BEFORE) as name:
        run_sql(name, "CREATE OR REPLACE VIEW accidents_clean AS SELECT *, 1 AS extra FROM ("
                      "SELECT accident_id, source, source_id, date, year, date_precision, year_source, year_lo, year_hi, "
                      "state, country, mountain, route, latitude, longitude, coordinates, elevation_meters, "
                      "geocode_precision, accident_type, activity, activity_class, inclusion_flag, injury_severity, "
                      "severity_scale, incident_group_id, mp_route_id, exp_years_climbing, exp_stated_level, "
                      "exp_first_season, guided, source_url, false AS point_trusted FROM accidents) s")
        with pytest.raises(Exception, match="not the view this revision extends"):
            command.upgrade(_alembic_cfg(name), REV_0019)


@pytest.mark.parametrize(
    ("precision", "confidence", "policy", "expected"),
    [
        ("day", None, DatePolicy(), True),
        ("day", "exact", DatePolicy(), True),
        ("day", "likely", DatePolicy(), True),
        ("day", "likely", DatePolicy(likely_weight=0.0), False),
        ("month", "assumed_mid_month", DatePolicy(), False),
        ("month", "assumed_mid_month", DatePolicy(mid_month_daily=True), True),
        ("month", None, DatePolicy(mid_month_daily=True), False),
        ("year", None, DatePolicy(mid_month_daily=True), False),
    ],
)
def test_daily_eligible(precision, confidence, policy, expected):
    assert daily_eligible(precision, confidence, policy) is expected


def test_date_policy_refuses_a_weight_outside_0_1():
    with pytest.raises(ValueError):
        DatePolicy(likely_weight=1.5)
