import argparse
import asyncio
import csv
import uuid
from datetime import date

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from app.data.repair import dedupe, review
from app.data.repair.__main__ import STEPS
from app.data.repair.dedupe import (
    _dup_row,
    DupRow,
    band,
    candidate_pairs,
    canonical,
    date_interval,
    decide,
    decide_all,
    different_peaks,
    exact_groups,
    group_changes,
    nps_label_only,
    nps_label_only_sql,
    nps_same_day_groups,
    nps_same_day_key,
    heads,
    groups,
    interval_gap_days,
    next_version,
    owned_by_r5,
    pair_score,
    peak_key,
    places_agree,
    resolve_merges,
    row_interval,
    rule_version,
    untrusted_pairs,
)
from app.data.repair.framework import apply_changes
from tests.pgtest import ADMIN_URL, fetch, migrated_db, requires_pg, run_sql, sa_url
from tests.verify.test_phase2a_repair import R5_EXACT_DUPLICATES_SQL


def r(i, d=date(2010, 7, 1), lat=40.0, lon=-105.0, typ="fall", sev="serious", place="Fixture Peak",
      fam="aac", dp="day", gp="exact", key=None, **kw):
    return DupRow(i, fam, d, lat, lon, typ, sev, place, dp, gp, key or (i,), **kw)


def test_identical_facts_score_1_and_far_apart_rows_are_not_candidates():
    assert pair_score(r(1), r(2)) == 1.0
    rows = [r(1), r(2, d=date(2010, 7, 5)), r(3, lat=40.2)]
    assert [(a, b) for a, b, _ in candidate_pairs(rows)] == []


def test_unknown_components_score_half():
    assert pair_score(r(1, typ=None, sev=None), r(2, typ=None, sev=None)) == pytest.approx(0.85)


def test_unknown_distance_scores_half_not_zero():
    # D6: decision 7 says an unknown component scores 0.5; it matters once O2 pairs untrusted points.
    assert pair_score(r(1, gp="region_fallback"), r(2)) == pytest.approx(1.0 - 0.25 * 0.5)


def test_area_and_centroid_points_get_half_distance_credit():
    # I2 (owner): only exact/crag points vouch for co-location in full.
    assert pair_score(r(1, gp="area"), r(2)) == pytest.approx(1.0 - 0.25 * 0.5)
    assert pair_score(r(1, gp="crag"), r(2, gp="crag")) == 1.0
    assert pair_score(r(1, gp="park_centroid"), r(2, gp="area")) == pytest.approx(1.0 - 0.25 * 0.5)


def test_auto_merge_needs_matching_place_names():
    same_crag = (r(1, place="longs kieners", mountain_key="longs", route_key="kieners"),
                 r(2, fam="nps", place="longs", mountain_key="longs", narrative=NPS_NARRATIVE))
    assert decide(*same_crag, pair_score(*same_crag), "distance") == "merge"
    unnamed = (r(1, place=""), r(2, fam="nps", place=""))
    assert pair_score(*unnamed) >= 0.90 and decide(*unnamed, pair_score(*unnamed), "distance") == "review"
    shared_summit = (r(1, place="sneffels east", mountain_key="sneffels", route_key="east"),
                     r(2, place="sneffels lavender couloir", mountain_key="sneffels", route_key="lavender couloir"))
    assert decide(*shared_summit, 0.95, "distance") == "merge"


def test_a_shared_generic_route_name_does_not_join_two_mountains():
    # N1: "Standard Route" on Whitney and on Russell, same day, under 5 km apart.
    whitney = r(1, lat=36.5785, lon=-118.2923, place="whitney standard route", mountain_key="whitney",
                route_key="standard route")
    russell = r(2, lat=36.5875, lon=-118.2923, place="russell standard route", mountain_key="russell",
                route_key="standard route")
    [(_, _, score)] = candidate_pairs([whitney, russell])
    assert band(score) == "merge" and decide(whitney, russell, score, "distance") == "review"
    same = r(3, place="whitney standard route", mountain_key="whitney", route_key="standard route")
    assert places_agree(whitney, same)
    # A blank mountain on one side does not conflict, so the shared route counts.
    unnamed_mountain = r(4, place="standard route", route_key="standard route")
    assert places_agree(whitney, unnamed_mountain)


def test_peak_key_cuts_park_and_range_qualifiers():
    assert peak_key("Fixture Mountain, Sample National Park") == peak_key("Mt. Fixture") == "fixture"
    assert peak_key("Fixture Peak (Sample Range)") == "fixture"
    for blank in (None, "", "  ", "Mt.", "N/A", "Unnamed Peak", "Unknown", "Sample National Park", "Sample Range",
                  "Sample N.P.", "Sample N. P.", "Sample Range, Sample N.F.", "Sample Range, CO", "Unknown, CO",
                  "Colorado", "Unnamed peak, north face", "Sample Range, Fixture Couloir", "Unknown; East Ridge"):
        assert peak_key(blank) == ""


@pytest.mark.parametrize("mountain", [
    "Sample Range, Fixture Peak", "Sample NP - Fixture Peak", "Sample N.P., Fixture Peak", "Sample S.P.; Fixture Peak",
    "Sample Range/Fixture Peak", "Fixture Peak; Sample Range", "Fixture Peak - Sample N.F.",
])
def test_peak_key_finds_the_peak_after_or_before_an_area_part(mountain):
    assert peak_key(mountain) == "fixture"


def test_a_leading_area_does_not_hide_two_different_peaks():
    for a, b in (("Sample Range, Fixture Peak", "Sample Range, Other Peak"),
                 ("Sample NP - Fixture Peak", "Sample NP - Other Peak")):
        pair = _peaks(a, b)
        assert different_peaks(*pair)
        [(_, _, score)] = candidate_pairs(pair)
        assert decide(*pair, score, "distance") == "review"


def test_a_dot_without_a_space_still_separates_words():
    assert peak_key("Mt.Fixture") == peak_key("Mount Fixture") == "fixture"
    pair = _peaks("Mt.Fixture", "Mount Fixture")
    [(_, _, score)] = candidate_pairs(pair)
    assert not different_peaks(*pair) and decide(*pair, score, "distance") == "merge"


def test_a_state_or_a_face_part_is_skipped_for_the_peak_behind_it():
    assert peak_key("CO, Fixture Peak") == peak_key("Fixture Peak, CO") == "fixture"
    assert peak_key("North Face, Fixture Peak") == "fixture"


