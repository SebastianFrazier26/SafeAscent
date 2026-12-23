"""Perf PR C (2026-12-21): the location breadcrumb is one recursive query, with the old loop's
output: most general first, stopped at a state, at most 15 levels, and no repeat on a cycle."""

from typing import Any

import pytest
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from app.api.v1.mp_routes import BREADCRUMB_MAX_DEPTH, get_location_breadcrumb
from tests.pgtest import migrated_db, requires_pg, run_on_engine

pytestmark = requires_pg

# 900000001 (Colorado) <- 2 <- 3 <- 4; 900000010 <-> 900000011 is a cycle; 900000100.. a 20-level chain.
SEED = """
INSERT INTO mp_locations (mp_id, name, parent_id) VALUES
  (900000001, 'Colorado', NULL), (900000002, 'Example Park', 900000001),
  (900000003, 'Example Dome', 900000002), (900000004, 'Example Face', 900000003),
  (900000010, 'Loop A', 900000011), (900000011, 'Loop B', 900000010);
INSERT INTO mp_locations (mp_id, name, parent_id)
  SELECT 900000100 + g, 'Level ' || g, CASE WHEN g = 0 THEN NULL ELSE 900000100 + g - 1 END
  FROM generate_series(0, 19) g;
"""


@pytest.fixture(scope="module")
def db() -> Any:
    with migrated_db(seed_sql=SEED) as name:
        yield name


def _crumb(name: str, location_id: int, exclude_states: bool = True) -> tuple[str, int]:
    async def go(engine: AsyncEngine) -> tuple[str, int]:
        statements = 0

        async with AsyncSession(engine) as session:
            real = session.execute

            async def counting(*args: Any, **kwargs: Any) -> Any:
                nonlocal statements
                statements += 1
                return await real(*args, **kwargs)

            session.execute = counting  # type: ignore[method-assign]
            return await get_location_breadcrumb(session, location_id, exclude_states), statements

    return run_on_engine(name, go)


def test_chain_stops_at_the_state_in_one_query(db):
    assert _crumb(db, 900000004) == ("Example Park → Example Dome → Example Face", 1)
    assert _crumb(db, 900000004, exclude_states=False)[0] == (
        "Colorado → Example Park → Example Dome → Example Face")


def test_missing_location_is_empty(db):
    assert _crumb(db, 900009999)[0] == ""


def test_a_cycle_is_walked_once(db):
    assert _crumb(db, 900000010)[0] == "Loop B → Loop A"


def test_depth_is_capped_at_the_old_limit(db):
    crumb = _crumb(db, 900000119)[0].split(" → ")
    assert len(crumb) == BREADCRUMB_MAX_DEPTH == 15
    assert crumb[0] == "Level 5" and crumb[-1] == "Level 19"
