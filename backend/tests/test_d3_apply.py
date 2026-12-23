import argparse

import pytest

from app.data.repair import d3_apply
from app.data.repair.__main__ import STEPS, build_parser
from app.data.repair.d3_apply import HeldLink, KeptChange, held_decisions, kept_decisions
from app.data.repair.framework import REPAIRABLE_FIELDS


def _held(aid, proposal="link", confidence="high", route_id="900000001", area_id="900000100", decision=""):
    return {"accident_id": str(aid), "proposal": proposal, "confidence": confidence, "route_id": route_id,
            "area_id": area_id, "owner_decision": decision, "held_version": "d3-held-v2"}


def test_held_rows_apply_confident_links_and_owner_decisions_only():
    links, no_link, counts = held_decisions([
        _held(1),
        _held(2, route_id="8000000005"),
        _held(3, confidence="low"),
        _held(4, confidence="low", decision="link"),
        _held(5, proposal="leave_unlinked", route_id=""),
        _held(6, proposal="add_route", route_id=""),
        _held(7, proposal="deferred_foreign", route_id=""),
        _held(8, decision="no_link"),
        _held(9, decision="skip"),
    ])
    assert links == [HeldLink(1, 900000001, None), HeldLink(2, 8000000005, None), HeldLink(4, 900000001, None),
                     HeldLink(5, None, 900000100)]
    assert no_link == [8]
    assert counts["left_held_link_low"] == 1 and counts["left_held_add_route_high"] == 1
    assert counts["left_held_deferred_foreign_high"] == 1 and counts["owner_skip"] == 1
    assert counts["link_supplemental"] == 1 and counts["link_mp"] == 2 and counts["area_only"] == 1


def test_held_link_decision_on_a_row_with_no_route_is_refused():
    with pytest.raises(ValueError, match="names no route"):
        held_decisions([_held(1, proposal="add_route", route_id="", decision="link")])
    with pytest.raises(ValueError, match="not in link/no_link/skip"):
        held_decisions([_held(1, decision="yes")])


def _kept(aid, name, route_id="900000002", old="900000001", proposal="link"):
    return {"accident_id": str(aid), "proposal": proposal, "route_id": route_id, "route_name": name,
            "old_link_id": old, "held_version": "d3-held-v2"}


def test_kept_answers_apply_the_named_pick_and_keep_the_rest():
    rows = [_kept(1, "Prow, The"), _kept(2, "Regular Route"), _kept(3, "South Side", route_id="8000000012")]
    changes, counts = kept_decisions(rows, {1: ("pass", "Prow, The"), 2: ("keep", None), 3: ("pass", "South Side")})
    assert changes == [KeptChange(1, 900000001, 900000002), KeptChange(3, 900000001, 8000000012)]
    assert counts == {"pass_mp": 1, "keep": 1, "pass_supplemental": 1}


def test_kept_answer_refuses_a_rerun_that_picks_another_route():
    with pytest.raises(ValueError, match="not the 'Prow, The'"):
        kept_decisions([_kept(1, "The Prow")], {1: ("pass", "Prow, The")})
    with pytest.raises(ValueError, match="no row in the kept file"):
        kept_decisions([], {1: ("pass", "Prow, The")})


def test_owner_kept_answers_cover_the_32_cards():
    from app.data.repair.held_links_v2 import OWNER_KEPT_ANSWERS

    assert len(OWNER_KEPT_ANSWERS) == 32
    assert {a for a, (ans, _) in OWNER_KEPT_ANSWERS.items() if ans == "keep"} == {2777, 2783, 3220, 4574}
    assert OWNER_KEPT_ANSWERS[2396] == OWNER_KEPT_ANSWERS[3747]


def test_read_refuses_another_rule_version(tmp_path):
    f = tmp_path / "x.csv"
    f.write_text("accident_id,held_version\n1,d3-held-v1\n")
    with pytest.raises(ValueError, match="is not d3-held-v2"):
        d3_apply._read(f)


def test_steps_are_registered_and_state_is_repairable():
    assert {"d3-states", "d3-links"} <= set(STEPS)
    args = build_parser().parse_args(["d3-links", "--review-file", "a.csv", "--kept-file", "b.csv"])
    assert isinstance(args, argparse.Namespace) and args.kept_file == "b.csv" and not args.apply
    assert "state" in REPAIRABLE_FIELDS


def test_r10_counts_a_d3_link_as_decided():
    from app.data.repair.legacy_links import Holds

    h = Holds(frozenset({1}), frozenset({2}), {}, {}, frozenset({3}))
    assert h.decided == {1, 2, 3}
    assert Holds(frozenset(), frozenset(), {}, {}).decided == frozenset()


def test_area_only_supplemental_rows_load_an_area_and_no_route():
    from app.pipelines.supplemental_catalog import parse_rows, route_rows

    base = {"supp_id": "sa1", "aliases": "", "area_id": "8100000001", "area_name": "Toto", "state_code": "AK",
            "lat": "61.8", "lon": "-149.2", "coord_of": "valley", "type_group": "trad", "grade": "",
            "source_url": "https://example.org/a", "researched_on": "2026-12-21", "status": "active", "check": "no",
            "review_version": "2026-12-21", "note": ""}
    rows = parse_rows([base | {"route_id": "", "route_name": ""},
                       base | {"supp_id": "sr2", "route_id": "8000000002", "route_name": "Line"}])
    assert [r.route_id for r in rows] == [None, 8000000002]
    assert [r["route_id"] for r in route_rows(rows)] == [8000000002]
    with pytest.raises(ValueError, match="route_name"):
        parse_rows([base | {"route_id": "8000000003", "route_name": ""}])


FIX_HEADER = "accident_id,old_state,new_state,place_text,evidence,decided_by\n"


def _fixes(tmp_path, body):
    path = tmp_path / "fixes.csv"
    path.write_text(FIX_HEADER + body, encoding="utf-8")
    return path


def test_state_fix_reads_owner_ruled_corrections(tmp_path):
    rows = d3_apply.read_state_fixes(_fixes(tmp_path, "7,Pennsylvania,New Jersey,Fixture Peak,place in NJ,owner 2026-12-22\n"))
    assert rows == [d3_apply.StateFix(7, "Pennsylvania", "New Jersey")]
    assert "d3-state-fix" in STEPS


@pytest.mark.parametrize("body, message", [
    ("7,,New Jersey,p,e,o\n", "old_state is blank"),
    ("7,Pennsylvania,Pennsylvania,p,e,o\n", "equals old_state"),
    ("7,Pennsylvania,Atlantis,p,e,o\n", "not a US state"),
    ("7,Pennsylvania,New Jersey,p,,o\n", "evidence and decided_by"),
    ("7,Pennsylvania,New Jersey,p,e,o\n7,Ohio,Utah,p,e,o\n", "duplicate"),
])
def test_state_fix_rejects_bad_rows(tmp_path, body, message):
    with pytest.raises(ValueError, match=message):
        d3_apply.read_state_fixes(_fixes(tmp_path, body))