def test_a_thousands_comma_is_part_of_the_peak_name():
    assert peak_key("Peak 13,200") != peak_key("Peak 13,400")
    assert different_peaks(*_peaks("Peak 13,200", "Peak 13,400"))


def _peaks(a, b, **kw):
    return (_raw(accident_id=900000001, mountain=a, route=None, **kw),
            _raw(accident_id=900000002, mountain=b, route=None, **kw))


def test_same_peak_with_a_qualifier_still_auto_merges():
    pair = _peaks("Fixture Peak, Sample NP", "Fixture Peak")
    [(_, _, score)] = candidate_pairs(pair)
    assert not different_peaks(*pair) and decide(*pair, score, "distance") == "merge"
    assert not different_peaks(*_peaks("Fixture Mountain, Sample National Park", "Fixture Mountain"))
    # A peak named inside the other's name is the same peak, not a neighbour.
    assert not different_peaks(*_peaks("North Fixture", "Fixture Peak"))


def test_different_peaks_go_to_review_not_merge_or_distinct():
    # Close enough spellings to pass places_agree: the r5-v1 gap the guard closes.
    pair = _peaks("Fixtur Peak", "Fixture Peak", source="avalanche")
    [(lo, hi, score)] = candidate_pairs(pair)
    assert places_agree(*pair) and band(score) == "merge"
    assert different_peaks(*pair) and decide(*pair, score, "distance") == "review"
    plan = decide_all({row.accident_id: row for row in pair}, {})
    assert (lo, hi) not in plan.decided and [(p[0], p[1], p[3]) for p in plan.review] == [(lo, hi, "distance")]
    assert plan.merges == []


def test_an_owner_decision_still_outranks_the_peak_guard():
    pair = _peaks("Fixtur Peak", "Fixture Peak")
    plan = decide_all({row.accident_id: row for row in pair}, {(900000001, 900000002): "merge"})
    assert plan.merges == [(900000001, 900000002)] and plan.review == []


def test_blank_or_generic_peak_names_leave_the_rule_unchanged():
    for a, b in ((None, None), ("Fixture Peak", None), ("Mt.", "Fixture Peak"), ("Unnamed Peak", "Sample Peak")):
        pair = _peaks(a, b)
        assert not different_peaks(*pair)
    with_route = (_raw(accident_id=900000001, mountain=None, route="Fixture Couloir"),
                  _raw(accident_id=900000002, mountain="Fixture Peak", route="Fixture Couloir"))
    [(_, _, score)] = candidate_pairs(with_route)
    assert decide(*with_route, score, "distance") == "merge"


def _raw(**kw):
    base = {
        "accident_id": 1, "source": "AAC", "date": date(2010, 7, 1), "latitude": 40.0, "longitude": -105.0,
        "accident_type": "fall", "activity": "rock_climbing", "injury_severity": "serious", "mountain": "Longs Peak",
        "route": "Kieners", "location": None, "state": "CO", "description": "x", "date_precision": "day",
        "geocode_precision": "exact", "year_lo": None, "year_hi": None, "year_source": None,
        "activity_class": "climbing", "country": "US", "excluded_reason": None,
    }
    return _dup_row(base | kw)


# test_migration_0006 runs the same cases through the accidents_clean view.
CLEAN_CASES = [
    ({}, True),
    ({"activity_class": "climbing_approach"}, True),
    ({"activity_class": "non_climbing"}, False),
    ({"activity_class": None}, False),
    ({"excluded_reason": "year_unverified"}, False),
    ({"country": None}, True),
    ({"country": ""}, False),
    ({"country": "CA"}, False),
]


@pytest.mark.parametrize(("override", "clean"), CLEAN_CASES)
def test_clean_flag_mirrors_what_accidents_clean_keeps(override, clean):
    assert _raw(**override).clean is clean


def test_dup_row_keys_mountain_and_route_separately():
    row = _raw()
    assert (row.mountain_key, row.route_key, row.place) == ("longs", "kieners", "longs kieners")


def test_two_park_centroid_falls_on_one_day_go_to_review_not_merge():
    for places in (("half dome", "el capitan"), ("", "")):
        a = r(1, fam="nps", gp="park_centroid", place=places[0])
        b = r(2, fam="nps", gp="park_centroid", place=places[1])
        [(_, _, score)] = candidate_pairs([a, b])
        assert decide(a, b, score, "distance") == "review"


def test_untrusted_pairs_go_to_review_whatever_their_score():
    a, b = r(1, gp="region_fallback", typ="fall", sev="fatal"), r(2, fam="nps", typ="avalanche", sev="minor", dp="year")
    assert pair_score(a, b) <= 0.40
    for basis in ("place_name", "place_mention", "narrative"):
        assert decide(a, b, pair_score(a, b), basis) == "review"
    assert decide(a, b, 0.99, "place_name") == "review"


def test_bands():
    assert (band(0.95), band(0.40), band(0.41), band(0.89)) == ("merge", "distinct", "review", "review")


def test_exact_groups_are_within_source_only():
    rows = [r(1, key=("k",)), r(2, key=("k",)), r(3, key=("k",), fam="nps")]
    assert exact_groups(rows) == [[1, 2]]


def test_exact_merge_needs_a_shared_date_or_narrative():
    # M2 (owner): two bare rows with no date and no narrative are not evidence of one incident.
    assert exact_groups([r(1, d=None, key=("k",)), r(2, d=None, key=("k",))]) == []
    told = [r(1, d=None, key=("k",), narrative="rappel anchor failed"), r(2, d=None, key=("k",), narrative="rappel anchor failed")]
    assert exact_groups(told) == [[1, 2]]


def test_groups_are_transitive():
    assert groups([1, 2, 3, 4], [(1, 2), (2, 3)]) == [[1, 2, 3]]


def test_canonical_precedence_day_then_geocode_then_aac_then_lowest_id():
    assert canonical([r(5, dp="month"), r(9, dp="day")]) == 9
    assert canonical([r(5, gp="region_fallback"), r(9, gp="exact")]) == 9
    assert canonical([r(5, fam="nps"), r(9, fam="aac")]) == 9
    assert canonical([r(9), r(5)]) == 5


def test_canonical_head_is_a_row_accidents_clean_keeps_when_any_member_is():
    # I3 (owner): a day-precision head that the clean set excludes would drop the incident.
    excluded_day = r(5, dp="day", clean=False)
    kept_month = r(9, dp="month", gp="area", fam="nps")
    assert canonical([excluded_day, kept_month]) == 9
    assert canonical([excluded_day, r(9, dp="month", clean=False)]) == 5


