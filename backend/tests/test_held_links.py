import argparse
import asyncio
import csv
import json
from contextlib import contextmanager

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import create_async_engine

from app.data.repair import held_links, legacy_links, review
from app.data.repair.held_links import (
    HIGH, LEAVE, LINK, LOW, CatalogRoute, HeldRow, candidate_ids, clean_area_name, name_index, name_key,
    place_match, propose, propose_all, state_relation,
)


def _row(**kw):
    base = dict(accident_id=1, hold="r3_unlinked", r3_method="fallback_state_contradiction", state="Alaska",
                place_text="Mount McKinley, Denali Pass", route_text="Fixture Arete", legacy_name="Fixture Arete",
                cleared_id=900000001, legacy_mp_id=900000001)
    return HeldRow(**(base | kw))


def _route(rid, name, state, areas, level=False):
    return CatalogRoute(rid, name, state, tuple(areas), level)


WRONG_STATE = _route(900000001, "Fixture Arete", "CA", ["Sierra Fixture", "Butt Fixture Rock"])
DENALI = _route(900000002, "Fixture Arete", "AK", ["Alaska Range", "Denali"])
STATE_ROOT = _route(900000003, "Cassin Ridge", "AK", [], level=True)


def test_name_key_drops_route_filler_and_apostrophes():
    assert name_key("West Buttress route") == name_key("West Buttress")
    assert name_key("Mother’s Day") == name_key("Mothers Day")
    assert name_key("The") == "the"


def test_clean_area_name_strips_scraped_counters():
    assert clean_area_name("Fixture Park12/34/5,678") == "Fixture Park"


def test_state_relation():
    assert state_relation(_row(), DENALI) == "same"
    assert state_relation(_row(), WRONG_STATE) == "other"
    assert state_relation(_row(state=None), DENALI) == "unknown"
    assert state_relation(_row(state="British Columbia"), DENALI) == "foreign"


def test_place_match_uses_the_denali_alias_and_skips_unrelated_places():
    assert place_match(_row(), DENALI) == "denali"
    assert place_match(_row(), WRONG_STATE) is None


def test_place_match_needs_whole_tokens():
    route = _route(900000004, "Fixture Line", "CO", ["Rocky Mountain National Park", "Longs Peak"])
    assert place_match(_row(place_text="Rocky Mountain National Park, Longs Peak"), route) is not None
    assert place_match(_row(place_text="Rocky Mountains, Mount Rundle"), route) is None


def test_old_link_in_another_state_is_left_unlinked_with_high_confidence():
    p = propose(_row(), [WRONG_STATE])
    assert (p.action, p.route_id, p.confidence) == (LEAVE, None, HIGH)
    assert "another state" in p.reason


def test_a_unique_name_place_state_match_is_a_confident_link():
    p = propose(_row(), [WRONG_STATE, DENALI])
    assert (p.action, p.route_id, p.confidence) == (LINK, DENALI.route_id, HIGH)
    assert p.candidates == (WRONG_STATE.route_id, DENALI.route_id)


def test_several_matches_lower_the_confidence():
    twin = _route(900000005, "Fixture Arete", "AK", ["Denali"])
    p = propose(_row(), [DENALI, twin])
    assert (p.action, p.route_id, p.confidence) == (LINK, DENALI.route_id, LOW)


def test_blank_state_match_is_only_ever_a_low_confidence_link():
    p = propose(_row(state=""), [DENALI])
    assert (p.action, p.confidence) == (LINK, LOW)
    assert "r3-v7 d1" in p.reason


def test_blank_state_with_a_place_mismatch_stays_unlinked():
    p = propose(_row(state="", place_text="Rocky Mountains, Mount Andromeda"), [WRONG_STATE])
    assert (p.action, p.confidence) == (LEAVE, HIGH)


def test_state_level_route_stays_off_under_d2():
    p = propose(_row(route_text="Cassin Ridge", legacy_name="Cassin Ridge"), [STATE_ROOT])
    assert (p.action, p.confidence) == (LEAVE, HIGH)
    assert "r3-v7 d2" in p.reason


