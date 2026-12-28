import argparse
import asyncio
import csv
import importlib.util
import json
import math
from pathlib import Path

import pytest
from alembic import command
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from app.data.repair import nominatim, review
from app.data.repair import open_points as op
from app.data.repair.__main__ import STEPS, build_parser
from app.data.repair.framework import REPAIRABLE_FIELDS
from app.data.repair.geocode import R3_VERSION, run_r3
from app.ml.dataset import apply_google_fallback
from app.ml.incidents import IncidentRow
from tests.pgtest import fetch, migrated_db, requires_pg, run_sql, sa_url
from tests.test_migrations import _alembic_cfg

SUMMIT = op.Feature("gnis", "gnis:10", "Fixture Summit", "CO", 40.5, -105.5)
WALL = op.Feature("mp_area", "mp:900000120", "Fixture Wall", "CO", 39.6, -105.9)
TWIN_A = op.Feature("gnis", "gnis:11", "Twin Knob", "CO", 39.0, -106.0)
TWIN_B = op.Feature("gnis", "gnis:12", "Twin Knob", "CO", 38.0, -107.0)
GNIS = op.NameIndex([(op.open_key(f.name), f) for f in (SUMMIT, TWIN_A, TWIN_B)])
MP = op.NameIndex([(op.open_key(WALL.name), WALL)])


def _row(mountain=None, location=None, state="CO", google=(40.51, -105.51), catalog=None, raw_state=None):
    return op.OpenRow(1, state, raw_state or state, mountain, location, google, catalog)


def _osm(name, lat, lon, kind="peak", category="natural", state="CO", osm_id=1):
    return {"osm_type": "node", "osm_id": osm_id, "lat": lat, "lon": lon, "name": name, "category": category,
            "type": kind, "state": state}


@pytest.mark.parametrize("lat,lon,google", [
    (40.0150712, -105.2705456, True),  # Google's 7 decimals
    (40.01507, -105.2705, True),
    (40.0151, -105.2705, False),  # hand-placed, 4 decimals
    (40.0, -105.0, False),
    (None, -105.27054, False),
])
def test_google_like_counts_decimals_on_either_coordinate(lat, lon, google):
    assert op.google_like(lat, lon) is google


def test_name_keys_take_whole_fields_then_parts_and_skip_the_state_and_short_keys():
    row = _row("Mt. Fixture Summit", "Fixture Wall, Colorado (Big Area)", raw_state="Colorado")
    assert op.name_keys(row) == ["fixture summit", "fixture wall colorado big area", "fixture wall", "big area"]


def test_catalog_point_wins_over_a_name_match():
    cat = op.CatalogPoint(900000110, "CO", 40.2, -105.3, "own")
    d = op.decide(_row("Fixture Summit", catalog=cat), (GNIS, MP), {})
    assert (d.outcome, d.point, d.precision) == ("catalog", (40.2, -105.3), "crag")
    inherited = op.decide(_row("Fixture Summit", catalog=op.CatalogPoint(9, "CO", 40.2, -105.3, "inherited")), (GNIS, MP), {})
    assert inherited.precision == "area"


def test_a_catalog_point_in_another_state_is_not_used():
    cat = op.CatalogPoint(900000110, "UT", 40.2, -105.3, "own")
    d = op.decide(_row("Fixture Summit", catalog=cat), (GNIS, MP), {})
    assert (d.outcome, d.point) == ("gnis", (40.5, -105.5))


def test_gnis_is_tried_before_mp_and_mountain_before_location():
    both = op.NameIndex([(op.open_key("Fixture Summit"), op.Feature("mp_area", "mp:900000999", "Fixture Summit", "CO", 40.5, -105.5))])
    assert op.decide(_row("Fixture Summit"), (GNIS, both), {}).outcome == "gnis"
    d = op.decide(_row("Fixture Wall", "Fixture Summit", google=(39.61, -105.91)), (GNIS, MP), {})
    assert (d.outcome, d.point) == ("mp_area", (39.6, -105.9))


def test_a_far_unique_match_is_a_review_candidate_not_a_move():
    d = op.decide(_row("Fixture Summit", google=(37.0, -108.0)), (GNIS, MP), {"Fixture Summit, CO": []})
    assert d.outcome == "review" and d.point is None
    assert [c.ref for c in d.candidates] == ["gnis:10"] and d.candidates[0].km > 300


def test_a_name_of_several_separate_places_is_ambiguous_even_near_one():
    d = op.decide(_row("Twin Knob", google=(39.01, -106.01)), (GNIS, MP), {"Twin Knob, CO": []})
    assert d.outcome == "review"
    assert [c.ref for c in d.candidates] == ["gnis:11", "gnis:12"]
    assert d.candidates[0].note == "2 with this name"


def test_features_within_two_km_are_one_place():
    close = op.Feature("gnis", "gnis:13", "Twin Knob", "CO", 39.01, -106.0)
    index = op.NameIndex([(op.open_key(f.name), f) for f in (TWIN_A, close)])
    assert op.decide(_row("Twin Knob", google=(39.0, -106.01)), (index,), {}).outcome == "gnis"


def test_a_later_confident_key_beats_an_earlier_ambiguous_one():
    d = op.decide(_row("Twin Knob", "Fixture Summit"), (GNIS, MP), {})
    assert (d.outcome, d.reason) == ("gnis", "gnis:10")


def test_nominatim_answers_rows_without_a_name_match():
    cache = {"Nowhere Gulch, CO": [_osm("Nowhere Gulch", 40.52, -105.5)]}
    d = op.decide(_row(location="Nowhere Gulch"), (GNIS, MP), cache)
    assert (d.outcome, d.point, d.reason) == ("nominatim", (40.52, -105.5), "osm:n1")


@pytest.mark.parametrize("result", [
    _osm("Nowhere", 40.52, -105.5, kind="town", category="place"),
    _osm("Nowhere", 40.52, -105.5, kind="administrative", category="boundary"),
    _osm("Nowhere", 40.52, -105.5, kind="sports_centre", category="leisure"),  # a climbing gym
    _osm("Nowhere", 40.52, -105.5, kind="residential", category="highway"),
    _osm("Nowhere", 40.52, -105.5, kind="hotel", category="tourism"),
    _osm("Nowhere", 40.52, -105.5, kind="locality", category="place"),
    _osm("Nowhere", 38.0, -108.0),  # an outdoor feature in state but far from Google's point
], ids=["settlement", "admin-area", "gym", "road", "hotel", "locality", "far"])
def test_nominatim_non_outdoor_and_far_results_go_to_review(result):
    d = op.decide(_row(location="Nowhere"), (GNIS, MP), {"Nowhere, CO": [result]})
    assert d.outcome == "review" and d.candidates[0].ref == "osm:n1"


@pytest.mark.parametrize("category,kind", [
    ("natural", "peak"), ("natural", "cliff"), ("leisure", "nature_reserve"), ("leisure", "park"),
    ("boundary", "protected_area"), ("boundary", "national_park"), ("tourism", "viewpoint"),
])
def test_nominatim_outdoor_features_are_accepted(category, kind):
    d = op.decide(_row(location="Nowhere"), (GNIS, MP), {"Nowhere, CO": [_osm("Nowhere", 40.52, -105.5, kind, category)]})
    assert d.outcome == "nominatim"


def test_nominatim_skips_a_namesake_to_the_first_outdoor_result():
    results = [_osm("Nowhere", 40.51, -105.5, "residential", "highway", osm_id=1), _osm("Nowhere", 40.52, -105.5, osm_id=2)]
    d = op.decide(_row(location="Nowhere"), (GNIS, MP), {"Nowhere, CO": results})
    assert (d.outcome, d.reason) == ("nominatim", "osm:n2")


def test_nominatim_results_in_another_state_are_ignored():
    d = op.decide(_row(location="Nowhere"), (GNIS, MP), {"Nowhere, CO": [_osm("Nowhere", 40.52, -105.5, state="UT")]})
    assert (d.outcome, d.candidates) == ("google_fallback", ())