def test_new_owner_decision_produces_a_new_rule_version():
    a = rule_version({(1, 2): "merge"})
    b = rule_version({(1, 2): "distinct"})
    assert a != b and a.startswith("r5-v4+") and rule_version({(1, 2): "merge"}) == a


def test_the_same_day_rule_starts_a_fresh_r5_v4_version_after_earlier_runs():
    version = rule_version({(1, 2): "merge"})
    assert version.startswith("r5-v4+")
    # A different base never shares a generation with r5-v1/v2/v3, so nothing is skipped as recorded.
    assert next_version(version, ["r5-v1+x", "r5-v2+y", "r5-v3+z"]) == version
    assert next_version(version, ["r5-v2+x", version, "r5-v2+y"]) == version + ".2"


def test_rule_version_follows_the_group_heads_too():
    # Same decisions, but R3 relabelled a point so the other row now heads the group.
    assert rule_version({(1, 2): "merge"}, heads={1: 1, 2: 1}) != rule_version({(1, 2): "merge"}, heads={1: 2, 2: 2})


def test_a_returning_outcome_gets_a_new_generation_and_a_rerun_reuses_the_latest():
    assert next_version("r5-v1+a", []) == "r5-v1+a"
    assert next_version("r5-v1+a", ["r5-v1+a"]) == "r5-v1+a"
    # A -> B -> A: A's revision keys already exist, so reusing "r5-v1+a" would skip every row.
    assert next_version("r5-v1+a", ["r5-v1+a", "r5-v1+b"]) == "r5-v1+a.2"
    assert next_version("r5-v1+a", ["r5-v1+a", "r5-v1+b", "r5-v1+a.2"]) == "r5-v1+a.2"
    assert next_version("r5-v1+a", ["r5-v1+a", "r5-v1+b", "r5-v1+a.2", "r5-v1+b.2"]) == "r5-v1+a.3"


def test_date_intervals_follow_precision():
    assert date_interval(date(2010, 7, 15), "month") == (date(2010, 7, 1), date(2010, 7, 31))
    assert date_interval(date(2010, 7, 1), "year") == (date(2010, 1, 1), date(2010, 12, 31))
    assert date_interval(date(2010, 7, 3), "day") == (date(2010, 7, 3), date(2010, 7, 3))
    assert date_interval(date(2010, 7, 3), "unknown") is None


def test_neighbour_year_ranges_use_year_lo_to_year_hi():
    ranged = r(1, d=date(2003, 7, 1), dp="year", year_lo=2002, year_hi=2004, year_source="aac_source_id_neighbours")
    day = r(2, d=date(2004, 11, 2), fam="nps")
    assert row_interval(ranged) == (date(2002, 1, 1), date(2004, 12, 31))
    assert interval_gap_days(row_interval(ranged), row_interval(day)) == 0
    assert [(a, b) for a, b, _ in candidate_pairs([ranged, day])] == [(1, 2)]
    # A neighbour row without its range has no usable interval: never paired on its point year.
    assert row_interval(r(3, dp="year", year_source="aac_source_id_neighbours")) is None


def test_month_precision_row_pairs_with_a_day_record_in_the_same_month():
    aac = r(1, d=date(2010, 7, 15), dp="month")
    nps = r(2, d=date(2010, 7, 3), fam="nps", dp="day", gp="park_centroid")
    [(lo, hi, score)] = candidate_pairs([aac, nps])
    assert (lo, hi) == (1, 2)
    assert score < pair_score(r(3), r(4)) and band(score) == "review"


def test_untrusted_points_never_make_a_pair():
    a = r(1, gp="region_fallback")
    b = r(2, gp="region_fallback")
    assert candidate_pairs([a, b]) == []


def test_untrusted_rows_pair_on_date_state_and_text_evidence():
    fallback = r(1, gp="region_fallback", place="sneffels", state="CO", names=("sneffels",))
    nps = r(2, d=date(2010, 7, 2), fam="nps", lat=38.0, lon=-107.8, place="sneffels", state="CO")
    other_state = r(3, gp="region_fallback", place="sneffels", state="UT")
    unrelated = r(4, gp="unknown", place="grays", state="CO", narrative="avalanche on the east face")
    far_in_time = r(5, d=date(2010, 7, 9), gp="unknown", place="sneffels", state="CO")
    got = untrusted_pairs([fallback, nps, other_state, unrelated, far_in_time])
    assert [(a, b, basis) for a, b, _, basis in got] == [(1, 2, "place_name")]


def test_untrusted_pairs_accept_a_place_mentioned_in_the_other_narrative():
    aac = r(1, gp="region_fallback", place="", state=None, names=("capitol",),
            narrative="the party was descending the knife edge")
    nps = r(2, fam="nps", place="", state="CO", narrative="a climber fell from the knife edge on capitol peak")
    [(lo, hi, _, basis)] = untrusted_pairs([aac, nps])
    assert (lo, hi, basis) == (1, 2, "place_mention")


def test_untrusted_pairs_accept_similar_narratives_but_not_generic_overlap():
    words = "ranger rescue helicopter hoisted injured scrambler below saddle loose gully"
    a = r(1, gp="unknown", place="", state="WA", narrative=words)
    b = r(2, fam="nps", gp="unknown", place="", state="WA", narrative=words + " evening")
    c = r(3, gp="unknown", place="", state="WA", narrative="the climber fell and the rope caught the fall")
    d = r(4, fam="nps", gp="unknown", place="", state="WA", narrative="a climber fell when the rope was cut")
    assert [(x, y, basis) for x, y, _, basis in untrusted_pairs([a, b])] == [(1, 2, "narrative")]
    assert untrusted_pairs([c, d]) == []


def test_trusted_pairs_stay_on_the_distance_rule():
    # Both points trusted: the 5 km rule decides alone, so a far pair is not rescued by text.
    a = r(1, place="sneffels", state="CO")
    b = r(2, lat=41.0, place="sneffels", state="CO")
    assert untrusted_pairs([a, b]) == [] and candidate_pairs([a, b]) == []


def test_group_changes_reset_rows_that_left_a_group():
    by_id = {i: r(i) for i in (1, 2, 3)}
    merged = {(c.accident_id, c.field): c.new_value for c in group_changes(by_id, [(1, 2)])}
    assert merged[(1, "incident_group_id")] == 1 and merged[(2, "is_canonical")] is False
    assert merged[(3, "incident_group_id")] is None and merged[(3, "is_canonical")] is True
    split = {(c.accident_id, c.field): c.new_value for c in group_changes(by_id, [])}
    assert all(split[(i, "incident_group_id")] is None and split[(i, "is_canonical")] is True for i in (1, 2, 3))


