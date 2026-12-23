import csv

import pytest

from app.data.repair import held_links_v2 as v2, review
from app.data.repair.held_links import HIGH, LEAVE, LINK, LOW, HeldRow
from app.data.repair.held_links_v2 import ADD, Area, Catalog, Route, name_relation, propose, route_tokens

# Synthetic catalog (ids >= 900000000) shaped like the owner-answered cases of 2026-12-21.
AREAS = [
    # id, name, state, lat, lon, chain
    (900000100, "Alaska", "AK", None, None, (900000100,)),
    (900000101, "Denali National Park", "AK", 63.2, -150.9, (900000100, 900000101)),
    (900000102, "Denali", "AK", 63.07, -150.95, (900000100, 900000101, 900000102)),
    (900000110, "California", "CA", None, None, (900000110,)),
    (900000111, "Yosemite Valley1,090/223/73/53", "CA", 37.73, -119.6, (900000110, 900000111)),
    (900000112, "B. El Capitan", "CA", 37.734, -119.637, (900000110, 900000111, 900000112)),
    (900000113, "6. Middle Cathedral Rock", "CA", 37.7165, -119.6363, (900000110, 900000111, 900000113)),
    (900000114, "Butt Fixture Rock", "CA", 37.84, -121.93, (900000110, 900000114)),
    (900000120, "Colorado", "CO", None, None, (900000120,)),
    (900000121, "Long's Peak", "CO", 40.2547, -105.615, (900000120, 900000121)),
    (900000122, "Lumpy Ridge", "CO", 40.41, -105.53, (900000120, 900000122)),
    (900000123, "Book, The", "CO", 40.406, -105.534, (900000120, 900000122, 900000123)),
    (900000124, "Elk Creek Spires", "CO", 39.506, -105.41, (900000120, 900000124)),
    (900000125, "Third Flatiron", "CO", 39.987, -105.292, (900000120, 900000125)),
    (900000130, "Nevada", "NV", None, None, (900000130,)),
    (900000131, "Route 157 (Kyle Canyon)", "NV", 36.26088, -115.63002, (900000130, 900000131)),
    (900000132, "Mount Charleston Winter", "NV", 36.27164, -115.69552, (900000130, 900000132)),
    (900000140, "Connecticut", "CT", None, None, (900000140,)),
    (900000141, "Ragged Mountain", "CT", 41.612, -72.828, (900000140, 900000141)),
    (900000142, "Main Cliff", "CT", 41.6175, -72.823, (900000140, 900000141, 900000142)),
    (900000150, "Montana", "MT", None, None, (900000150,)),
    (900000151, "Glacier National Park", "MT", 48.7, -113.8, (900000150, 900000151)),
]
ROUTES = [
    # id, name, area, state-level
    (900000001, "Keyhole Route", 900000121, False),
    (900000002, "Diamond", 900000114, False),
    (900000003, "West Face", 900000102, False),
    (900000004, "West Buttress route", 900000114, False),
    (900000005, "Cassin Ridge", 900000100, True),
    (900000006, "Central Pillar of Frenzy", 900000110, True),
    (900000007, "Vegas Hose Monster", 900000132, False),
    (900000008, "Tower Crack", 900000141, False),
    (900000009, "West Face of the Exum Ridge", 900000102, False),
    (900000010, "Unnamed Route", 900000114, False),
    (900000011, "Consolation, The", 900000112, False),
    (900000012, "Consolation", 900000114, False),
    (900000013, "East Face", 900000123, False),
    (900000014, "East Face", 900000123, False),
    (900000015, "Gooseberry", 900000114, False),
]


def _catalog(extra_routes=()):
    areas = {i: (n, s, la, lo, c) for i, n, s, la, lo, c in AREAS}
    sizes = {}
    for _, _, a, _ in [*ROUTES, *extra_routes]:
        for x in areas[a][4]:
            sizes[x] = sizes.get(x, 0) + 1
    return Catalog.build(
        [Route(i, n, a, areas[a][1], areas[a][4], lvl) for i, n, a, lvl in [*ROUTES, *extra_routes]],
        [Area(i, n, s, la, lo, c, sizes.get(i, 0)) for i, (n, s, la, lo, c) in areas.items()],
    )


