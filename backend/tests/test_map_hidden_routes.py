"""0016 (2026-12-21): the routes the map hides are rows in map_hidden_routes, not names in code."""


from pathlib import Path

import pytest
from alembic import command

from tests.pgtest import fetch, migrated_db, requires_pg, run_sql
from tests.test_migrations import _alembic_cfg
from tests.test_model_scores_api import JULY

BACKEND = Path(__file__).resolve().parents[1]
APPLY_SQL = BACKEND / "db" / "owner" / "data_map_hidden_routes.sql"
NAMES = """
INSERT INTO mp_routes (mp_route_id, name, location_id, type) VALUES
  (900000071, 'Itchy Bitchy', 900000110, 'Trad'), (900000072, 'Rompin'' With The Rattlers', 900000110, 'Trad'),
  (900000073, 'Itchy Bitchy Direct', 900000110, 'Trad');
"""


def _apply_sql() -> str:
    # The psql meta-commands are the script's own guard; the statements run as they are.
    body = "\n".join(line for line in APPLY_SQL.read_text().splitlines() if not line.startswith("\\"))
    return body.replace("SET LOCAL ROLE migrator;", "")


def test_the_names_are_no_longer_in_code():
    source = (BACKEND / "app" / "api" / "v1" / "mp_routes.py").read_text().lower()
    assert "itchy bitchy" not in source and "rattlers" not in source


@pytest.mark.parametrize("path", ["/api/v1/mp-routes/map", "/api/v1/mp-routes/map-with-safety"])
def test_apply_step_hides_exactly_the_old_set(test_client, seeded_scores, path):
    run_sql(seeded_scores.db, NAMES)
    shown = {r["mp_route_id"] for r in test_client.get(path, params=JULY).json()["routes"]}
    assert {900000071, 900000072, 900000073} <= shown  # no rows yet: nothing hidden
    run_sql(seeded_scores.db, _apply_sql())
    run_sql(seeded_scores.db, _apply_sql())  # idempotent
    assert fetch(seeded_scores.db, "SELECT mp_route_id, reason FROM map_hidden_routes ORDER BY 1") == [
        (900000071, "bad_coordinates"), (900000072, "bad_coordinates")]
    shown = {r["mp_route_id"] for r in test_client.get(path, params=JULY).json()["routes"]}
    assert 900000071 not in shown and 900000072 not in shown
    assert {900000001, 900000073} <= shown  # a similar name is not hidden


@requires_pg
def test_0016_refuses_to_downgrade_with_rows():
    with migrated_db(revision="0016_map_hidden_routes") as name:
        run_sql(name, "INSERT INTO map_hidden_routes (mp_route_id, reason) VALUES (900000071, 'bad_coordinates')")
        with pytest.raises(RuntimeError, match="refusing to downgrade 0016"):
            command.downgrade(_alembic_cfg(name), "0015_search_trgm_indexes")
        run_sql(name, "DELETE FROM map_hidden_routes")
        command.downgrade(_alembic_cfg(name), "0015_search_trgm_indexes")
        assert fetch(name, "SELECT to_regclass('public.map_hidden_routes') IS NULL") == [(True,)]