def test_owner_distinct_withholds_auto_merges_that_would_join_the_pair():
    decided = {(1, 2): ("merge", "auto"), (2, 3): ("merge", "auto"), (1, 3): ("distinct", "owner"), (4, 5): ("merge", "auto")}
    merges, withheld = resolve_merges([1, 2, 3, 4, 5], decided)
    assert merges == [(4, 5)] and withheld == {(1, 2): (1, 3), (2, 3): (1, 3)}


def test_auto_distinct_inside_a_transitive_auto_group_sends_the_merges_to_the_owner():
    decided = {(1, 2): ("merge", "auto"), (2, 3): ("merge", "auto"), (1, 3): ("distinct", "auto")}
    assert resolve_merges([1, 2, 3], decided) == ([], {(1, 2): (1, 3), (2, 3): (1, 3)})


def test_a_pending_review_pair_inside_a_merged_group_withholds_its_auto_merges():
    # I1: A-B 0.90 and B-C 0.90 auto-merge, A-C 0.80 waits for the owner; merging A-B-C would
    # decide A-C before the owner does.
    decided = {(1, 2): ("merge", "auto"), (2, 3): ("merge", "auto")}
    assert resolve_merges([1, 2, 3], decided, pending=[(1, 3)]) == ([], {(1, 2): (1, 3), (2, 3): (1, 3)})
    # Owner merges that already join the pair settle it.
    owner = {(1, 2): ("merge", "owner"), (2, 3): ("merge", "owner")}
    assert resolve_merges([1, 2, 3], owner, pending=[(1, 3)]) == ([(1, 2), (2, 3)], {})


def test_planning_passes_pending_review_pairs_to_the_merge_resolver():
    # 1.5 km steps: A-B and B-C score 0.925 (merge), A-C at 3 km scores 0.85 (review).
    a, b, c = r(1, lat=40.0), r(2, lat=40.0135), r(3, lat=40.027)
    plan = decide_all({x.accident_id: x for x in (a, b, c)}, {})
    assert plan.merges == []
    assert sorted((lo, hi, basis) for lo, hi, _, basis in plan.review) == [
        (1, 2, "conflict"), (1, 3, "distance"), (2, 3, "conflict")
    ]
    assert plan.conflict_with == {(1, 2): (1, 3), (2, 3): (1, 3)}


def test_owner_merges_override_an_auto_distinct():
    decided = {(1, 2): ("merge", "owner"), (2, 3): ("merge", "owner"), (1, 3): ("distinct", "auto")}
    assert resolve_merges([1, 2, 3], decided) == ([(1, 2), (2, 3)], {})


def test_contradictory_owner_decisions_are_refused():
    decided = {(1, 2): ("merge", "owner"), (2, 3): ("merge", "owner"), (1, 3): ("distinct", "owner")}
    with pytest.raises(ValueError, match="owner decisions contradict"):
        resolve_merges([1, 2, 3], decided)


def test_r5_owns_only_rows_it_last_labelled():
    assert owned_by_r5(True, None, [])
    assert owned_by_r5(False, 4, ["r5-v1+abc"])
    assert not owned_by_r5(False, None, [])
    assert not owned_by_r5(True, None, ["r5-v1+abc", "r11-v1"])


def test_cli_registers_the_dedupe_steps():
    assert {"r5", "r5-import"} <= set(STEPS)


SEED = """
INSERT INTO accidents (accident_id, source, date, latitude, longitude) VALUES
  (1, 'AAC', '2010-07-02', 40.0, -105.0),
  (2, 'AAC', '2010-07-02', 40.0, -105.0);
"""


@requires_pg
def test_flip_to_distinct_restores_canonical_rows():
    async def scenario(url: str) -> None:
        engine = create_async_engine(url)
        by_id = {1: r(1), 2: r(2)}
        try:
            async with engine.begin() as conn:
                await apply_changes(conn, group_changes(by_id, [(1, 2)]),
                                    rule_version=rule_version({(1, 2): "merge"}), run_id=uuid.uuid4())
            async with engine.begin() as conn:
                await apply_changes(conn, group_changes(by_id, []),
                                    rule_version=rule_version({(1, 2): "distinct"}), run_id=uuid.uuid4())
            async with engine.connect() as conn:
                rows = (await conn.execute(text(
                    "SELECT accident_id, incident_group_id, is_canonical FROM accidents ORDER BY 1"))).all()
            assert [tuple(x) for x in rows] == [(1, None, True), (2, None, True)]
        finally:
            await engine.dispose()

    with migrated_db(seed_sql=SEED) as name:
        asyncio.run(scenario(sa_url(name)))


