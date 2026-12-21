import csv

import pytest

from app.data.repair import held_links, review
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
    assert clean_area_name("Yosemite National Park1,824/408/232/3,056") == "Yosemite National Park"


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


def test_engine_url_needs_the_analyst_variable(monkeypatch):
    from app.config import settings

    monkeypatch.setattr(settings, "ANALYST_DATABASE_URL", None)
    with pytest.raises(SystemExit):
        held_links._engine_url()
    monkeypatch.setattr(settings, "ANALYST_DATABASE_URL",
                        "postgresql://analyst:pw@ep-fixture.example/neondb?sslmode=verify-full")
    assert held_links._engine_url().startswith("postgresql+asyncpg://analyst:pw@ep-fixture.example/neondb")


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