def test_an_uncached_query_is_pending_and_without_nominatim_falls_back():
    assert op.decide(_row(location="Nowhere"), (GNIS, MP), {}).outcome == "nominatim_pending"
    d = op.decide(_row(location="Nowhere"), (GNIS, MP), None)
    assert (d.outcome, d.coord_source) == ("google_fallback", "google_fallback")


def test_a_row_with_no_state_keeps_its_google_point():
    d = op.decide(_row("Fixture Summit", state=None, raw_state=""), (GNIS, MP), {})
    assert (d.outcome, d.reason) == ("google_fallback", "no_state")


@pytest.mark.parametrize("live,history,why", [
    ((40.51, -105.51), [], None),
    ((40.51, -105.51), [("latlon", "r3-review-pick-v1")], "owner_decided"),
    ((40.5, -105.5), [("coord_source", "r3o-review-v1")], "owner_decided"),
    ((40.5, -105.5), [("coord_source", "r3o-agent-review-v1")], "agent_decided"),
    ((40.5, -105.5), [("latlon", "r3o-agent-review-v1"), ("latlon", "r3o-review-v1")], "owner_decided"),
    ((40.5, -105.5), [("latlon", "r3-v7")], "point_moved"),
    ((40.5, -105.5), [], "point_moved"),
    ((40.5, -105.5), [("latlon", "r3-v7"), ("latlon", "r3o-v1")], None),
    (None, [("latlon", "r3-v7")], "point_removed"),
])
def test_skip_reason_protects_owner_decisions_and_moved_points(live, history, why):
    assert op.skip_reason((40.51, -105.51), live, history) == why


CLEARED = [("state", "d3-state-fix-v1"), ("latlon", "r3-v9")]


@pytest.mark.parametrize("live,method,history,why", [
    (None, "fallback_state_contradiction", CLEARED, None),
    (None, "fallback_state_contradiction", [("latlon", "r3-v9")], "point_removed"),
    (None, "fallback_state_contradiction", [("state", "d3-state-v1"), ("latlon", "r3-v9")], "point_removed"),
    (None, "gnis_rejected", CLEARED, "point_removed"),
    (None, "fallback_state_contradiction", [("state", "d3-state-fix-v1"), ("latlon", "hand-v1")], "point_removed"),
    (None, "fallback_state_contradiction", [*CLEARED, ("latlon", "r3-review-pick-v1")], "owner_decided"),
    ((40.5, -105.5), "fallback_state_contradiction", CLEARED, "point_moved"),
])
def test_only_a_point_r3_cleared_after_an_owner_state_fix_is_decided_again(live, method, history, why):
    assert op.skip_reason((40.51, -105.51), live, history, method) == why
    assert op.state_fix_cleared(live, method, history) == (why is None)


def test_changes_label_a_move_and_only_label_a_fallback():
    move = op.changes_for(op.Decision(1, "gnis", (40.5, -105.5), "area", 1.0))
    assert [(c.field, c.new_value, c.method) for c in move] == [
        ("latlon", (40.5, -105.5), "open_gnis_summit"), ("geocode_precision", "area", "open_gnis_summit"),
        ("geocode_method", "open_gnis_summit", "open_gnis_summit"), ("coord_source", "gnis", "open_gnis_summit"),
    ]
    keep = op.changes_for(op.Decision(1, "review"))
    assert [(c.field, c.new_value) for c in keep] == [("coord_source", "google_fallback")]
    assert "coord_source" in REPAIRABLE_FIELDS


def test_r3_moves_and_nulls_relabel_only_rows_r3o_labelled():
    from app.data.repair import geocode
    assert geocode.coord_source_follow(1, (40.5, -105.5), None, "gnis_summit") == []
    assert geocode.coord_source_follow(1, geocode.KEEP, "google_fallback", "fallback_state") == []
    [move] = geocode.coord_source_follow(1, (40.5, -105.5), "google_fallback", "gnis_summit")
    assert (move.field, move.new_value, move.method) == ("coord_source", "gnis", "gnis_summit")
    [null] = geocode.coord_source_follow(1, None, "mp_area", "fallback_state_contradiction")
    assert null.new_value is None
    assert geocode.coord_source_follow(1, (40.5, -105.5), "gnis", "gnis_summit") == []


def test_owner_r3_decisions_keep_the_label_true():
    from app.data.repair import geocode
    from app.pipelines.gnis import Summit
    row = geocode.GeoRow(1, "aac", "Fixture Summit", "CO", 40.5100001, -105.5100001, None)
    back = {c.field: c.new_value for c in geocode.rejection_changes(row, "gnis")}
    assert back["coord_source"] == "google_fallback" and back["latlon"] == (40.5100001, -105.5100001)
    hand = geocode.GeoRow(1, "aac", "Fixture Summit", "CO", 40.51, -105.51, None)
    assert "coord_source" not in {c.field for c in geocode.rejection_changes(hand, None)}
    summit = Summit(10, "Fixture Summit", "fixture summit", "CO", 40.5, -105.5)
    picked = {c.field: c.new_value for c in geocode.owner_review_changes(1, "10", [summit], "google_fallback")}
    assert picked["coord_source"] == "gnis"
    assert "coord_source" not in {c.field for c in geocode.owner_review_changes(1, "10", [summit], None)}


def test_mp_area_index_keeps_only_areas_with_their_own_point_below_the_state_root():
    rows = [
        (900000100, "Colorado", None, 39.0, -105.5),
        (900000110, "Fixture Crag", 900000100, 40.2, -105.3),
        (900000111, "Fixture Copy", 900000110, 40.2, -105.3),  # inherited point
        (900000112, "Fixture Blank", 900000110, None, None),
        (900000113, "B. Fixture Slab 12/3/4", 900000110, 40.25, -105.35),
    ]
    index = op.mp_area_index(rows)
    assert [f.ref for f in index.lookup("fixture crag", "CO")] == ["mp:900000110"]
    assert index.lookup("colorado", "CO") == index.lookup("fixture copy", "CO") == []
    assert index.lookup("fixture blank", "CO") == []
    assert [f.ref for f in index.lookup("fixture slab", "CO")] == ["mp:900000113"]


def test_gnis_index_carries_the_reviewed_alias():
    index = op.gnis_index([(1414314, "Mount McKinley", "AK", 63.069, -151.007)])
    assert [f.ref for f in index.lookup("denali", "AK")] == ["gnis:1414314"]


def test_the_cli_registers_the_r3o_steps():
    assert {"r3o", "r3o-queries", "r3o-review-export", "r3o-review-import"} <= set(STEPS)
    args = build_parser().parse_args(["r3o", "--without-nominatim", "--nominatim-cache", "x.json"])
    assert (args.without_nominatim, args.nominatim_cache, args.apply) == (True, "x.json", False)


def test_the_rule_version_is_not_one_r3_reads_as_its_own():
    assert not op.R3O_VERSION.startswith("r3-") and op.R3O_REVIEW_VERSION.startswith("r3o-review-")


# Nominatim client: never the network in tests.

def test_user_agent_names_the_app_and_refuses_an_email():
    assert nominatim.user_agent("https://example.org/project").startswith("SafeAscent-open-points/")
    for bad in ("someone@example.org", "mailto:someone@example.org", "example.org", "https://x@example.org"):
        with pytest.raises(SystemExit):
            nominatim.user_agent(bad)


def test_query_mirrors_the_google_script():
    assert nominatim.query_for("Fixture Gulch", "Fixture Summit", "Colorado") == "Fixture Gulch, Colorado"
    assert nominatim.query_for(None, "Fixture Summit", "CO") == "Fixture Summit, CO"
    assert nominatim.query_for("Fixture Gulch", None, "") is None