# 1/2 exact duplicates; 3/4 a same-day cross-source auto merge (4's description is long enough to
# count as an NPS narrative, r5-v3); 5/6 a month row against a day
# record (review band); 7/8 an untrusted AAC point and an NPS record of the same summit and
# state (O2: review); 10 and 11 share the window with 7/8 but lack the evidence or the state;
# 9 was marked non-canonical outside R5.
R5_SEED = """
INSERT INTO accidents (accident_id, source, source_id, date, latitude, longitude, accident_type, injury_severity,
                       mountain, route, state, description, date_precision, geocode_precision, activity) VALUES
  (1, 'AAC', '1', '2010-07-02', 40.0, -105.0, 'fall', 'serious', 'Fixture Peak', NULL, 'CO', 'same words', 'day', 'area', 'rock_climbing'),
  (2, 'AAC', '1b', '2010-07-02', 40.0, -105.0, 'fall', 'serious', 'Fixture Peak', NULL, 'CO', 'same words', 'day', 'area', 'rock_climbing'),
  (3, 'AAC', '3', '2011-08-10', 41.0, -106.0, 'fall', 'fatal', 'Longs Peak', NULL, 'CO', 'alpha text', 'day', 'crag', 'mountaineering'),
  (4, 'NPS', NULL, '2011-08-10', 41.001, -106.0, 'fall', 'fatal', 'Longs Peak', NULL, 'CO', 'bravo text one two three four five six seven eight nine ten eleven twelve thirteen', 'day', 'crag', 'hiking'),
  (5, 'AAC', '5', '2012-06-15', 42.0, -107.0, 'fall', 'serious', 'Fixture Spire', NULL, 'WY', 'charlie text', 'month', 'area', 'rock_climbing'),
  (6, 'NPS', NULL, '2012-06-03', 42.0, -107.0, 'fall', 'serious', 'Fixture Spire', NULL, 'WY', 'delta text', 'day', 'park_centroid', 'rock_climbing'),
  (7, 'AAC', '7', '2013-05-04', 39.7, -105.0, 'fall', 'serious', 'Mount Sneffels', NULL, 'Colorado', 'echo text', 'day', 'region_fallback', 'mountaineering'),
  (8, 'NPS', NULL, '2013-05-05', 38.0, -107.8, 'fall', 'serious', 'Sneffels', NULL, 'CO', 'foxtrot text', 'day', 'exact', 'hiking'),
  (9, 'AAC', '9', '2014-01-01', 40.0, -105.0, 'fall', 'serious', 'Fixture Peak', NULL, 'CO', 'golf text', 'day', 'area', 'rock_climbing'),
  (10, 'avalanche.org', NULL, '2013-05-05', 39.7, -105.0, 'avalanche', 'fatal', 'Grays Peak', NULL, 'CO', 'hotel text', 'day', 'region_fallback', 'backcountry_skiing'),
  (11, 'AAC', '11', '2013-05-04', 40.7, -111.9, 'fall', 'serious', 'Sneffels', NULL, 'UT', 'india text', 'day', 'region_fallback', 'mountaineering');
UPDATE accidents SET is_canonical = false WHERE accident_id = 9;
INSERT INTO source_ingest_log (run_id, source, status) VALUES
  (gen_random_uuid(), 'repair:r3', 'ok'), (gen_random_uuid(), 'repair:r4', 'ok');
"""

GROUPS_SQL = "SELECT accident_id, incident_group_id, is_canonical FROM accidents ORDER BY accident_id"


async def _all(conn, sql: str) -> list[tuple]:
    return [tuple(x) for x in await conn.execute(text(sql))]


def _args(**kw) -> argparse.Namespace:
    return argparse.Namespace(**({"apply": False, "out": None, "overwrite": False, "review_file": None} | kw))


def _fill(path, values: dict[tuple[str, str], str]) -> None:
    with path.open(newline="", encoding="utf-8-sig") as fh:
        rows = list(csv.DictReader(fh))
    for row in rows:
        row["decision"] = values[(row["low_id"], row["high_id"])]
    with path.open("w", newline="", encoding="utf-8-sig") as fh:
        writer = csv.DictWriter(fh, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)


def _decisions_file(path, rows: list[tuple[int, int, str]]):
    with path.open("w", newline="", encoding="utf-8") as fh:
        writer = csv.writer(fh)
        writer.writerow(["low_id", "high_id", "score", "decision"])
        for lo, hi, d in rows:
            writer.writerow([lo, hi, 0.5, d])
    return path


@requires_pg
def test_r5_round_trip_auto_bands_owner_review_flip_and_flip_back(tmp_path, monkeypatch):
    monkeypatch.setattr(review, "REVIEW_DIR", tmp_path)
    out = tmp_path / "duplicates.csv"

    async def scenario(url: str) -> None:
        engine = create_async_engine(url)
        try:
            async with engine.connect() as conn:
                dry = await dedupe.run_r5(conn, _args())
                assert dry["mode"] == "dry_run" and dry["review_pairs"] == 2
                assert await _all(conn, "SELECT count(*) FROM internal.duplicate_decisions") == [(0,)]
            assert not out.exists()

            async with engine.begin() as conn:
                first = await dedupe.run_r5(conn, _args(apply=True))
            async with engine.begin() as conn:
                again = await dedupe.run_r5(conn, _args(apply=True, overwrite=True))
            async with engine.connect() as conn:
                after_first = await _all(conn, GROUPS_SQL)
                auto = await _all(
                    conn,
                    "SELECT low_id, high_id, decision, decided_by, run_id::text FROM internal.duplicate_decisions ORDER BY 1, 2",
                )
            assert first["review_pending"] == 2 and first["skipped"] == {"labelled_elsewhere": 1}
            assert (again["applied"], again["rule_version"]) == (0, first["rule_version"])
            assert after_first == [
                (1, 1, True), (2, 1, False), (3, 3, True), (4, 3, False), (5, None, True), (6, None, True),
                (7, None, True), (8, None, True), (9, None, False), (10, None, True), (11, None, True),
            ]
            # D13: auto decisions carry the latest run, so a spot check can sample that run alone.
            assert [a[:4] for a in auto] == [(1, 2, "merge", "auto"), (3, 4, "merge", "auto")]
            assert {a[4] for a in auto} == {again["run_id"]}

            with out.open(newline="", encoding="utf-8") as fh:
                exported = list(csv.DictReader(fh))
            assert "description" not in exported[0] and list(exported[0])[-1] == "decision"
            assert [e["conflict_with"] for e in exported] == ["", ""]
            assert [(e["low_id"], e["high_id"], e["basis"]) for e in exported] == [("5", "6", "distance"), ("7", "8", "place_name")]
            assert {e["source_id_a"] for e in exported} == {"5", "7"}
            assert not any("text" in v for e in exported for v in e.values())

            stray = _decisions_file(tmp_path / "stray.csv", [(7, 10, "merge")])
            async with engine.connect() as conn:
                with pytest.raises(ValueError, match="not a pair R5 scores"):
                    await dedupe.run_r5_import(conn, _args(review_file=str(stray), apply=True))

            _fill(out, {("5", "6"): "Merge", ("7", "8"): "distinct"})
            async with engine.begin() as conn:
                imported = await dedupe.run_r5_import(conn, _args(review_file=str(out), apply=True))
            async with engine.begin() as conn:
                reimported = await dedupe.run_r5_import(conn, _args(review_file=str(out), apply=True))
            async with engine.begin() as conn:
                decided = await dedupe.run_r5(conn, _args(apply=True))
            async with engine.connect() as conn:
                after_owner = await _all(conn, GROUPS_SQL)
            assert imported["imported"] == 2 and reimported == imported | {"imported": 0, "unchanged": 2}
            assert imported["overwritten"] == []
            assert decided["review_pending"] == 0 and decided["review_pairs"] == 0
            assert after_owner[4:6] == [(5, 6, False), (6, 6, True)]

            flip = _decisions_file(tmp_path / "flip.csv", [(5, 6, "distinct")])
            async with engine.connect() as conn:
                with pytest.raises(ValueError, match="already decided differently"):
                    await dedupe.run_r5_import(conn, _args(review_file=str(flip), apply=True))
            async with engine.begin() as conn:
                flip_import = await dedupe.run_r5_import(conn, _args(review_file=str(flip), apply=True, overwrite=True))
                await dedupe.run_r5(conn, _args(apply=True))
            assert flip_import["overwritten"] == ["5-6: merge->distinct"]
            async with engine.connect() as conn:
                flipped = await _all(conn, GROUPS_SQL)
            assert flipped[4:6] == [(5, None, True), (6, None, True)]

            back = _decisions_file(tmp_path / "back.csv", [(5, 6, "merge")])
            async with engine.begin() as conn:
                await dedupe.run_r5_import(conn, _args(review_file=str(back), apply=True, overwrite=True))
                back_run = await dedupe.run_r5(conn, _args(apply=True))
            async with engine.connect() as conn:
                restored = await _all(conn, GROUPS_SQL)
                logged = await _all(
                    conn,
                    "SELECT validation_report->>'review_pending' FROM source_ingest_log "
                    "WHERE source = 'repair:r5' ORDER BY finished_at",
                )
            assert back_run["rule_version"] == decided["rule_version"] + ".2"
            assert restored == after_owner
            assert logged == [("2",), ("2",), ("0",), ("0",), ("0",)]
        finally:
            await engine.dispose()

    with migrated_db(seed_sql=R5_SEED) as name:
        asyncio.run(scenario(sa_url(name)))


