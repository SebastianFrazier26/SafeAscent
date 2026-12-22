"""0015: trigram indexes serve the typeahead's ILIKE (perf audit 2026-12-21)."""

from alembic import command

from tests.pgtest import fetch, migrated_db, requires_pg, run_sql
from tests.test_migrations import _alembic_cfg

pytestmark = requires_pg
TARGET = "0015_search_trgm_indexes"


def test_0015_indexes_serve_ilike_and_downgrade_drops_them():
    with migrated_db(revision=TARGET) as name:
        assert fetch(name, "SELECT indexname FROM pg_indexes WHERE indexname LIKE '%_name_trgm' ORDER BY 1") == [
            ("mp_locations_name_trgm",), ("mp_routes_name_trgm",)]
        run_sql(name, "INSERT INTO mp_routes (mp_route_id, name, type) "
                      "SELECT 900000000 + g, md5(g::text), 'Trad' FROM generate_series(1, 50000) g; ANALYZE mp_routes")
        plan = fetch(name, "EXPLAIN SELECT * FROM mp_routes WHERE name ILIKE '%' || md5('7') || '%' ESCAPE '\\'")
        assert any("mp_routes_name_trgm" in line for (line,) in plan), plan
        command.downgrade(_alembic_cfg(name), "0014_multi_fatal_severity")
        assert fetch(name, "SELECT count(*) FROM pg_indexes WHERE indexname LIKE '%_name_trgm'") == [(0,)]


def test_owner_script_creates_the_extension():
    from pathlib import Path

    sql = (Path(__file__).resolve().parents[1] / "db" / "owner" / "extensions_search.sql").read_text()
    assert "CREATE EXTENSION IF NOT EXISTS pg_trgm;" in sql