class _Clock:
    def __init__(self):
        self.now, self.slept = 100.0, []

    def __call__(self):
        return self.now

    def sleep(self, s):
        self.slept.append(round(s, 3))
        self.now += s


def _getter(answers):
    calls = []

    def get(url, params, headers):
        calls.append((url, dict(params), dict(headers)))
        return answers.pop(0)
    return get, calls


RAW = [{"osm_type": "node", "osm_id": 7, "lat": "40.52", "lon": "-105.5", "name": "Nowhere Gulch", "category": "natural",
        "type": "peak", "address": {"state": "Colorado", "ISO3166-2-lvl4": "US-CO"}, "extratags": {"x": "y"}}]


def test_fetcher_waits_between_calls_and_sends_the_policy_params():
    clock = _Clock()
    get, calls = _getter([(200, RAW), (200, [])])
    f = nominatim.Fetcher("https://example.org/project", get, clock, clock.sleep)
    assert f.search("Nowhere Gulch, CO") == [{"osm_type": "node", "osm_id": 7, "lat": 40.52, "lon": -105.5,
                                              "name": "Nowhere Gulch", "category": "natural", "type": "peak", "state": "CO"}]
    clock.now += 0.3
    f.search("Other, CO")
    assert clock.slept == [round(nominatim.MIN_INTERVAL_S - 0.3, 3)]
    url, params, headers = calls[0]
    assert url == nominatim.NOMINATIM_URL and params["q"] == "Nowhere Gulch, CO" and params["countrycodes"] == "us"
    assert headers["User-Agent"].endswith("(+https://example.org/project)")


@pytest.mark.parametrize("status", [403, 429])
def test_fetcher_stops_when_nominatim_says_so(status):
    get, _ = _getter([(status, None)])
    with pytest.raises(SystemExit, match=str(status)):
        nominatim.Fetcher("https://example.org/p", get, sleep=lambda s: None).search("q")


def test_run_fetch_dry_run_counts_and_live_run_caches_with_attribution(tmp_path):
    cache = tmp_path / "nominatim.json"
    queries = ["A, CO", "B, CO", "A, CO"]
    dry = nominatim.run_fetch(queries, cache_path=cache)
    assert (dry["mode"], dry["queries"], dry["to_fetch"], dry["estimated_seconds"]) == ("dry_run", 2, 2, 2)
    assert not cache.exists()
    get, calls = _getter([(200, RAW), (500, None)])
    clock = _Clock()
    live = nominatim.run_fetch(queries, cache_path=cache, fetcher=nominatim.Fetcher("https://example.org/p", get, clock, clock.sleep))
    assert (live["fetched"], live["failed"]) == (1, 1)
    body = json.loads(cache.read_text())
    assert body["licence"] == "ODbL-1.0" and "OpenStreetMap" in body["attribution"]
    assert set(nominatim.load_cache(cache)) == {"A, CO"}
    # The failed query is not cached, so the next run asks only for it.
    assert nominatim.run_fetch(queries, cache_path=cache)["to_fetch"] == 1


def test_a_network_error_is_a_failed_query_not_a_crash(monkeypatch):
    def boom(*args, **kwargs):
        raise nominatim.httpx.ConnectTimeout("timed out")
    monkeypatch.setattr(nominatim.httpx, "get", boom)
    with pytest.raises(RuntimeError, match="unreachable"):
        nominatim._httpx_get(nominatim.NOMINATIM_URL, {}, {})


def test_run_fetch_stops_after_consecutive_failures(tmp_path):
    cache = tmp_path / "nominatim.json"
    queries = ["A, CO", "B, CO", "C, CO", "D, CO", "E, CO"]
    get, calls = _getter([(500, None), (200, RAW), (500, None), (500, None), (500, None)])
    clock = _Clock()
    live = nominatim.run_fetch(queries, cache_path=cache, fetcher=nominatim.Fetcher("https://example.org/p", get, clock, clock.sleep))
    assert (live["fetched"], live["failed"], live["stopped"]) == (1, 4, "consecutive_failures")
    assert len(calls) == 5
    assert set(nominatim.load_cache(cache)) == {"B, CO"}


def test_load_cache_refuses_a_file_without_the_licence_record(tmp_path):
    bad = tmp_path / "c.json"
    bad.write_text(json.dumps({"entries": {}}))
    with pytest.raises(SystemExit, match="ODbL"):
        nominatim.load_cache(bad)


def test_the_cache_directory_is_gitignored():
    ignore = (Path(__file__).resolve().parents[2] / ".gitignore").read_text()
    assert "data/geocode_cache/" in ignore.splitlines()


# Training switch.

def _inc(i, lat=40.0):
    return IncidentRow(i, None, "day", 2010, 2010, "CO", "area", lat, -105.0, None, None, None, None, None, None, None)


def test_google_fallback_policy_keeps_drops_the_point_or_drops_the_row():
    rows = [(_inc(1), None), (_inc(2), "google_fallback"), (_inc(3), "gnis")]
    assert [(r.accident_id, r.lat) for r in apply_google_fallback(rows, "use")] == [(1, 40.0), (2, 40.0), (3, 40.0)]
    assert [(r.accident_id, r.lat) for r in apply_google_fallback(rows, "drop_point")] == [(1, 40.0), (2, None), (3, 40.0)]
    assert [r.accident_id for r in apply_google_fallback(rows, "drop_row")] == [1, 3]