@requires_pg
def test_r5_refuses_before_r3_and_import_refuses_blank_or_unscored_pairs(tmp_path):
    async def scenario(url: str) -> None:
        engine = create_async_engine(url)
        try:
            blank = _decisions_file(tmp_path / "blank.csv", [(5, 6, "")])
            async with engine.connect() as conn:
                with pytest.raises(ValueError, match="decision must be merge or distinct"):
                    await dedupe.run_r5_import(conn, _args(review_file=str(blank)))
            unscored = _decisions_file(
                tmp_path / "unscored.csv", [(1, 3, "distinct")]
            )
            async with engine.connect() as conn:
                with pytest.raises(ValueError, match="not a pair R5 scores"):
                    await dedupe.run_r5_import(conn, _args(review_file=str(unscored)))
                # N4: canonical choice reads R4's activity classes.
                await conn.execute(text("DELETE FROM source_ingest_log WHERE source = 'repair:r4'"))
                with pytest.raises(SystemExit, match="apply r4 first"):
                    await dedupe.run_r5(conn, _args())
                await conn.execute(text("DELETE FROM source_ingest_log"))
                with pytest.raises(SystemExit, match="apply r3 first"):
                    await dedupe.run_r5(conn, _args())
        finally:
            await engine.dispose()

    with migrated_db(seed_sql=R5_SEED) as name:
        asyncio.run(scenario(sa_url(name)))


NPS_LABEL = "Hiking - Medical"
NPS_NARRATIVE = " ".join(f"fixtureword{n}" for n in range(15))


def _nps(i, description, **kw):
    base = {"source": "NPS", "activity": "Hiking", "mountain": "Sample National Park", "route": None,
            "geocode_precision": "park_centroid", "injury_severity": "fatal", "accident_type": "medical",
            "activity_class": "non_climbing", "description": description}
    return _raw(**(base | {"accident_id": i} | kw))


@pytest.mark.parametrize(("description", "label_only"), [
    (None, True), ("", True), (NPS_LABEL, True), ("nan", True), ("Rock Climbing - Fall", True),
    (" ".join(NPS_NARRATIVE.split()[:14]), True), (NPS_NARRATIVE, False),
])
def test_nps_label_only_is_an_empty_or_category_description(description, label_only):
    assert nps_label_only(_nps(900000001, description)) is label_only


def test_the_nps_rule_never_touches_other_sources():
    assert not nps_label_only(_raw(accident_id=900000001, description=NPS_LABEL))
    assert not nps_label_only(_raw(accident_id=900000001, source="avalanche", description=None))


def test_an_exact_nps_pair_with_no_narrative_and_no_day_goes_to_review_not_merge():
    pair = (_nps(900000001, NPS_LABEL, date_precision="month"), _nps(900000002, NPS_LABEL, date_precision="month"))
    rows = {row.accident_id: row for row in pair}
    assert exact_groups(list(pair)) == [[900000001, 900000002]]
    plan = decide_all(rows, {})
    assert plan.decided == {} and plan.merges == []
    assert [(lo, hi, basis) for lo, hi, _, basis in plan.review] == [(900000001, 900000002, "exact")]
    assert (900000001, 900000002) in plan.scored
    assert all(c.new_value is None or c.new_value is True for c in group_changes(rows, plan.merges))


def test_r5_v4_a_same_day_same_park_same_label_nps_pair_merges_automatically():
    rows = {i: _nps(i, NPS_LABEL) for i in (900000001, 900000002)}
    plan = decide_all(rows, {})
    assert plan.decided == {(900000001, 900000002): ("merge", 1.0, "auto")} and plan.review == []
    assert plan.merges == [(900000001, 900000002)]
    assert heads(rows, plan.merges) == {900000001: 900000001, 900000002: 900000001}


def test_r5_v4_a_same_day_group_of_six_becomes_one_accident():
    ids = range(900000001, 900000007)
    rows = {i: _nps(i, "Climbing - Fall", mountain="Sample Peak National Park") for i in ids}
    plan = decide_all(rows, {})
    assert plan.review == [] and groups(rows, plan.merges) == [list(ids)]
    assert sorted(plan.decided) == [(900000001, i) for i in ids if i != 900000001]


def test_r5_v4_the_rule_does_not_need_the_rows_to_be_exact_duplicates():
    # Same day, park and label, but R3 placed one row differently: still one accident, and the
    # distance pair between them does not go to review and hold the group back.
    rows = {
        900000001: _nps(900000001, NPS_LABEL),
        900000002: _nps(900000002, NPS_LABEL, latitude=40.01),
        900000003: _nps(900000003, NPS_LABEL, latitude=40.02, geocode_precision="unknown"),
    }
    assert exact_groups(list(rows.values())) == []
    plan = decide_all(rows, {})
    assert plan.review == [] and groups(rows, plan.merges) == [[900000001, 900000002, 900000003]]