CAT = _catalog()


def _row(aid=1, state="Alaska", place="Mount McKinley, Windy Corner", route="West Buttress route",
         cleared=900000004, legacy=None, hold="r3_unlinked"):
    return HeldRow(aid, hold, "fallback_state_contradiction", state, place, route, route, cleared, legacy)


def test_name_relation_loosens_spelling_but_never_crosses_to_a_variant():
    assert name_relation(route_tokens("West Buttress route"), route_tokens("West Buttress")) == "exact"
    assert name_relation(route_tokens("Hosemonster"), route_tokens("Vegas Hose Monster")) == "loose"
    assert name_relation(route_tokens("Central Pillar of Fren2y"), route_tokens("Central Pillar of Frenzy")) == "loose"
    assert name_relation(route_tokens("Nose, The"), route_tokens("The Nose")) == "exact"
    assert name_relation(route_tokens("East Ledges"), route_tokens("East Ledge")) == "exact"
    assert name_relation(route_tokens("West Buttress"), route_tokens("West Face")) is None
    assert name_relation(route_tokens("Exum Ridge"), route_tokens("West Face of the Exum Ridge")) is None
    assert name_relation(route_tokens("Standard Direct"), route_tokens("Standard Direct finish")) is None
    assert name_relation(route_tokens("East Ledges"), route_tokens("East Ledge Traverse")) is None
    assert name_relation(route_tokens("Pillar 1 Direct"), route_tokens("Pillar 2 Direct")) is None


def test_place_keys_read_mp_area_names():
    assert v2.place_keys("Long's Peak") == ["long"]
    assert "pit" in v2.place_keys("Pit (aka Le Petit Verdon), The")
    assert "le petit verdon" in v2.place_keys("Pit (aka Le Petit Verdon), The")
    assert v2.place_keys("6. Middle Cathedral Rock") == ["middle cathedral rock"]
    assert "bridge buttress" in v2.place_keys("2 Bridge Buttress")
    assert "gunk" in v2.place_keys("Shawangunks")
    assert v2.place_keys("Mount McKinley") == ["denali"]


def test_book_of_lumpy_ridge_names_the_book():
    keys = v2.record_place_keys("Rocky Mountain National Park, The Book of Lumpy Ridge", route_tokens("J Crack"))
    assert "book" in keys and "lumpy ridge" in keys


def test_alaska_record_is_never_linked_to_the_california_route_of_the_same_name():
    p = propose(_row(), CAT)
    assert p.action == ADD and p.route_id is None and p.confidence == HIGH
    assert p.area_id == 900000102 and p.add_key == "west buttress@area:900000102|AK"


def test_west_buttress_never_links_to_west_face_at_the_same_place():
    p = propose(_row(place="Denali National Park, Denali", route="West Buttress"), CAT)
    assert p.action == ADD and 900000003 not in p.candidates


def test_owner_hint_keyhole_on_longs_peak():
    p = propose(_row(aid=2376, state="Colorado", place="Rocky Mountain National Park, Longs Peak", route="Diamond",
                     cleared=900000002), CAT)
    assert (p.action, p.route_id, p.confidence) == (LINK, 900000001, HIGH)
    assert p.hint == "Keyhole Route" and "says Diamond" in p.reason


def test_state_level_route_is_added_at_the_named_place():
    p = propose(_row(state="California", place="Yosemite Valley, Middle Cathedral Rock",
                     route="Central Pillar of Frenzy", cleared=900000006), CAT)
    assert (p.action, p.confidence, p.level_route_id, p.area_id) == (ADD, HIGH, 900000006, 900000113)


def test_state_level_route_with_its_own_name_as_place():
    p = propose(_row(place="Mount McKinley, Cassin Ridge", route="Cassin Ridge", cleared=900000005), CAT)
    assert (p.action, p.confidence, p.level_route_id, p.area_id) == (ADD, HIGH, 900000005, 900000102)