def test_name_and_state_without_place_goes_to_the_owner():
    elsewhere = _route(900000006, "Fixture Arete", "AK", ["Chugach Fixture"])
    p = propose(_row(), [elsewhere])
    assert (p.action, p.confidence) == (LEAVE, LOW)
    assert "not an area in our MP copy" in p.reason
    located = propose(_row(), [elsewhere], {"AK": frozenset({"denali pass", "chugach fixture"})})
    assert (located.action, located.confidence) == (LEAVE, HIGH)


def test_foreign_state_is_never_linked():
    p = propose(_row(state="Canada"), [DENALI])
    assert (p.action, p.confidence) == (LEAVE, HIGH)
    assert "outside the US" in p.reason


def test_no_candidates():
    p = propose(_row(), [])
    assert p.action == LEAVE and "not in the catalog" in p.reason


def test_candidate_ids_search_by_name_only_inside_the_record_state():
    catalog = {r.route_id: r for r in (WRONG_STATE, DENALI, STATE_ROOT)}
    idx = name_index(catalog.values())
    assert candidate_ids(_row(), idx, catalog) == [WRONG_STATE.route_id, DENALI.route_id]
    assert candidate_ids(_row(state=None), idx, catalog) == [WRONG_STATE.route_id]
    assert candidate_ids(_row(cleared_id=900000099, legacy_mp_id=None, state="Utah"), idx, catalog) == []


def test_propose_all_end_to_end():
    catalog = {r.route_id: r for r in (WRONG_STATE, DENALI)}
    [p] = propose_all([_row()], catalog)
    assert p.route_id == DENALI.route_id


def test_export_never_carries_narrative_and_lands_in_review_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(review, "REVIEW_DIR", tmp_path)
    catalog = {r.route_id: r for r in (WRONG_STATE, DENALI)}
    row = _row()
    proposals = propose_all([row], catalog)
    out = tmp_path / "held.csv"
    review._write(out, held_links.export_rows(proposals, catalog, {1: row}), held_links.EXPORT_COLUMNS,
                  "owner_decision")
    [line] = list(csv.DictReader(out.open()))
    assert line["proposal"] == LINK and line["route_area"] == "Alaska Range > Denali"
    assert line["owner_decision"] == ""
    assert "description" not in line
    with pytest.raises(ValueError):
        review._write(tmp_path.parent / "elsewhere.csv", [], held_links.EXPORT_COLUMNS, "owner_decision")


ANALYST = "postgresql://analyst:pw@ep-fixture.example/neondb?sslmode=verify-full"


@pytest.mark.parametrize("url, target, message", [
    (ANALYST, None, "TARGET_HOST is unset"),
    (ANALYST, "", "TARGET_HOST is unset"),
    (None, "ep-fixture.example", "ANALYST_DATABASE_URL is not set"),
    (ANALYST, "ep-other.example", "does not point at TARGET_HOST"),
])
def test_the_analyst_url_needs_an_explicit_matching_target(url, target, message):
    # Review of PR #50: the CLI refused nothing about the host, so a shell that forgot to retarget
    # would read whatever host the env file names (prod).
    with pytest.raises(SystemExit, match=message):
        held_links.analyst_url(url, target)


@pytest.mark.parametrize("target", ["ep-fixture.example", "EP-Fixture.example", "production"])
def test_the_analyst_url_on_its_target_is_asyncpg_without_query(target):
    url = held_links.analyst_url(ANALYST, target)
    assert url == "postgresql+asyncpg://analyst:pw@ep-fixture.example/neondb"


def test_engine_url_reads_settings_and_the_shell_target(monkeypatch):
    from app.config import settings

    monkeypatch.setattr(settings, "ANALYST_DATABASE_URL", ANALYST)
    monkeypatch.delenv("TARGET_HOST", raising=False)
    with pytest.raises(SystemExit, match="TARGET_HOST is unset"):
        held_links._engine_url()
    monkeypatch.setenv("TARGET_HOST", "ep-fixture.example")
    assert held_links._engine_url().startswith("postgresql+asyncpg://analyst:pw@ep-fixture.example/neondb")


def test_the_module_docstring_runs_through_the_target_checking_helper():
    doc = held_links.__doc__ or ""
    assert "ANALYSTMOD app.data.repair.held_links" in doc and "uv run python -m" not in doc


class _FakeConn:
    def __init__(self, log):
        self.log = log

    async def execute(self, stmt, *a, **k):
        self.log.append(str(stmt))

    async def rollback(self):
        self.log.append("ROLLBACK")

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        self.log.append("CLOSE")