@pytest.mark.parametrize("other", [
    {"description": "Hiking - Fall"},  # same activity, different cause
    {"description": "Climbing - Medical"},  # same cause, different activity
    {"mountain": "Other National Park"},
    {"date": date(2010, 7, 2)},
    {"date_precision": "month"},
    {"description": NPS_NARRATIVE},
    {"source": "AAC"},
])
def test_r5_v4_a_pair_differing_in_day_park_label_or_story_does_not_auto_merge(other):
    other = {"description": NPS_LABEL} | other
    a, b = _nps(900000001, NPS_LABEL), _nps(900000002, other.pop("description"), **other)
    assert nps_same_day_key(a) is not None
    assert nps_same_day_groups([a, b]) == []
    plan = decide_all({a.accident_id: a, b.accident_id: b}, {})
    assert plan.merges == []


def test_r5_v4_a_blank_label_or_park_never_matches():
    assert nps_same_day_key(_nps(900000001, None)) is None
    assert nps_same_day_key(_nps(900000001, NPS_LABEL, mountain=None, location=None)) is None
    assert nps_same_day_key(_nps(900000001, NPS_LABEL, mountain=None, location="Sample National Park")) == (
        date(2010, 7, 1), "sample national park", "hiking medical"
    )


def test_r5_v4_an_owner_distinct_still_outranks_the_same_day_rule():
    rows = {i: _nps(i, NPS_LABEL) for i in (900000001, 900000002, 900000003)}
    plan = decide_all(rows, {(900000001, 900000003): "distinct"})
    # The 1-2 auto merge stands; 1-3 stays apart, and 2-3 is never joined through the group.
    assert plan.merges == [(900000001, 900000002)]
    assert groups(rows, plan.merges) == [[900000001, 900000002]]


def test_an_exact_nps_group_of_three_sends_every_scored_pair_to_review():
    rows = {i: _nps(i, None) for i in (900000001, 900000002, 900000003)}
    plan = decide_all(rows, {})
    assert plan.merges == [] and sorted((lo, hi) for lo, hi, _, _ in plan.review) == [
        (900000001, 900000002), (900000001, 900000003)
    ]


def test_an_exact_nps_pair_with_a_narrative_still_auto_merges():
    rows = {i: _nps(i, NPS_NARRATIVE) for i in (900000001, 900000002)}
    plan = decide_all(rows, {})
    assert plan.decided == {(900000001, 900000002): ("merge", 1.0, "auto")} and plan.review == []
    assert plan.merges == [(900000001, 900000002)]


def test_an_owner_decision_outranks_the_nps_guard():
    rows = {i: _nps(i, NPS_LABEL) for i in (900000001, 900000002)}
    plan = decide_all(rows, {(900000001, 900000002): "merge"})
    assert plan.merges == [(900000001, 900000002)] and plan.review == []
    plan = decide_all(rows, {(900000001, 900000002): "distinct"})
    assert plan.merges == [] and plan.review == []


def test_a_fuzzy_merge_band_pair_with_a_label_only_nps_row_goes_to_review():
    # Same day, same exact point, same facts and place: the merge band, but the NPS side has no narrative.
    aac = _raw(accident_id=900000001, mountain="Fixture Peak", route=None, injury_severity="fatal",
               accident_type="medical", description="fixture text")
    for description, verdict in ((NPS_LABEL, "review"), (NPS_NARRATIVE, "merge")):
        nps = _nps(900000002, description, mountain="Fixture Peak", geocode_precision="exact")
        [(_, _, score)] = candidate_pairs([aac, nps])
        assert band(score) == "merge" and places_agree(aac, nps)
        assert decide(aac, nps, score, "distance") == verdict
        assert decide(nps, aac, score, "distance") == verdict


@pytest.fixture(scope="module")
def r5_pg():
    if not ADMIN_URL:
        pytest.skip("MIGRATIONS_TEST_ADMIN_URL not set")
    with migrated_db() as name:
        yield name


def _sql_text(value):
    return "NULL" if value is None else "'" + value.replace("'", "''") + "'"


def _words(n, word="fixtureword"):
    return " ".join([word] * n)


@requires_pg
@pytest.mark.parametrize(("source", "description"), [
    ("NPS", None), ("NPS", ""), ("NPS", NPS_LABEL), ("  nps_mortality ", NPS_LABEL), (" NPS\t", "Fixture"),
    ("NPS", _words(14)), ("NPS", _words(15)),
    ("NPS", "--- ;;; Hiking/Medical!!! (fall) ... "), ("NPS", ".".join("abcdefghijklmno")),
    ("NPS", _words(7, "naïve")), ("NPS", _words(8, "naïve")), ("NPS", "ÉTÉ Über café"),
    (None, NPS_LABEL), ("AAC", NPS_LABEL), ("nps avalanche", NPS_LABEL), ("Avalanche.org", None), ("caic", ""),
])
def test_the_sql_label_only_predicate_matches_nps_label_only(r5_pg, source, description):
    try:
        expected = nps_label_only(_raw(accident_id=900000001, source=source, description=description))
    except ValueError:
        expected = False  # source_family refuses it; the SQL keeps the row in the check
    sql = (f"SELECT {nps_label_only_sql('s', 'd')} "
           f"FROM (VALUES ({_sql_text(source)}::text, {_sql_text(description)}::text)) AS t(s, d)")
    assert fetch(r5_pg, sql) == [(expected,)]


# One date per group; every row is canonical (the column default). Decisions are r5-v3 unless
# a fifth field says otherwise; precision is NULL unless the sixth says 'day'.
_GATE_GROUPS = [
    ((900000001, 900000002), "NPS", NPS_LABEL, [(900000001, 900000002, "distinct", "owner")]),
    ((900000003, 900000004), "NPS", NPS_LABEL, [(900000003, 900000004, "merge", "owner")]),
    ((900000005, 900000006), "NPS", NPS_LABEL, [(900000005, 900000006, "distinct", "auto")]),
    ((900000007, 900000008), "NPS", NPS_LABEL, []),
    ((900000009, 900000010), "AAC", NPS_LABEL, [(900000009, 900000010, "distinct", "owner")]),
    ((900000011, 900000012, 900000013), "NPS", None,
     [(900000011, 900000012, "distinct", "owner"), (900000011, 900000013, "distinct", "owner")]),
    ((900000014, 900000015, 900000016), "NPS", None, [(900000014, 900000015, "distinct", "owner")]),
    ((900000017, 900000018), "NPS", NPS_LABEL, [(900000017, 900000018, "distinct", "owner")], "r5-v3", "day"),
    ((900000019, 900000020), "NPS", NPS_LABEL, [(900000019, 900000020, "distinct", "owner")], "r5-v4", "day"),
]