def test_distinctive_name_a_canyon_away_links():
    p = propose(_row(state="Nevada", place="Spring Mountain Ranch, Kyle Canyon, Angel Falls", route="Hosemonster",
                     cleared=None), CAT)
    assert (p.action, p.route_id, p.confidence) == (LINK, 900000007, HIGH)
    assert "spelling differs" in p.reason


def test_blank_state_links_when_the_most_specific_place_is_found():
    p = propose(_row(state=None, place="Ragged Mountain, Main Cliff", route="Tower Crack", cleared=None), CAT)
    assert (p.action, p.route_id, p.confidence) == (LINK, 900000008, HIGH)
    assert "state is the one its named place sits in" in p.reason


def test_blank_state_never_jumps_to_a_same_named_park_in_another_country():
    p = propose(_row(state=None, place="Glacier National Park, Mt. Tupper", route="south buttress", cleared=None), CAT)
    assert (p.action, p.confidence) == (ADD, LOW)


def test_backfilled_foreign_state_is_recorded_and_deferred():
    p = propose(_row(aid=7, state=None, place="Rocky Mountains, Tunnel Mountain", route="Gooseberry",
                     cleared=900000015), CAT, {7: "Alberta"})
    assert (p.action, p.confidence, p.route_id, p.add_key) == (v2.DEFERRED, HIGH, None, None)
    assert "Canada" in p.reason and "state-backfill" in p.reason


def test_record_foreign_state_is_deferred_even_without_a_route_name():
    for route in ("Kain Route", "unnamed route"):
        p = propose(_row(state="British Columbia", place="Bugaboos, Bugaboo Spire", route=route, cleared=None), CAT)
        assert p.action == v2.DEFERRED and p.route_id is None


def test_owner_accepted_low_link_becomes_confident(monkeypatch):
    row = _row(aid=55, state="Colorado", place="Lumpy Ridge, The Book", route="East Face route", cleared=None)
    assert propose(row, CAT).confidence == LOW
    monkeypatch.setitem(v2.OWNER_ACCEPTED_LINKS, 55, "owner test")
    p = propose(row, CAT)
    assert (p.action, p.confidence) == (LINK, HIGH) and "owner test" in p.reason


def test_unnamed_route_keeps_only_the_area():
    p = propose(_row(state="Colorado", place="Staunton State Park, Elk Creek Spires", route="unnamed route",
                     cleared=900000010), CAT)
    assert (p.action, p.route_id, p.area_id, p.confidence) == (LEAVE, None, 900000124, HIGH)


def test_route_missing_at_a_known_place_is_added_there():
    p = propose(_row(state="Colorado", place="Rocky Mountain National Park, The Book of Lumpy Ridge",
                     route="J Crack", cleared=None), CAT)
    assert (p.action, p.confidence, p.area_id) == (ADD, HIGH, 900000123)


def test_confident_link_matches_under_the_named_place_over_a_same_name_elsewhere():
    p = propose(_row(state="California", place="Yosemite Valley, El Capitan", route="Consolation",
                     cleared=900000012), CAT)
    assert (p.action, p.route_id, p.confidence) == (LINK, 900000011, HIGH)


def test_two_same_name_routes_at_the_place_are_unsure():
    p = propose(_row(state="Colorado", place="Lumpy Ridge, The Book", route="East Face route", cleared=None), CAT)
    assert (p.action, p.confidence) == (LINK, LOW)


def test_common_name_needs_to_be_filed_under_the_place():
    cat = _catalog([(900000016, "North Face", 900000132, False)])
    p = propose(_row(state="Nevada", place="Kyle Canyon", route="North Face route", cleared=None), cat)
    assert p.action == ADD


def test_export_and_summary(tmp_path, monkeypatch):
    monkeypatch.setattr(review, "REVIEW_DIR", tmp_path)
    rows = [_row(), _row(aid=2, state="Nevada", place="Kyle Canyon, Angel Falls", route="Hosemonster", cleared=None)]
    props = v2.propose_all(rows, CAT)
    out = tmp_path / "v2.csv"
    review._write(out, v2.export_rows(props, CAT, {r.accident_id: r for r in rows}), v2.EXPORT_COLUMNS, "owner_decision")
    lines = list(csv.DictReader(out.open()))
    assert [line["proposal"] for line in lines] == [ADD, LINK]
    assert lines[1]["route_area"] == "Mount Charleston Winter" and lines[0]["area_name"] == "Denali"
    s = v2.summary(props, {r.accident_id: r for r in rows})
    assert s["by_outcome"] == {"add_route": 1, "link": 1} and s["routes_to_add"] == 1