class _FakeEngine:
    def __init__(self):
        self.log = []

    def connect(self):
        return _FakeConn(self.log)

    async def dispose(self):
        self.log.append("DISPOSE")


def test_read_only_sets_the_transaction_first_and_always_rolls_back():
    async def work(conn):
        await conn.execute("SELECT 1")
        return "done"

    async def boom(conn):
        await conn.execute("SELECT 1")
        raise RuntimeError("x")

    engine = _FakeEngine()
    assert asyncio.run(held_links.read_only(engine, work)) == "done"
    assert engine.log == ["SET TRANSACTION READ ONLY", "SELECT 1", "ROLLBACK", "CLOSE", "DISPOSE"]
    engine = _FakeEngine()
    with pytest.raises(RuntimeError):
        asyncio.run(held_links.read_only(engine, boom))
    assert engine.log == ["SET TRANSACTION READ ONLY", "SELECT 1", "ROLLBACK", "CLOSE", "DISPOSE"]


def test_similar_but_different_route_names_never_match():
    west_face = _route(900000007, "West Face", "AK", ["Denali"])
    assert propose(_row(route_text="West Buttress"), [west_face]).action == LEAVE


def test_legacy_route_name_counts_only_when_the_record_has_none():
    assert held_links.record_route(_row(route_text="Arrow", legacy_name="Gargoyle")) == "arrow"
    assert held_links.record_route(_row(route_text=None, legacy_name="Gargoyle")) == "gargoyle"


def test_place_text_drops_repeated_segments():
    assert held_links.place_text("Yosemite Valley, El Capitan", "Yosemite Valley, El Capitan") == "Yosemite Valley, El Capitan"
    assert held_links.place_text(None, "Tahquitz Rock") == "Tahquitz Rock"


def test_common_route_names_are_never_confident_links():
    ridge = _route(900000008, "East Ridge", "AK", ["Denali"])
    p = propose(_row(route_text="East Ridge route"), [ridge])
    assert (p.action, p.route_id, p.confidence) == (LINK, ridge.route_id, LOW)


def test_a_match_only_on_a_broad_area_is_low_confidence():
    broad = CatalogRoute(900000009, "Fixture Arete", "AK", ("Denali", "Fixture Wall"), False, (2000, 12))
    p = propose(_row(place_text="Denali, Somewhere Else"), [broad])
    assert (p.action, p.confidence) == (LINK, LOW) and "2000 routes" in p.reason
    specific = propose(_row(place_text="Denali, Fixture Wall"), [broad])
    assert (specific.action, specific.confidence) == (LINK, HIGH)


def test_known_places_index_skips_the_state_root():
    assert held_links.known_places([DENALI]) == {"AK": frozenset({"alaska range", "denali"})}


# Postgres-backed (review of PR #50): the loaders and the read-only CLI path against a migrated
# database, on test_legacy_links' fixture world.
from tests.pgtest import migrated_db, requires_pg, run_on_conn, run_sql, sa_url  # noqa: E402
from tests.test_legacy_links import PIN, SEED, _ns, _prepare, _r3_link_revision  # noqa: E402

HELD_SETUP = ";".join([
    # 2: R3 cleared the very link its legacy route carries. 6: R3 cleared a different id.
    _r3_link_revision(2, "900000012", None, "r3-v5"),
    _r3_link_revision(6, "900000011", None, "r3-v5"),
    # 5: cleared, then a later R3 rule restored it: the latest revision is not a clear.
    _r3_link_revision(5, "900000011", None, "r3-v5"),
    _r3_link_revision(5, None, "900000011", "r3-v6"),
    # 7: cleared but owner-decided; 9: cleared but LLM-linked. Neither is held.
    _r3_link_revision(7, "900000011", None, "r3-v5"),
    _r3_link_revision(9, "900000011", None, "r3-v5"),
    "INSERT INTO internal.r10_unresolved (accident_id, reason, owner_decision) VALUES (7, 'legacy_route_no_mp_id', 'no_link')",
    "INSERT INTO accident_legacy_links (accident_id, route_id, method, r10_version, llm_call_id) "
    "VALUES (9, 900000011, 'llm', 'fixture', gen_random_uuid())",
    # 3: no link of its own and R3 contradicts its point: held as r3_contradicted.
    "UPDATE accidents SET geocode_method = 'fallback_state_contradiction' WHERE accident_id = 3",
    "UPDATE accidents SET state = 'Colorado', mountain = 'Fixture Crag', location = 'Fixture Canyon', "
    "route = 'Fixture Dihedral' WHERE accident_id = 2",
])
EXPECTED_HELD = [
    HeldRow(2, "r3_unlinked", "fixture", "Colorado", "Fixture Crag, Fixture Canyon", "Fixture Dihedral",
            "Fixture Dihedral", 900000012, 900000012),
    HeldRow(3, "r3_contradicted", None, None, "", None, "Fixture Dihedral Direct", None, None),
    HeldRow(6, "r3_unlinked_mismatch", "fixture", None, "", None, "Fixture Gone", 900000011, 900000099),
]