@requires_pg
def test_the_exact_duplicate_gate_excuses_only_owner_distinct_label_only_nps_groups(r5_pg):
    rows, decisions = [], []
    for n, (ids, source, description, decided, *extra) in enumerate(_GATE_GROUPS):
        version, precision = extra or ("r5-v3", None)
        rows += [f"({i}, '{source}', DATE '2010-07-01' + {n}, 40.0, -105.0, {_sql_text(description)}, "
                 f"{_sql_text(precision)})" for i in ids]
        decisions += [f"({lo}, {hi}, 1.0, '{d}', '{by}', '{version}')" for lo, hi, d, by in decided]
    run_sql(r5_pg, (
        "INSERT INTO accidents (accident_id, source, date, latitude, longitude, description, date_precision) VALUES "
        + ", ".join(rows) + "; "
        "INSERT INTO internal.duplicate_decisions (low_id, high_id, score, decision, decided_by, rule_version) VALUES "
        + ", ".join(decisions) + ";"
    ))
    # Counted: an owner merge left unapplied, an auto distinct, no decision, a non-NPS group, a
    # three with one member lacking an owner distinct, and (r5-v4) a same-day pair kept apart only
    # by the r5-v3 review default. Excused: the owner-distinct pair and three with no day
    # precision, and a same-day pair the owner kept distinct under r5-v4.
    assert fetch(r5_pg, R5_EXACT_DUPLICATES_SQL) == [(6,)]


SAME_DAY_SEED = """
INSERT INTO accidents (accident_id, source, date, latitude, longitude, accident_type, injury_severity, mountain,
                       description, date_precision, geocode_precision, activity) VALUES
  (900000001, 'NPS', '2015-08-22', 43.79, -110.68, 'fall', 'fatal', 'Sample National Park', 'Climbing - Fall', 'day', 'unknown', 'rock_climbing'),
  (900000002, 'NPS', '2015-08-22', 43.79, -110.68, 'fall', 'fatal', 'Sample National Park', 'Climbing - Fall', 'day', 'unknown', 'rock_climbing'),
  (900000003, 'NPS', '2015-08-22', 43.79, -110.68, 'fall', 'fatal', 'Sample National Park', 'Climbing - Fall', 'day', 'unknown', 'rock_climbing'),
  (900000004, 'NPS', '2016-01-02', 43.79, -110.68, 'fall', 'fatal', 'Sample National Park', 'Climbing - Fall', 'day', 'unknown', 'rock_climbing');
INSERT INTO internal.duplicate_decisions (low_id, high_id, score, decision, decided_by, rule_version) VALUES
  (900000001, 900000002, 1.0, 'distinct', 'owner', 'r5-v3'), (900000001, 900000003, 1.0, 'distinct', 'owner', 'r5-v3');
INSERT INTO source_ingest_log (run_id, source, status) VALUES
  (gen_random_uuid(), 'repair:r3', 'ok'), (gen_random_uuid(), 'repair:r4', 'ok');
"""


@requires_pg
def test_r5_same_day_export_lists_r5_v3_owner_distincts_and_their_flip_merges_the_group(tmp_path, monkeypatch):
    monkeypatch.setattr(review, "REVIEW_DIR", tmp_path)
    out = tmp_path / "same_day.csv"
    ids = (900000001, 900000002, 900000003)

    async def scenario(url: str) -> None:
        engine = create_async_engine(url)
        try:
            async with engine.begin() as conn:
                # The owner decisions outrank the rule, so nothing merges yet.
                assert (await dedupe.run_r5(conn, _args()))["groups"] == 0
                summary = await dedupe.run_r5_same_day_export(conn, _args(out=str(out)))
                assert summary["pairs"] == 2 and summary["group_sizes"] == {3: 1}
            _fill(out, {(str(ids[0]), str(i)): "merge" for i in ids[1:]})
            async with engine.begin() as conn:
                with pytest.raises(ValueError, match="already decided differently"):
                    await dedupe.run_r5_import(conn, _args(review_file=str(out)))
                await dedupe.run_r5_import(conn, _args(review_file=str(out), overwrite=True, apply=True))
                await dedupe.run_r5(conn, _args(apply=True))
                got = await _all(conn, GROUPS_SQL)
            assert got == [(i, ids[0], i == ids[0]) for i in ids] + [(900000004, None, True)]
            async with engine.begin() as conn:
                again = await dedupe.run_r5_same_day_export(conn, _args(out=str(out), overwrite=True))
            assert again["pairs"] == 0
        finally:
            await engine.dispose()

    with migrated_db(seed_sql=SAME_DAY_SEED) as name:
        asyncio.run(scenario(sa_url(name)))


@requires_pg
def test_r5_import_rerecords_a_kept_same_day_distinct_under_r5_v4(tmp_path, monkeypatch):
    monkeypatch.setattr(review, "REVIEW_DIR", tmp_path)
    out = tmp_path / "same_day.csv"
    ids = (900000001, 900000002, 900000003)

    async def scenario(url: str) -> None:
        engine = create_async_engine(url)
        try:
            async with engine.begin() as conn:
                await dedupe.run_r5_same_day_export(conn, _args(out=str(out)))
            _fill(out, {(str(ids[0]), str(ids[1])): "merge", (str(ids[0]), str(ids[2])): "distinct"})
            async with engine.begin() as conn:
                summary = await dedupe.run_r5_import(conn, _args(review_file=str(out), overwrite=True, apply=True))
                assert summary["overwritten"] == [f"{ids[0]}-{ids[1]}: distinct->merge"]
                assert summary["reconfirmed"] == [f"{ids[0]}-{ids[2]}: distinct"]
                versions = await _all(conn, "SELECT low_id, high_id, decision, rule_version FROM "
                                            "internal.duplicate_decisions ORDER BY low_id, high_id")
                assert versions == [(ids[0], ids[1], "merge", "r5-v4"), (ids[0], ids[2], "distinct", "r5-v4")]
                again = await dedupe.run_r5_import(conn, _args(review_file=str(out), overwrite=True, apply=True))
                assert again["imported"] == 0 and again["reconfirmed"] == []
                assert (await dedupe.run_r5_same_day_export(conn, _args(out=str(out), overwrite=True)))["pairs"] == 0
        finally:
            await engine.dispose()

    with migrated_db(seed_sql=SAME_DAY_SEED) as name:
        asyncio.run(scenario(sa_url(name)))