def test_kept_summary_verdicts():
    kept = _row(aid=3, state="Nevada", place="Kyle Canyon, Angel Falls", route="Hosemonster", cleared=900000007,
                legacy=900000002, hold="kept_conflict")
    [p] = v2.propose_all([kept], CAT)
    assert v2.kept_summary([p], {3: kept})["by_verdict"] == {"agrees_with_kept_link/high": 1}


def test_build_catalog_counts_routes_under_each_area():
    cat = v2.build_catalog([(900000001, "A", 900000123), (900000002, "B", 900000122)],
                           [(900000120, "Colorado", "CO", None, None, "900000120"),
                            (900000122, "Lumpy Ridge", "CO", 40.4, -105.5, "900000120.900000122"),
                            (900000123, "Book, The", "CO", 40.4, -105.5, "900000120.900000122.900000123")],
                           frozenset())
    assert cat.areas[900000122].routes == 2 and cat.areas[900000123].routes == 1
    assert cat.routes[900000001].state_code == "CO" and cat.places["book"] == [900000123]


def test_cli_has_no_apply_flag():
    with pytest.raises(SystemExit):
        v2.build_parser().parse_args(["--out", "x.csv", "--apply"])


def test_common_name_under_a_whole_park_is_not_a_link():
    cat = _catalog([(900000017, "Northeast Ridge", 900000101, False)])
    p = propose(_row(place="Denali National Park, Mount Wake", route="North East Ridge", cleared=None), cat)
    assert p.action == ADD and p.route_id is None


def test_a_national_park_is_not_its_namesake_peak():
    assert "grand teton" not in v2.place_keys("Grand Teton National Park")
    assert "smith rock" in v2.place_keys("Smith Rock State Park")


def _supp(route_id=8000000001, name="Fixture Couloir", aliases=(), area_id=8100000001, area="Fixture Dome",
          state="AK", lat=63.0, lon=-151.0, check=False, status="active"):
    from datetime import date

    from app.pipelines.supplemental_catalog import SuppRoute
    return SuppRoute(route_id, f"sr{route_id % 1000:03d}", name, tuple(aliases), area_id, area, state, lat, lon, "summit",
                     "alpine", None, "https://example.org", date(2026, 12, 21), status, check, "r1")


def test_supplemental_routes_join_the_catalog_under_their_state_root():
    cat = v2.with_supplemental(CAT, [_supp(aliases=("Fixture Gully",)), _supp(route_id=8000000002, status="withdrawn")])
    r = cat.routes[8000000001]
    assert r.chain == (900000100, 8100000001) and 8000000002 not in cat.routes
    p = propose(_row(place="Alaska Range, Fixture Dome", route="Fixture Gully route", cleared=None), cat)
    assert (p.action, p.route_id, p.confidence) == (LINK, 8000000001, HIGH)


def test_supplemental_route_marked_check_is_only_a_low_link():
    cat = v2.with_supplemental(CAT, [_supp(check=True)])
    p = propose(_row(place="Fixture Dome", route="Fixture Couloir", cleared=None), cat)
    assert (p.action, p.confidence) == (LINK, LOW) and "check" in p.reason


def test_researched_route_stands_in_for_a_name_the_record_words_differently():
    cat = v2.with_supplemental(CAT, [_supp()])
    row = _row(aid=9, place="Mount McKinley", route="Hogsback", cleared=None)
    assert propose(row, cat).action == ADD
    p = propose(row, cat, researched={9: 8000000001})
    assert (p.action, p.route_id, p.confidence) == (LINK, 8000000001, HIGH) and "researched for this record" in p.reason
    foreign = propose(_row(aid=9, state="Alberta", route="Hogsback", cleared=None), cat, researched={9: 8000000001})
    assert foreign.action == v2.DEFERRED