@contextmanager
def _held_world():
    with migrated_db(PIN, seed_sql=SEED) as name:
        _prepare(name)
        run_sql(name, HELD_SETUP)
        yield name


@requires_pg
def test_load_held_is_exactly_what_r10_holds():
    with _held_world() as name:
        held = run_on_conn(name, held_links.load_held)
        r10 = run_on_conn(name, lambda c: legacy_links.run_r10(c, _ns()))
    assert held == EXPECTED_HELD
    assert (r10["r3_unlinked"], r10["r3_unlinked_mismatch"], r10["r3_contradicted"]) == (1, 1, 1)


@requires_pg
def test_load_catalog_reads_the_area_chain_below_the_state_root_and_route_counts():
    extra = ("INSERT INTO mp_locations (mp_id, name, parent_id, latitude, longitude) VALUES "
             "(900000120, 'Fixture Wall', 900000110, 40.001, -105.301);"
             "INSERT INTO mp_routes (mp_route_id, name, location_id, type, grade) VALUES "
             "(900000014, 'Fixture Wall Line', 900000120, 'Trad', '5.11a');")
    with migrated_db(PIN, seed_sql=SEED + extra) as name:
        _prepare(name)
        catalog = run_on_conn(name, held_links.load_catalog)
    assert catalog == {
        900000011: CatalogRoute(900000011, "Fixture Arete", "CO", ("Fixture Crag",), False, (3,)),
        900000012: CatalogRoute(900000012, "Fixture Dihedral", "CO", ("Fixture Crag",), False, (3,)),
        900000014: CatalogRoute(900000014, "Fixture Wall Line", "CO", ("Fixture Crag", "Fixture Wall"), False, (3, 1)),
    }


@requires_pg
def test_main_runs_read_only_and_writes_only_the_review_csv(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(review, "REVIEW_DIR", tmp_path)
    with _held_world() as name:
        monkeypatch.setattr(held_links, "_engine_url", lambda: sa_url(name))
        before = run_on_conn(name, lambda c: c.execute(text("SELECT count(*) FROM accident_legacy_links")))
        asyncio.run(held_links._main(argparse.Namespace(out=str(tmp_path / "held.csv"), overwrite=False)))
        after = run_on_conn(name, lambda c: c.execute(text("SELECT count(*) FROM accident_legacy_links")))
    summary = json.loads(capsys.readouterr().out)
    assert summary["held"] == 3 and summary["held_version"] == held_links.HELD_VERSION
    assert [r["accident_id"] for r in csv.DictReader((tmp_path / "held.csv").open())] == ["2", "3", "6"]
    assert before == after


@requires_pg
def test_the_read_only_session_cannot_write():
    async def write(conn):
        await conn.execute(text("INSERT INTO mountains (mountain_id, name) VALUES (900000901, 'Fixture Write')"))

    async def read_only_flag(conn):
        return (await conn.execute(text("SHOW transaction_read_only"))).scalar_one()

    with migrated_db(PIN, seed_sql=SEED) as name:
        assert asyncio.run(held_links.read_only(create_async_engine(sa_url(name)), read_only_flag)) == "on"
        with pytest.raises(DBAPIError, match="read-only transaction"):
            asyncio.run(held_links.read_only(create_async_engine(sa_url(name)), write))
        assert run_on_conn(name, lambda c: c.execute(text(
            "SELECT count(*) FROM mountains WHERE mountain_id = 900000901"))) == [(0,)]
