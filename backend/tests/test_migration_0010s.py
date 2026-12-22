import asyncpg
import pytest
from alembic import command

from tests.pgtest import fetch, migrated_db, requires_pg, run_sql
from tests.test_migrations import _alembic_cfg

pytestmark = requires_pg
TARGET = "0010s_supplemental_catalog"
MP = """
INSERT INTO mp_locations (mp_id, name, parent_id, latitude, longitude) VALUES (900000100, 'Alaska', NULL, NULL, NULL);
INSERT INTO mp_routes (mp_route_id, name, location_id, type, grade) VALUES (900000001, 'Fixture Route', 900000100, 'Trad', '5.9');
INSERT INTO canonical_areas (area_id, parent_id, path, depth, tree_status, state_code, lat, lon, coord_precision,
  coord_source_id, point_key, catalog_version) VALUES
  (900000100, NULL, '900000100', 1, 'us', 'AK', NULL, NULL, 'none', NULL, NULL, 'cat-mp-v1');
"""
SUPP = """
INSERT INTO supplemental_areas (area_id, name, state_code, lat, lon, coord_of, source_url, review_version, facts_sha256)
VALUES (8100000001, 'Fixture Peak', 'AK', 63.07, -151.0, 'summit', 'https://example.org/peak', 'r1', 'h');
INSERT INTO supplemental_routes (route_id, supp_id, name, area_id, type_group, grade, source_url, researched_on, status,
  review_version, facts_sha256)
VALUES (8000000001, 'sr001', 'Fixture Ridge', 8100000001, 'alpine', NULL, 'https://example.org/r', '2026-12-21', 'active',
  'r1', 'h');
INSERT INTO canonical_areas (area_id, parent_id, path, depth, tree_status, state_code, lat, lon, coord_precision,
  coord_source_id, point_key, catalog_version) VALUES
  (8100000001, 900000100, '900000100.8100000001', 2, 'us', 'AK', 63.07, -151.0, 'own', 8100000001, '63.07000:-151.00000',
   'cat-supp-v1');
INSERT INTO canonical_routes (route_id, area_id, type_group, is_boulder, disciplines, type_rule_version, scorable,
  unscorable_reason, facts_sha256, catalog_version) VALUES
  (8000000001, 8100000001, 'alpine', false, '{alpine}', 'rt-supp-v1', true, NULL, 'h', 'cat-supp-v1');
"""
ROUTE = ("INSERT INTO canonical_routes (route_id, area_id, type_group, is_boulder, disciplines, type_rule_version, "
         "scorable, unscorable_reason, facts_sha256, catalog_version) VALUES ")


def test_0010s_checks_clean_and_keeps_both_halves_pinned():
    with migrated_db(seed_sql=MP + SUPP) as name:
        command.check(_alembic_cfg(name))
        rows = fetch(name, "SELECT route_id, catalog_source, mp_route_id, supplemental_route_id FROM canonical_routes")
        assert rows == [(8000000001, "supplemental", None, 8000000001)]
        run_sql(name, ROUTE + "(900000001, 900000100, 'trad', false, '{trad}', 'rt-mp-v3', true, NULL, 'h', 'v')")
        assert fetch(name, "SELECT catalog_source FROM canonical_routes WHERE route_id = 900000001") == [("mp",)]
        # An MP-range id still needs its mp_routes row, a supplemental one its supplemental_routes row.
        with pytest.raises(asyncpg.ForeignKeyViolationError):
            run_sql(name, ROUTE + "(900000999, 900000100, 'trad', false, '{trad}', 'rt-mp-v3', true, NULL, 'h', 'v')")
        with pytest.raises(asyncpg.ForeignKeyViolationError):
            run_sql(name, ROUTE + "(8000000999, 8100000001, 'trad', false, '{trad}', 'rt-supp-v1', true, NULL, 'h', 'v')")
        with pytest.raises(asyncpg.ForeignKeyViolationError):
            run_sql(name, "DELETE FROM supplemental_routes")
        with pytest.raises(asyncpg.CheckViolationError):
            run_sql(name, "INSERT INTO supplemental_areas (area_id, name, state_code, lat, lon, coord_of, source_url, "
                          "review_version, facts_sha256) VALUES (900000555, 'x', 'AK', 1, 1, 'x', 'x', 'x', 'x')")
        run_sql(name, "UPDATE canonical_routes SET scorable = false, unscorable_reason = 'withdrawn' "
                      "WHERE route_id = 8000000001")


def test_0010s_downgrade_refuses_while_supplemental_rows_exist_and_restores_the_fks():
    with migrated_db(TARGET, seed_sql=MP + SUPP) as name:
        with pytest.raises(RuntimeError, match="supplemental rows"):
            command.downgrade(_alembic_cfg(name), "0010_accident_route_links")
        run_sql(name, "DELETE FROM canonical_routes; DELETE FROM canonical_areas WHERE area_id >= 8000000000; "
                      "DELETE FROM supplemental_routes; DELETE FROM supplemental_areas")
        command.downgrade(_alembic_cfg(name), "0010_accident_route_links")
        assert fetch(name, "SELECT to_regclass('public.supplemental_routes')") == [(None,)]
        with pytest.raises(asyncpg.ForeignKeyViolationError):
            run_sql(name, ROUTE + "(900000999, 900000100, 'trad', false, '{trad}', 'rt-mp-v3', true, NULL, 'h', 'v')")