def test_read_researched_refuses_mp_range_ids(tmp_path):
    f = tmp_path / "links.csv"
    f.write_text("accident_id,route_id\n1,8000000001\n")
    assert v2.read_researched(f) == {1: 8000000001}
    f.write_text("accident_id,route_id\n1,900000001\n")
    with pytest.raises(ValueError):
        v2.read_researched(f)


def test_place_names_match_regardless_of_spacing():
    cat = v2.with_supplemental(CAT, [_supp(area="Redgarden Wall", state="CO", lat=39.93, lon=-105.28, name="Rewritten")])
    p = propose(_row(state="Colorado", place="Eldorado Canyon State Park, Red Garden Wall", route="Rewritten",
                     cleared=None), cat)
    assert (p.action, p.route_id) == (LINK, 8000000001)


def test_a_longer_name_is_not_a_confident_pick_while_the_plain_name_exists_in_the_state():
    cat = _catalog([(900000020, "Headless Horseman", 900000123, False), (900000021, "Horseman", 900000120, True)])
    p = propose(_row(state="Colorado", place="Lumpy Ridge, The Book", route="Horseman", cleared=None), cat)
    assert p.action == ADD and p.level_route_id == 900000021
    near = _catalog([(900000020, "Headless Horseman", 900000123, False), (900000021, "Horseman", 900000122, False)])
    q = propose(_row(state="Colorado", place="Lumpy Ridge, The Book", route="Horseman", cleared=None), near)
    assert (q.action, q.route_id) == (LINK, 900000021)
    elsewhere = _catalog([(900000020, "Headless Horseman", 900000123, False), (900000021, "Horseman", 900000124, False)])
    far = propose(_row(state="Colorado", place="Lumpy Ridge, The Book", route="Horseman", cleared=None), elsewhere)
    assert (far.action, far.route_id, far.confidence) == (LINK, 900000020, HIGH)
    alone = _catalog([(900000020, "Headless Horseman", 900000123, False)])
    assert propose(_row(state="Colorado", place="Lumpy Ridge, The Book", route="Horseman", cleared=None),
                   alone).confidence == HIGH


def test_owner_place_only_answer_keeps_the_named_area_and_no_route(monkeypatch):
    monkeypatch.setitem(v2.OWNER_PLACE_ONLY, 77, ("Ragged Mountain", "test"))
    monkeypatch.setitem(v2.OWNER_PLACE_ONLY, 78, ("Nowhere Crag", "test"))
    monkeypatch.setitem(v2.OWNER_PLACE_ONLY, 79, (900000121, "test"))
    p = propose(_row(77, state="Connecticut", place="Ragged Mountain", route="Diagonal", cleared=None), CAT,
                researched={77: 900000008})
    assert (p.action, p.route_id, p.area_id, p.confidence) == (LEAVE, None, 900000141, HIGH)
    q = propose(_row(78, state="Connecticut", place="Ragged Mountain", route="Diagonal", cleared=None), CAT)
    assert (q.action, q.area_id, q.confidence) == (LEAVE, None, LOW)
    r = propose(_row(79, state="Colorado", place="Rocky Mountain National Park", route="", cleared=None), CAT)
    assert (r.action, r.area_id, r.confidence) == (LEAVE, 900000121, HIGH)


def test_owner_place_only_prefers_the_area_named_exactly_as_the_owner_wrote_it(monkeypatch):
    extra = [(900000160, "Thatchtop Mountain", "CO", 40.28, -105.65, (900000120, 900000160)),
             (900000161, "Thatchtop Mt (SE aspect)", "CO", 40.27, -105.64, (900000120, 900000161))]
    cat = Catalog.build(CAT.routes.values(), [*CAT.areas.values(), *(Area(*a, 0) for a in extra)])
    monkeypatch.setitem(v2.OWNER_PLACE_ONLY, 80, ("Thatchtop Mountain", "test"))
    p = propose(_row(80, state="Colorado", place="Rocky Mountain National Park, Thatchtop", route="Snake",
                     cleared=None), cat)
    assert (p.area_id, p.confidence) == (900000160, HIGH)