def test_migration_0020_sources_match_the_rule():
    path = Path(__file__).resolve().parents[1] / "alembic" / "versions" / "0020_accident_coord_source.py"
    spec = importlib.util.spec_from_file_location("m0020", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    assert module.COORD_SOURCES == op.COORD_SOURCES
    assert len(module.revision) <= 32


# Postgres.

SEED = """
INSERT INTO gnis_summits (gnis_id, name, name_key, state_code, lat, lon) VALUES
  (10, 'Fixture Summit', 'fixture summit', 'CO', 40.5, -105.5),
  (11, 'Twin Knob', 'twin knob', 'CO', 39.0, -106.0),
  (12, 'Twin Knob', 'twin knob', 'CO', 38.0, -107.0);
INSERT INTO mp_locations (mp_id, name, parent_id, latitude, longitude) VALUES
  (900000100, 'Colorado', NULL, NULL, NULL),
  (900000110, 'Fixture Crag', 900000100, 40.2, -105.3),
  (900000120, 'Fixture Wall', 900000100, 39.6, -105.9),
  (900000130, 'Fixture Slab', 900000100, 39.12345, -105.54321);
INSERT INTO mp_routes (mp_route_id, name, location_id, type) VALUES
  (900000001, 'Fixture Line', 900000110, 'Trad'), (900000003, 'Fixture Slab Line', 900000130, 'Trad');
INSERT INTO canonical_areas (area_id, parent_id, path, depth, tree_status, state_code, lat, lon, coord_precision,
  coord_source_id, point_key, catalog_version) VALUES
  (900000100, NULL, '900000100', 1, 'us', 'CO', NULL, NULL, 'none', NULL, NULL, 'v'),
  (900000110, 900000100, '900000100.900000110', 2, 'us', 'CO', 40.2, -105.3, 'own', 900000110, '40.20000:-105.30000', 'v');
INSERT INTO canonical_routes (route_id, area_id, type_group, is_boulder, disciplines, type_rule_version, scorable,
  unscorable_reason, facts_sha256, catalog_version) VALUES
  (900000001, 900000110, 'trad', false, '{trad}', 'rt-mp-v3', true, NULL, 'x', 'v');
INSERT INTO accidents (accident_id, source, source_id, mountain, location, state, latitude, longitude, mp_route_id, description) VALUES
  (1, 'AAC', 'a1', NULL, 'Fixture Crag', 'CO', 40.2123456, -105.3123456, 900000001, 'narrative'),
  (2, 'AAC', 'a2', 'Fixture Summit', NULL, 'Colorado', 40.5100001, -105.5100001, NULL, NULL),
  (3, 'AAC', 'a3', 'Fixture Wall', NULL, 'CO', 39.6100001, -105.9100001, NULL, NULL),
  (4, 'AAC', 'a4', 'Fixture Summit', NULL, 'CO', 37.0000001, -108.0000001, NULL, NULL),
  (5, 'AAC', 'a5', 'Twin Knob', NULL, 'CO', 39.0100001, -106.0100001, NULL, NULL),
  (6, 'AAC', 'a6', NULL, 'Nowhere Gulch', 'CO', 40.5300001, -105.5300001, NULL, NULL),
  (7, 'AAC', 'a7', NULL, 'Nowhere Town', 'CO', 40.5300001, -105.5300001, NULL, NULL),
  (8, 'AAC', 'a8', 'Unmatched Thing', NULL, 'CO', 39.5000001, -105.0000001, NULL, NULL),
  (9, 'AAC', 'a9', 'Fixture Summit', NULL, NULL, 40.5100001, -105.5100001, NULL, NULL),
  (10, 'AAC', 'a10', 'Fixture Summit', NULL, 'CO', 40.5123, -105.5123, NULL, NULL),
  (11, 'AAC', 'a11', NULL, 'Fixture Slab', 'CO', 39.12345, -105.54321, 900000003, NULL),
  (12, 'AAC', 'a12', 'Fixture Summit', NULL, 'CO', 40.6100001, -105.6100001, NULL, NULL),
  (13, 'AAC', 'a13', 'Fixture Summit', NULL, 'CO', 40.6100001, -105.6100001, NULL, NULL),
  (14, 'avalanche.org', NULL, 'Fixture Summit', NULL, 'CO', 40.5100001, -105.5100001, NULL, NULL);
INSERT INTO internal.accidents_raw (accident_id, source, source_id, mountain, state, latitude, longitude, mp_route_id)
  SELECT accident_id, source, source_id, mountain, state, latitude, longitude, mp_route_id FROM accidents;
INSERT INTO internal.accident_revisions (accident_id, field, old_value, new_value, method, rule_version, run_id) VALUES
  (12, 'latlon', '40.610000,-105.610000', '40.610000,-105.610000', 'owner_summit', 'r3-review-pick-v1', gen_random_uuid());
-- A later hand placement, after the snapshot.
UPDATE accidents SET latitude = 40.5, longitude = -105.5 WHERE accident_id = 13;
"""
CACHE = {
    "Fixture Summit, CO": [], "Twin Knob, CO": [], "Unmatched Thing, CO": [],
    "Nowhere Gulch, CO": [_osm("Nowhere Gulch", 40.52, -105.5, osm_id=7)],
    "Nowhere Town, CO": [_osm("Nowhere Town", 40.52, -105.5, kind="town", category="place", osm_id=8)],
}


def _write_cache(path, entries):
    nominatim._save(path, {q: {"fetched_at": "2026-12-22T00:00:00+00:00", "results": r} for q, r in entries.items()})


def _args(cache, **kw):
    base = {"apply": False, "without_nominatim": False, "nominatim_cache": str(cache), "out": None, "overwrite": False,
            "points_file": None}
    return argparse.Namespace(**(base | kw))


async def _rows(conn, sql):
    return [tuple(r) for r in await conn.execute(text(sql))]


@requires_pg
def test_r3o_dry_run_apply_rerun_and_r3_leaves_open_points_alone(tmp_path):
    cache = tmp_path / "nominatim.json"
    _write_cache(cache, CACHE)

    async def scenario(url):
        engine = create_async_engine(url)
        try:
            async with engine.begin() as conn:
                dry = await op.run_r3o(conn, _args(cache))
            assert dry["mode"] == "dry_run"
            assert dry["outcomes"] == {"catalog": 1, "gnis": 1, "google_fallback": 2, "mp_area": 1, "nominatim": 1, "review": 3}
            assert dry["skipped"] == {"owner_decided": 1, "point_moved": 1}
            assert (dry["google_points"], dry["mp_location_points_not_google"]) == (11, 1)
            async with engine.connect() as conn:
                assert await _rows(conn, "SELECT count(*) FROM accidents WHERE coord_source IS NOT NULL") == [(0,)]
                assert await _rows(conn, "SELECT count(*) FROM internal.accident_revisions") == [(1,)]
            async with engine.begin() as conn:
                first = await op.run_r3o(conn, _args(cache, apply=True))
            async with engine.begin() as conn:
                again = await op.run_r3o(conn, _args(cache, apply=True))
            assert first["applied"] == first["proposed_total"] == 4 * 4 + 5
            assert (again["applied"], again["already_recorded"]) == (0, first["applied"])
            async with engine.connect() as conn:
                got = await _rows(conn, "SELECT accident_id, latitude, longitude, geocode_precision, geocode_method, coord_source "
                                        "FROM accidents ORDER BY accident_id")
                audit = await _rows(conn, "SELECT accident_id, old_value, new_value FROM internal.accident_revisions "
                                          "WHERE field = 'latlon' AND rule_version = 'r3o-v1' ORDER BY accident_id")
                clean = await _rows(conn, "SELECT column_name::text FROM information_schema.columns "
                                          "WHERE table_name = 'accidents_clean' AND column_name = 'coord_source'")
            assert got == [
                (1, 40.2, -105.3, "crag", "open_route_catalog", "catalog"),
                (2, 40.5, -105.5, "area", "open_gnis_summit", "gnis"),
                (3, 39.6, -105.9, "area", "open_mp_area", "mp_area"),
                (4, 37.0000001, -108.0000001, None, None, "google_fallback"),
                (5, 39.0100001, -106.0100001, None, None, "google_fallback"),
                (6, 40.52, -105.5, "area", "open_nominatim", "nominatim"),
                (7, 40.5300001, -105.5300001, None, None, "google_fallback"),
                (8, 39.5000001, -105.0000001, None, None, "google_fallback"),
                (9, 40.5100001, -105.5100001, None, None, "google_fallback"),
                (10, 40.5123, -105.5123, None, None, None),
                (11, 39.12345, -105.54321, None, None, None),
                (12, 40.6100001, -105.6100001, None, None, None),
                (13, 40.5, -105.5, None, None, None),
                (14, 40.5100001, -105.5100001, None, None, None),
            ]
            assert audit[0] == (1, "40.212346,-105.312346", "40.200000,-105.300000")
            assert clean == [("coord_source",)]
            async with engine.connect() as conn:
                r3 = await run_r3(conn, argparse.Namespace(apply=False))
            assert r3["skipped"]["open_point"] == 4
            # A later R3 run (a GNIS reload) moves two google_fallback rows to summits: the label follows.
            async with engine.begin() as conn:
                await conn.execute(text("INSERT INTO gnis_summits (gnis_id, name, name_key, state_code, lat, lon) "
                                        "VALUES (13, 'Unmatched Thing', 'unmatched thing', 'CO', 38.0, -104.0)"))
                await run_r3(conn, argparse.Namespace(apply=True))
            async with engine.begin() as conn:
                moved = await _rows(conn, "SELECT accident_id, latitude, longitude, coord_source FROM accidents "
                                          "WHERE accident_id IN (4, 8) ORDER BY 1")
                relabel = await _rows(conn, "SELECT accident_id, old_value, new_value FROM internal.accident_revisions "
                                            "WHERE field = 'coord_source' AND rule_version LIKE 'r3-v%' ORDER BY 1")
                after = await op.run_r3o(conn, _args(cache, apply=True))
            assert moved == [(4, 40.5, -105.5, "gnis"), (8, 38.0, -104.0, "gnis")]
            assert relabel == [(4, "google_fallback", "gnis"), (8, "google_fallback", "gnis")]
            # Rows 4 and 8 are R3's now. Row 13's hand edit was put back to the snapshot point by R3
            # (its unaudited-drift rule), so r3o decides it like any other Google point.
            assert after["skipped"] == {"owner_decided": 1, "point_moved": 2}
        finally:
            await engine.dispose()

    with migrated_db(seed_sql=SEED) as name:
        asyncio.run(scenario(sa_url(name)))


@requires_pg
def test_r3o_apply_refuses_while_nominatim_queries_are_uncached(tmp_path):
    async def scenario(url):
        engine = create_async_engine(url)
        try:
            async with engine.begin() as conn:
                dry = await op.run_r3o(conn, _args(tmp_path / "none.json"))
                assert (dry["outcomes"]["nominatim_pending"], dry["nominatim_pending_queries"]) == (5, 5)
                with pytest.raises(SystemExit, match="not cached"):
                    await op.run_r3o(conn, _args(tmp_path / "none.json", apply=True))
                out = tmp_path / "q.json"
                with pytest.raises(ValueError, match="gitignored"):
                    await op.run_r3o_queries(conn, _args(tmp_path / "none.json", out=str(out)))
                without = await op.run_r3o(conn, _args(tmp_path / "none.json", without_nominatim=True))
                assert "nominatim_pending" not in without["outcomes"]
        finally:
            await engine.dispose()

    with migrated_db(seed_sql=SEED) as name:
        asyncio.run(scenario(sa_url(name)))


@requires_pg
def test_r3o_queries_writes_only_the_uncached_queries(tmp_path, monkeypatch):
    monkeypatch.setattr(nominatim, "CACHE_DIR", tmp_path)
    cache = tmp_path / "nominatim.json"
    _write_cache(cache, {"Twin Knob, CO": []})

    async def scenario(url):
        engine = create_async_engine(url)
        try:
            async with engine.connect() as conn:
                out = tmp_path / "queries.json"
                got = await op.run_r3o_queries(conn, _args(cache, out=str(out)))
                assert got["queries"] == 4
                assert json.loads(out.read_text()) == ["Fixture Summit, CO", "Nowhere Gulch, CO", "Nowhere Town, CO", "Unmatched Thing, CO"]
                with pytest.raises(FileExistsError):
                    await op.run_r3o_queries(conn, _args(cache, out=str(out)))
        finally:
            await engine.dispose()

    with migrated_db(seed_sql=SEED) as name:
        asyncio.run(scenario(sa_url(name)))


@requires_pg
def test_owner_review_round_trip_freezes_the_row_against_r3o(tmp_path, monkeypatch):
    monkeypatch.setattr(review, "REVIEW_DIR", tmp_path)
    cache = tmp_path / "nominatim.json"
    _write_cache(cache, CACHE)

    async def scenario(url):
        engine = create_async_engine(url)
        try:
            async with engine.begin() as conn:
                await op.run_r3o(conn, _args(cache, apply=True))
                exported = await op.run_r3o_review_export(conn, _args(cache))
            path = Path(exported["path"])
            with path.open(newline="") as fh:
                rows = list(csv.DictReader(fh))
            assert [r["accident_id"] for r in rows] == ["4", "5", "7"]
            assert "description" not in rows[0] and "gnis:11 | Twin Knob | CO" in rows[1]["candidates"]
            picks = tmp_path / "picks.csv"
            with picks.open("w", newline="") as fh:
                w = csv.DictWriter(fh, fieldnames=list(rows[0]))
                w.writeheader()
                w.writerow(rows[1] | {"pick": "gnis:11", "reviewer": "owner"})
                w.writerow(rows[2] | {"pick": "google_fallback", "reviewer": "owner"})
            bad = tmp_path / "bad.csv"
            with bad.open("w", newline="") as fh:
                w = csv.DictWriter(fh, fieldnames=list(rows[0]))
                w.writeheader()
                w.writerow(rows[1] | {"pick": "gnis:10", "reviewer": "owner"})
            async with engine.begin() as conn:
                with pytest.raises(ValueError):
                    await op.run_r3o_review_import(conn, _args(cache, review_file=str(bad), reviewer="owner", apply=False))
                dry = await op.run_r3o_review_import(conn, _args(cache, review_file=str(picks), reviewer="owner", apply=False))
                assert dry["mode"] == "dry_run"
                done = await op.run_r3o_review_import(conn, _args(cache, review_file=str(picks), reviewer="owner", apply=True))
                assert (done["applied"], done["unchanged"], done["kept_google"]) == (4, 1, 1)
            async with engine.begin() as conn:
                rerun = await op.run_r3o(conn, _args(cache, apply=True))
                assert rerun["skipped"]["owner_decided"] == 3
                got = await _rows(conn, "SELECT accident_id, latitude, longitude, geocode_method, coord_source FROM accidents "
                                        "WHERE accident_id IN (5, 7) ORDER BY 1")
            assert got == [(5, 39.0, -106.0, "owner_open_pick", "gnis"), (7, 40.5300001, -105.5300001, None, "google_fallback")]
        finally:
            await engine.dispose()

    with migrated_db(seed_sql=SEED) as name:
        asyncio.run(scenario(sa_url(name)))


def _picks_file(path, rows):
    with path.open("w", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(rows)
    return path


def test_import_needs_a_reviewer_and_an_agent_file_never_imports_as_the_owner(tmp_path):
    agent = _picks_file(tmp_path / "a.csv", [{"accident_id": "5", "pick": "gnis:11", "reviewer": "agent"}])
    owner = _picks_file(tmp_path / "o.csv", [{"accident_id": "5", "pick": "gnis:11", "reviewer": "owner"}])
    plain = _picks_file(tmp_path / "p.csv", [{"accident_id": "5", "pick": "gnis:11"}])
    blank = _picks_file(tmp_path / "b.csv", [{"accident_id": "5", "pick": "gnis:11", "reviewer": ""}])
    with pytest.raises(ValueError, match="--reviewer"):
        op.file_reviewer(owner, None)
    with pytest.raises(ValueError, match="agent"):
        op.file_reviewer(agent, "owner")
    for declared in ("owner", "agent"):
        with pytest.raises(ValueError, match="no reviewer column"):
            op.file_reviewer(plain, declared)
        with pytest.raises(ValueError, match="says reviewer"):
            op.file_reviewer(blank, declared)
    assert op.file_reviewer(agent, "agent") == "agent"
    assert op.file_reviewer(owner, "owner") == "owner"


def test_agent_picks_never_carry_an_owner_method():
    d = op.Decision(5, "review", candidates=(op.Candidate("gnis:11", "Twin Knob", "CO", 39.0, -106.0, 3.0),))
    for pick in ("gnis:11", op.KEEP_GOOGLE):
        methods = {c.method for c in op.owner_pick_changes(d, pick, "agent")}
        assert methods and all(m.startswith("agent_") for m in methods)


@requires_pg
def test_agent_review_is_recorded_apart_from_the_owner_and_freezes_the_row(tmp_path, monkeypatch):
    monkeypatch.setattr(review, "REVIEW_DIR", tmp_path)
    cache = tmp_path / "nominatim.json"
    _write_cache(cache, CACHE)

    async def scenario(url):
        engine = create_async_engine(url)
        try:
            async with engine.begin() as conn:
                await op.run_r3o(conn, _args(cache, apply=True))
            picks = _picks_file(tmp_path / "agent.csv", [
                {"accident_id": "5", "pick": "gnis:11", "reviewer": "agent"},
                {"accident_id": "7", "pick": "google_fallback", "reviewer": "agent"},
            ])
            async with engine.begin() as conn:
                with pytest.raises(ValueError):
                    await op.run_r3o_review_import(conn, _args(cache, review_file=str(picks), reviewer="owner", apply=True))
                done = await op.run_r3o_review_import(conn, _args(cache, review_file=str(picks), reviewer="agent", apply=True))
                assert (done["reviewer"], done["kept_google"]) == ("agent", 1)
            async with engine.begin() as conn:
                rerun = await op.run_r3o(conn, _args(cache, apply=True))
                assert rerun["skipped"]["agent_decided"] == 2
                audit = await _rows(conn, "SELECT DISTINCT rule_version, method FROM internal.accident_revisions "
                                          "WHERE accident_id IN (5, 7) AND rule_version LIKE 'r3o-%review%' ORDER BY 1, 2")
                got = await _rows(conn, "SELECT accident_id, geocode_method, coord_source FROM accidents "
                                        "WHERE accident_id IN (5, 7) ORDER BY 1")
            assert audit == [("r3o-agent-review-v1", "agent_keep_google"), ("r3o-agent-review-v1", "agent_open_pick")]
            assert got == [(5, "agent_open_pick", "gnis"), (7, None, "google_fallback")]
        finally:
            await engine.dispose()

    with migrated_db(seed_sql=SEED) as name:
        asyncio.run(scenario(sa_url(name)))


POINT_ROW = {"accident_id": "8", "pick": "osm:n77", "source": "nominatim", "open_name": "Fixture Crag", "open_lat": "39.6", "open_lon": "-105.1", "reviewer": "agent"}


@pytest.mark.parametrize("change,message", [
    ({"reviewer": "owner"}, "reviewer=agent"),
    ({"source": "mp_area"}, "not gnis, mp or osm"),
    ({"pick": "google:1"}, "not gnis, mp or osm"),
    ({"open_lat": "95"}, "out of range"),
    ({"open_lon": "nan"}, "out of range"),
    ({"open_lat": ""}, "not numbers"),
])
def test_agent_points_file_is_validated(tmp_path, change, message):
    path = _picks_file(tmp_path / "pts.csv", [POINT_ROW | change])
    with pytest.raises(ValueError, match=message):
        op.load_agent_points(path)


def test_agent_points_file_keeps_points_and_every_covered_id(tmp_path):
    keep = {k: "" for k in POINT_ROW} | {"accident_id": "9", "pick": "google_fallback", "reviewer": "agent"}
    points, covered = op.load_agent_points(_picks_file(tmp_path / "pts.csv", [POINT_ROW, keep]))
    assert covered == {8, 9} and list(points) == [8]
    assert (points[8].ref, points[8].lat, points[8].lon) == ("osm:n77", 39.6, -105.1)
    dup = _picks_file(tmp_path / "dup.csv", [POINT_ROW, POINT_ROW])
    with pytest.raises(ValueError, match="duplicate"):
        op.load_agent_points(dup)


GNIS_FILE_LINES = [
    "feature_id|feature_name|feature_class|state_name|prim_lat_dec|prim_long_dec",
    "501|Fixture Cliff|Cliff|Colorado|39.25|-105.25",
    "502|Elsewhere Cliff|Cliff|Utah|39.25|-110.25",
]


def test_gnis_points_reads_any_feature_class_by_id():
    got = op.gnis_points(GNIS_FILE_LINES, [501, 999])
    assert got == {501: op.SourcePoint("CO", 39.25, -105.25)}


def test_record_states_falls_back_to_the_researched_state(tmp_path):
    research = _picks_file(tmp_path / "s.csv", [
        {"accident_id": "9", "proposed_state": "Colorado"}, {"accident_id": "10", "proposed_state": "Alberta"},
        {"accident_id": "8", "proposed_state": "Utah"},
    ])
    assert op.record_states({8: "CO", 9: None, 10: None}, research) == {8: "CO", 9: "CO"}


@pytest.mark.parametrize("ref,lat,lon,state,nearby,why", [
    ("gnis:501", 39.25, -105.25, "CO", None, None),
    ("gnis:501", 39.25, -105.25, None, None, "no_state"),
    ("gnis:501", 39.30, -105.25, "CO", None, "coords_differ_from_source"),
    ("gnis:502", 39.25, -110.25, "CO", None, "outside_state"),
    ("gnis:999", 39.25, -105.25, "CO", None, "ref_not_found"),
    ("mp:900000120", 39.6, -105.9, "CO", None, None),
    ("mp:900000120", 39.6, -105.9, "UT", None, "outside_state"),
    ("osm:n7", 40.52, -105.5, "CO", None, None),
    ("osm:n7", 40.52, -105.5, "UT", None, "outside_state"),
    ("osm:n77", 40.51, -105.51, "CO", frozenset({"CO"}), None),
    ("osm:n77", 40.51, -105.51, "CO", frozenset({"WY"}), "outside_state"),
    ("osm:n77", 40.51, -105.51, "CO", None, "osm_unverified_state_unknown"),
])
def test_check_agent_point(ref, lat, lon, state, nearby, why):
    gnis = op.gnis_points(GNIS_FILE_LINES, [501, 502])
    mp = {900000120: op.SourcePoint("CO", 39.6, -105.9)}
    osm = {"osm:n7": op.SourcePoint("CO", 40.52, -105.5)}
    c = op.Candidate(ref, "x", None, lat, lon, math.nan)
    assert op.check_agent_point(c, state, gnis=gnis, mp=mp, osm=osm, nearby_states=nearby) == why


def test_owner_keep_over_an_agent_pick_restores_the_google_point_and_labels():
    changes = op.owner_keep_over_agent(5, (39.01, -106.01), {"geocode_method": "source_geocode", "geocode_precision": None})
    got = {c.field: (c.new_value, c.method) for c in changes}
    assert got == {
        "latlon": ((39.01, -106.01), "owner_keep_google"), "geocode_method": ("source_geocode", "owner_keep_google"),
        "geocode_precision": (None, "owner_keep_google"), "coord_source": ("google_fallback", "owner_keep_google"),
    }


@requires_pg
def test_agent_points_place_rows_r3o_left_at_google_fallback(tmp_path, monkeypatch):
    monkeypatch.setattr(review, "REVIEW_DIR", tmp_path)
    cache = tmp_path / "nominatim.json"
    _write_cache(cache, CACHE)
    blank = dict.fromkeys(POINT_ROW, "")
    points = _picks_file(tmp_path / "pts.csv", [
        blank | {"accident_id": "8", "pick": "mp:900000120", "source": "mp_area", "open_lat": "39.6", "open_lon": "-105.9", "reviewer": "agent"},
        blank | {"accident_id": "9", "pick": "osm:n77", "source": "nominatim", "open_lat": "40.51", "open_lon": "-105.51", "reviewer": "agent"},
    ])
    research = _picks_file(tmp_path / "states.csv", [{"accident_id": "9", "proposed_state": "Colorado"}])
    picks = _picks_file(tmp_path / "picks.csv", [
        {"accident_id": "8", "pick": "mp:900000120", "reviewer": "agent"},
        {"accident_id": "9", "pick": "osm:n77", "reviewer": "agent"},
    ])
    owner = _picks_file(tmp_path / "owner.csv", [{"accident_id": "8", "pick": "mp:900000120", "reviewer": "owner"}])
    wrong = _picks_file(tmp_path / "wrong.csv", [{"accident_id": "8", "pick": "gnis:10", "reviewer": "agent"}])

    async def scenario(url):
        engine = create_async_engine(url)
        try:
            async with engine.begin() as conn:
                await op.run_r3o(conn, _args(cache, apply=True))
            async with engine.begin() as conn:
                with pytest.raises(ValueError, match="mp:900000120"):
                    await op.run_r3o_review_import(conn, _args(cache, review_file=str(picks), reviewer="agent"))
                with pytest.raises(ValueError, match="agent's review only"):
                    await op.run_r3o_review_import(conn, _args(cache, review_file=str(owner), reviewer="owner", points_file=str(points)))
                with pytest.raises(ValueError):
                    await op.run_r3o_review_import(conn, _args(cache, review_file=str(wrong), reviewer="agent", points_file=str(points)))
                # Row 9 has no state: without the research file its point is refused and reported, not imported.
                dry = await op.run_r3o_review_import(conn, _args(cache, review_file=str(picks), reviewer="agent", points_file=str(points)))
                assert dry["refused_rows"] == {"9": "no_state"} and dry["report"]["accepted"] == 1
                done = await op.run_r3o_review_import(conn, _args(
                    cache, review_file=str(picks), reviewer="agent", points_file=str(points), state_file=str(research), apply=True,
                ))
                assert (done["reviewer"], done["refused"]) == ("agent", {})
            async with engine.begin() as conn:
                rerun = await op.run_r3o(conn, _args(cache, apply=True))
                assert rerun["skipped"]["agent_decided"] == 2
                got = await _rows(conn, "SELECT accident_id, latitude, longitude, geocode_method, coord_source FROM accidents "
                                        "WHERE accident_id IN (8, 9) ORDER BY 1")
            assert got == [(8, 39.6, -105.9, "agent_open_pick", "mp_area"), (9, 40.51, -105.51, "agent_open_pick", "nominatim")]
        finally:
            await engine.dispose()

    with migrated_db(seed_sql=SEED) as name:
        asyncio.run(scenario(sa_url(name)))


@requires_pg
def test_owner_overrules_an_agent_pick_and_an_agent_never_touches_an_owner_row(tmp_path, monkeypatch):
    monkeypatch.setattr(review, "REVIEW_DIR", tmp_path)
    cache = tmp_path / "nominatim.json"
    _write_cache(cache, CACHE)
    agent = _picks_file(tmp_path / "agent.csv", [{"accident_id": "5", "pick": "gnis:11", "reviewer": "agent"}])
    owner = _picks_file(tmp_path / "owner.csv", [{"accident_id": "5", "pick": "google_fallback", "reviewer": "owner"}])

    async def scenario(url):
        engine = create_async_engine(url)
        try:
            async with engine.begin() as conn:
                await op.run_r3o(conn, _args(cache, apply=True))
                await op.run_r3o_review_import(conn, _args(cache, review_file=str(agent), reviewer="agent", apply=True))
            async with engine.begin() as conn:
                done = await op.run_r3o_review_import(conn, _args(cache, review_file=str(owner), reviewer="owner", apply=True))
                assert (done["overruled_agent"], done["kept_google"]) == (1, 1)
            async with engine.begin() as conn:
                # Row 5 is the owner's now: it is in no agent's pool, so its pick is not even a candidate.
                with pytest.raises(ValueError, match="gnis:11"):
                    await op.run_r3o_review_import(conn, _args(cache, review_file=str(agent), reviewer="agent", apply=True))
                rerun = await op.run_r3o(conn, _args(cache, apply=True))
                assert "agent_decided" not in rerun["skipped"]
                got = await _rows(conn, "SELECT latitude, longitude, geocode_method, geocode_precision, coord_source "
                                        "FROM accidents WHERE accident_id = 5")
                audit = await _rows(conn, "SELECT rule_version, field, method FROM internal.accident_revisions "
                                          "WHERE accident_id = 5 AND rule_version LIKE 'r3o-%review%' ORDER BY 1, 2")
            assert got == [(39.0100001, -106.0100001, None, None, "google_fallback")]
            assert audit == [
                ("r3o-agent-review-v1", "coord_source", "agent_open_pick"), ("r3o-agent-review-v1", "geocode_method", "agent_open_pick"),
                ("r3o-agent-review-v1", "geocode_precision", "agent_open_pick"), ("r3o-agent-review-v1", "latlon", "agent_open_pick"),
                ("r3o-review-v1", "coord_source", "owner_keep_google"), ("r3o-review-v1", "geocode_method", "owner_keep_google"),
                ("r3o-review-v1", "geocode_precision", "owner_keep_google"), ("r3o-review-v1", "latlon", "owner_keep_google"),
            ]
        finally:
            await engine.dispose()

    with migrated_db(seed_sql=SEED) as name:
        asyncio.run(scenario(sa_url(name)))


@requires_pg
def test_0020_adds_the_checked_column_and_is_forward_only():
    with migrated_db("0020_accident_coord_source") as name:
        with pytest.raises(Exception, match="coord_source_check"):
            run_sql(name, "INSERT INTO accidents (accident_id, source, coord_source) VALUES (1, 'AAC', 'google')")
        assert fetch(name, "SELECT column_name::text FROM information_schema.columns WHERE table_name = "
                           "'accidents_clean_daily' ORDER BY ordinal_position DESC LIMIT 1") == [("coord_source",)]
        with pytest.raises(NotImplementedError, match="forward-only"):
            command.downgrade(_alembic_cfg(name), "0017_map_hidden_routes")


def _load_0020():
    path = Path(__file__).resolve().parents[1] / "alembic" / "versions" / "0020_accident_coord_source.py"
    spec = importlib.util.spec_from_file_location("m0020b", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_0020_refuses_a_clean_view_with_columns_it_does_not_know():
    m = _load_0020()
    with pytest.raises(RuntimeError, match="date_confidence"):
        m.clean_view_sql((*m.NAMES_0014, "date_confidence"), True)
    assert "internal.story_death_tags" in m.clean_view_sql(m.NAMES_0014, True)
    assert "story_death_tags" not in m.clean_view_sql(m.NAMES_0014, False)


@requires_pg
def test_0020_rebuilds_on_0014s_columns_when_that_revision_ran_first():
    # Re-chain 2026-12-23: 0014/0015 now run before 0020 in the chain itself.
    m = _load_0020()
    with migrated_db("0017_map_hidden_routes") as name:
        command.upgrade(_alembic_cfg(name), "0020_accident_coord_source")
        cols = [r[0] for r in fetch(name, "SELECT column_name::text FROM information_schema.columns "
                                          "WHERE table_name = 'accidents_clean' ORDER BY ordinal_position")]
        assert cols[-3:] == ["death_count", "severity_level", "coord_source"]
        assert tuple(cols[:-1]) == m.NAMES_0014


# Accident 3618's shape (owner ruling 2026-12-23): a Google point in NC, the state corrected to TN
# by d3-state-fix, the point then cleared by R3 as a state contradiction. Row 15 has a far TN
# namesake (gnis:21, a review candidate); row 17 has a confident TN MP-area match within 25 km;
# row 16 is cleared without a state fix. Summit 20 near the Google point is what makes R3
# contradict it; the clears are recorded under an older R3 version, so the current one would
# write afresh without its guard.
STATE_FIX_SEED = SEED + """
INSERT INTO gnis_summits (gnis_id, name, name_key, state_code, lat, lon) VALUES
  (20, 'Fixture Piedmont Knob', 'fixture piedmont knob', 'NC', 35.77, -79.03),
  (21, 'Rainbow Falls', 'rainbow falls', 'TN', 35.0, -84.0);
INSERT INTO mp_locations (mp_id, name, parent_id, latitude, longitude) VALUES
  (900000200, 'Tennessee', NULL, NULL, NULL),
  (900000210, 'Fixture Ledge', 900000200, 35.70, -79.00);
INSERT INTO accidents (accident_id, source, source_id, mountain, location, state, latitude, longitude, mp_route_id, description) VALUES
  (15, 'AAC', 'a15', 'Rainbow Falls', NULL, 'North Carolina', 35.7595731, -79.0192997, NULL, NULL),
  (16, 'AAC', 'a16', 'Rainbow Falls', NULL, 'North Carolina', 35.7595731, -79.0192997, NULL, NULL),
  (17, 'AAC', 'a17', 'Fixture Ledge', NULL, 'North Carolina', 35.7595731, -79.0192997, NULL, NULL);
INSERT INTO internal.accidents_raw (accident_id, source, source_id, mountain, state, latitude, longitude, mp_route_id)
  SELECT accident_id, source, source_id, mountain, state, latitude, longitude, mp_route_id FROM accidents
  WHERE accident_id IN (15, 16, 17);
INSERT INTO internal.accident_revisions (accident_id, field, old_value, new_value, method, rule_version, run_id) VALUES
  (15, 'state', 'North Carolina', 'Tennessee', 'agent_correction', 'd3-state-fix-v1', gen_random_uuid()),
  (17, 'state', 'North Carolina', 'Tennessee', 'agent_correction', 'd3-state-fix-v1', gen_random_uuid()),
  (15, 'latlon', '35.759573,-79.019300', NULL, 'fallback_state_contradiction', 'r3-v8', gen_random_uuid()),
  (16, 'latlon', '35.759573,-79.019300', NULL, 'fallback_state_contradiction', 'r3-v8', gen_random_uuid()),
  (17, 'latlon', '35.759573,-79.019300', NULL, 'fallback_state_contradiction', 'r3-v8', gen_random_uuid());
UPDATE accidents SET state = 'Tennessee' WHERE accident_id IN (15, 17);
UPDATE accidents SET latitude = NULL, longitude = NULL, geocode_precision = 'unknown',
  geocode_method = 'fallback_state_contradiction' WHERE accident_id IN (15, 16, 17);
"""
STATE_FIX_GNIS = [
    "feature_id|feature_name|feature_class|state_name|prim_lat_dec|prim_long_dec",
    "1298829|Rainbow Falls|Falls|Tennessee|35.6623273|-83.4640978",
    "1000001|Fixture Piedmont Falls|Falls|North Carolina|35.77|-79.03",
]
# The columns of the prepared 3618 file (r3o_point_3618_2026-12-23.csv), which serves as both
# the review file and the points file.
POINT_3618 = {
    "accident_id": "15", "state": "Tennessee", "mountain": "Rainbow Falls", "google_lat": "35.7595731",
    "google_lon": "-79.0192997", "verdict": "open_point", "pick": "gnis:1298829", "source": "gnis_domesticnames",
    "open_name": "Rainbow Falls", "open_lat": "35.6623273", "open_lon": "-83.4640978", "km_from_google": "401.4",
    "reason": "fixture", "reviewer": "agent",
}


@requires_pg
def test_a_point_r3_cleared_after_a_state_fix_comes_back_only_through_a_reviewed_import(tmp_path, monkeypatch):
    monkeypatch.setattr(review, "REVIEW_DIR", tmp_path)
    cache = tmp_path / "nominatim.json"
    _write_cache(cache, CACHE)
    gnis = tmp_path / "gnis.txt"
    gnis.write_text("\n".join(STATE_FIX_GNIS) + "\n", encoding="utf-8")
    good = _picks_file(tmp_path / "3618.csv", [POINT_3618])
    nc = _picks_file(tmp_path / "nc.csv", [POINT_3618 | {"pick": "gnis:1000001", "open_name": "Fixture Piedmont Falls",
                                                         "open_lat": "35.77", "open_lon": "-79.03"}])
    keep = _picks_file(tmp_path / "keep.csv", [dict.fromkeys(POINT_3618, "") | {
        "accident_id": "15", "pick": "google_fallback", "reviewer": "agent"}])
    namesake = _picks_file(tmp_path / "namesake.csv", [{"accident_id": "15", "pick": "gnis:21", "reviewer": "agent"}])
    unfixed = _picks_file(tmp_path / "16.csv", [POINT_3618 | {"accident_id": "16"}])
    ledge = _picks_file(tmp_path / "17.csv", [{"accident_id": "17", "pick": "mp:900000210", "reviewer": "owner"}])
    overrule = _picks_file(tmp_path / "overrule.csv", [{"accident_id": "15", "pick": "google_fallback", "reviewer": "owner"}])

    def agent(review_file, points_file=good, **kw):
        return _args(cache, review_file=str(review_file), reviewer="agent", points_file=str(points_file),
                     gnis_file=str(gnis), **kw)

    async def scenario(url):
        engine = create_async_engine(url)
        try:
            # Row 15's corrected-state query is not cached; it neither blocks --apply nor gets written.
            async with engine.begin() as conn:
                ran = await op.run_r3o(conn, _args(cache, apply=True))
            assert ran["state_fix_cleared"] == 2 and ran["skipped"]["point_removed"] == 1
            assert ran["outcomes"]["mp_area"] == 1 and ran["nominatim_pending_queries"] == 0
            assert ran["report"]["quarantined"]["state_fix_cleared"] == 2
            async with engine.connect() as conn:
                # Row 17's confident MP-area match is not placed by --apply, and neither row is labelled.
                assert await _rows(conn, "SELECT accident_id, latitude, coord_source FROM accidents "
                                         "WHERE accident_id IN (15, 17) ORDER BY 1") == [(15, None, None), (17, None, None)]
                assert await _rows(conn, "SELECT count(*) FROM internal.accident_revisions "
                                         "WHERE accident_id IN (15, 17) AND rule_version LIKE 'r3o-%'") == [(0,)]
                exported = await op.run_r3o_review_export(conn, _args(cache))
            with Path(exported["path"]).open(newline="", encoding="utf-8") as fh:
                listed = {r["accident_id"]: r for r in csv.DictReader(fh)}
            assert listed["15"]["reason"] == listed["17"]["reason"] == "state_fix_cleared"
            assert listed["15"]["candidates"].startswith("gnis:21 |") and listed["17"]["candidates"].startswith("mp:900000210 |")
            assert "16" not in listed
            async with engine.begin() as conn:
                # Row 16 has no state fix: still skipped, so it has no pool entry and its pick is no candidate.
                with pytest.raises(ValueError, match="gnis:1298829"):
                    await op.run_r3o_review_import(conn, agent(unfixed, unfixed))
                with pytest.raises(ValueError, match="cannot be kept"):
                    await op.run_r3o_review_import(conn, agent(keep))
                outside = await op.run_r3o_review_import(conn, agent(nc, nc, apply=True))
                assert outside["refused_rows"] == {"15": "outside_state"} and outside["applied"] == 0
                # The agent's point joins the row's own candidates rather than replacing them.
                kept = await op.run_r3o_review_import(conn, agent(namesake))
                assert kept["report"]["accepted"] == 1
                done = await op.run_r3o_review_import(conn, agent(good, apply=True))
                assert done["refused"] == {} and done["report"]["accepted"] == 1
                owner = await op.run_r3o_review_import(conn, _args(cache, review_file=str(ledge), reviewer="owner", apply=True))
                assert owner["report"]["accepted"] == 1
            async with engine.begin() as conn:
                # The point is live again, but history still forbids bringing the Google point back.
                with pytest.raises(ValueError, match="cannot be kept"):
                    await op.run_r3o_review_import(conn, _args(cache, review_file=str(overrule), reviewer="owner"))
                rerun = await op.run_r3o(conn, _args(cache, apply=True))
                assert rerun["state_fix_cleared"] == 0 and rerun["skipped"]["agent_decided"] == 1
                assert rerun["skipped"]["owner_decided"] == 2
                r3 = await run_r3(conn, argparse.Namespace(apply=True))
                # Rows 1-3 and 6 (placed by r3o above), 15 and 17.
                assert r3["skipped"]["open_point"] == 6
            async with engine.connect() as conn:
                got = await _rows(conn, "SELECT accident_id, latitude, longitude, geocode_precision, geocode_method, coord_source "
                                        "FROM accidents WHERE accident_id IN (15, 17) ORDER BY 1")
                late = (await conn.execute(text("SELECT count(*) FROM internal.accident_revisions "
                                                "WHERE accident_id IN (15, 17) AND rule_version = :v"), {"v": R3_VERSION})).scalar()
            assert got == [
                (15, 35.6623273, -83.4640978, "area", "agent_open_pick", "gnis"),
                (17, 35.7, -79.0, "area", "owner_open_pick", "mp_area"),
            ]
            assert late == 0
        finally:
            await engine.dispose()

    with migrated_db(seed_sql=STATE_FIX_SEED) as name:
        asyncio.run(scenario(sa_url(name)))
