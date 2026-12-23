import csv
from contextlib import contextmanager

import pytest

from app.data.repair import d3_apply
from app.data.repair import held_links_v2 as v2
from tests.pgtest import fetch, migrated_db, requires_pg, run_on_conn, run_sql
from tests.test_held_links import HELD_SETUP
from tests.test_legacy_links import SEED, _ns, _prepare

pytestmark = requires_pg

REV = "0010s_supplemental_catalog"
SUPP = """
INSERT INTO supplemental_areas (area_id, name, state_code, lat, lon, coord_of, source_url, review_version, facts_sha256)
VALUES (8100000001, 'Fixture Added Crag', 'CO', 40.1, -105.3, 'crag', 'https://example.org/a', 'r1', 'h');
INSERT INTO supplemental_routes (route_id, supp_id, name, area_id, type_group, grade, source_url, researched_on, status,
  review_version, facts_sha256)
VALUES (8000000001, 'sr001', 'Fixture Added Line', 8100000001, 'trad', NULL, 'https://example.org/r', '2026-12-21',
  'active', 'r1', 'h');
INSERT INTO canonical_areas (area_id, parent_id, path, depth, tree_status, state_code, lat, lon, coord_precision,
  coord_source_id, point_key, catalog_version)
SELECT 8100000001, area_id, CAST(area_id::text || '.8100000001' AS ltree), 2, 'us', 'CO', 40.1, -105.3, 'own',
  8100000001, '40.10000:-105.30000', 'cat-supp-v1' FROM canonical_areas WHERE area_id = 900000100;
INSERT INTO canonical_routes (route_id, area_id, type_group, is_boulder, disciplines, type_rule_version, scorable,
  unscorable_reason, facts_sha256, catalog_version)
VALUES (8000000001, 8100000001, 'trad', false, '{trad}', 'rt-supp-v1', true, NULL, 'h', 'cat-supp-v1');
"""
HELD_COLS = ["accident_id", "proposal", "confidence", "route_id", "area_id", "owner_decision", "held_version"]
KEPT_COLS = ["accident_id", "proposal", "route_id", "route_name", "old_link_id", "held_version"]


@contextmanager
def _world():
    with migrated_db(REV, seed_sql=SEED) as name:
        _prepare(name)
        run_sql(name, HELD_SETUP)
        run_sql(name, SUPP)
        yield name


def _csv(path, cols, rows):
    with path.open("w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=cols)
        w.writeheader()
        for r in rows:
            w.writerow({"held_version": "d3-held-v2"} | r)
    return str(path)


def _held(aid, proposal="link", confidence="high", route_id="", area_id="", decision=""):
    return {"accident_id": aid, "proposal": proposal, "confidence": confidence, "route_id": route_id,
            "area_id": area_id, "owner_decision": decision}


def _files(tmp_path, held, kept=()):
    return {"review_file": _csv(tmp_path / "held.csv", HELD_COLS, held),
            "kept_file": _csv(tmp_path / "kept.csv", KEPT_COLS, kept)}


KEPT_TO_ADDED = [{"accident_id": 1, "proposal": "link", "route_id": 8000000001, "route_name": "Fixture Added Line",
                  "old_link_id": 900000011}]


def _links(name):
    return fetch(name, "SELECT accident_id, route_id, area_id, method, r10_version FROM accident_legacy_links WHERE method = 'owner' "
                       "ORDER BY accident_id")


@pytest.fixture
def kept_answer(monkeypatch):
    monkeypatch.setattr(v2, "OWNER_KEPT_ANSWERS", {1: ("pass", "Fixture Added Line")})


def test_links_apply_clear_then_link_and_rerun_is_a_no_op(tmp_path, kept_answer):
    held = [_held(2, route_id="900000012"), _held(6, "leave_unlinked", area_id="900000110"),
            _held(3, "link", "low", route_id="900000011")]
    files = _files(tmp_path, held, KEPT_TO_ADDED)
    with _world() as name:
        first = run_on_conn(name, lambda c: d3_apply.run_d3_links(c, _ns(apply=True, mp_only=False, **files)))
        assert (first["applied"], first["legacy_links_written"], first["legacy_links_unchanged"]) == (1, 3, 0)
        assert _links(name) == [(1, 8000000001, None, "owner", "d3-kept-v1"),
                                (2, 900000012, None, "owner", "d3-held-v2"),
                                (6, None, 900000110, "owner", "d3-held-v2")]
        assert fetch(name, "SELECT mp_route_id FROM accidents WHERE accident_id = 1") == [(None,)]
        assert fetch(name, "SELECT old_value, new_value, rule_version FROM internal.accident_revisions "
                           "WHERE accident_id = 1 AND rule_version = 'd3-kept-v1'") == [("900000011", None, "d3-kept-v1")]
        assert fetch(name, "SELECT route_id FROM accident_route_links WHERE accident_id IN (1, 2) ORDER BY accident_id") == [
            (8000000001,), (900000012,)]
        before = fetch(name, "SELECT accident_id, run_id, updated_at FROM accident_legacy_links ORDER BY 1")
        again = run_on_conn(name, lambda c: d3_apply.run_d3_links(c, _ns(apply=True, mp_only=False, **files)))
        assert (again["applied"], again["already_recorded"]) == (0, 1)
        assert (again["legacy_links_written"], again["legacy_links_unchanged"]) == (0, 3)
        assert fetch(name, "SELECT accident_id, run_id, updated_at FROM accident_legacy_links ORDER BY 1") == before


def test_no_link_removes_only_a_d3_link(tmp_path, kept_answer):
    with _world() as name:
        run_on_conn(name, lambda c: d3_apply.run_d3_links(c, _ns(apply=True, mp_only=False, **_files(
            tmp_path, [_held(2, route_id="900000012")], KEPT_TO_ADDED))))
        out = run_on_conn(name, lambda c: d3_apply.run_d3_links(c, _ns(apply=True, mp_only=False, **_files(
            tmp_path, [_held(2, route_id="900000012", decision="no_link")], KEPT_TO_ADDED))))
        assert out["legacy_links_removed"] == 1
        assert [r[0] for r in _links(name)] == [1]


@pytest.mark.parametrize("held, message", [
    ([_held(1, route_id="900000012")], "no longer held"),
    ([_held(2, route_id="900000999")], "not in canonical_routes"),
    ([_held(6, "leave_unlinked", area_id="900000999")], "not in canonical_areas"),
])
def test_links_refuse_stale_rows_and_missing_targets(tmp_path, kept_answer, held, message):
    with _world() as name:
        with pytest.raises(ValueError, match=message):
            run_on_conn(name, lambda c: d3_apply.run_d3_links(c, _ns(apply=True, mp_only=False,
                                                                       **_files(tmp_path, held, KEPT_TO_ADDED))))
        assert _links(name) == []


def test_links_refuse_to_replace_a_non_d3_link(tmp_path, kept_answer):
    with _world() as name:
        run_sql(name, "INSERT INTO accident_legacy_links (accident_id, route_id, method, r10_version) "
                      "VALUES (2, 900000011, 'owner', 'r10-v1')")
        with pytest.raises(ValueError, match="non-D3 legacy link"):
            run_on_conn(name, lambda c: d3_apply.run_d3_links(c, _ns(apply=True, mp_only=False, **_files(
                tmp_path, [_held(2, route_id="900000012")], KEPT_TO_ADDED))))
        assert _links(name) == [(2, 900000011, None, "owner", "r10-v1")]


@pytest.mark.parametrize("setup", [
    "UPDATE accidents SET mp_route_id = 900000012 WHERE accident_id = 1",
    # Cleared by someone else: no D3 link to the added route, so it is not this step's own clear.
    "UPDATE accidents SET mp_route_id = NULL WHERE accident_id = 1",
])
def test_links_refuse_a_kept_link_that_moved(tmp_path, kept_answer, setup):
    with _world() as name:
        run_sql(name, setup)
        files = _files(tmp_path, [], KEPT_TO_ADDED)
        dry = run_on_conn(name, lambda c: d3_apply.run_d3_links(c, _ns(apply=False, mp_only=False, **files)))
        assert dry["report"]["quarantined"] == {"kept_link_moved": 1}
        with pytest.raises(ValueError, match="kept links changed"):
            run_on_conn(name, lambda c: d3_apply.run_d3_links(c, _ns(apply=True, mp_only=False, **files)))


BACKFILL_COLS = ["accident_id", "place_text", "proposed_state", "country", "confidence", "owner_decision", "owner_state"]


def _backfill(tmp_path, rows):
    path = tmp_path / "states.csv"
    with path.open("w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=BACKFILL_COLS)
        w.writeheader()
        w.writerows({"place_text": "", "owner_state": "", "owner_decision": "agree", "confidence": "sure"} | r
                    for r in rows)
    return str(path)


def test_states_fill_blanks_audited_and_rerun_changes_nothing(tmp_path):
    f = _backfill(tmp_path, [{"accident_id": 6, "proposed_state": "Alberta", "country": "Canada"},
                             {"accident_id": 3, "proposed_state": "Utah", "country": "US"},
                             {"accident_id": 2, "proposed_state": "Colorado", "country": "US"}])
    with _world() as name:
        out = run_on_conn(name, lambda c: d3_apply.run_d3_states(c, _ns(apply=True, review_file=f,
                                                                        accept_unreviewed_sure=False)))
        assert (out["applied"], out["already_set"], out["by_region"]) == (2, 1, {"foreign": 1, "us": 2})
        assert fetch(name, "SELECT accident_id, state FROM accidents WHERE accident_id IN (2, 3, 6) ORDER BY 1") == [
            (2, "Colorado"), (3, "Utah"), (6, "Alberta")]
        assert fetch(name, "SELECT count(*) FROM internal.accident_revisions WHERE rule_version = 'd3-state-v1'") == [(2,)]
        again = run_on_conn(name, lambda c: d3_apply.run_d3_states(c, _ns(apply=True, review_file=f,
                                                                          accept_unreviewed_sure=False)))
        assert (again["proposed_total"], again["already_set"]) == (0, 3)


def test_states_refuse_to_replace_another_state(tmp_path):
    f = _backfill(tmp_path, [{"accident_id": 2, "proposed_state": "Utah", "country": "US"}])
    with _world() as name:
        dry = run_on_conn(name, lambda c: d3_apply.run_d3_states(c, _ns(apply=False, review_file=f,
                                                                        accept_unreviewed_sure=False)))
        assert dry["report"]["quarantined"] == {"has_other_state": 1}
        with pytest.raises(ValueError, match="another state"):
            run_on_conn(name, lambda c: d3_apply.run_d3_states(c, _ns(apply=True, review_file=f,
                                                                     accept_unreviewed_sure=False)))
        assert fetch(name, "SELECT state FROM accidents WHERE accident_id = 2") == [("Colorado",)]


def test_state_fix_replaces_only_the_reviewed_state_audited_and_reversible(tmp_path):
    f = tmp_path / "fixes.csv"
    f.write_text("accident_id,old_state,new_state,place_text,evidence,decided_by\n"
                 "2,Colorado,Utah,Fixture Canyon,place is in Utah,owner 2026-12-22\n", encoding="utf-8")
    with _world() as name:
        out = run_on_conn(name, lambda c: d3_apply.run_d3_state_fix(c, _ns(apply=True, review_file=str(f))))
        assert out["applied"] == 1
        assert fetch(name, "SELECT state FROM accidents WHERE accident_id = 2") == [("Utah",)]
        assert fetch(name, "SELECT old_value, new_value, method FROM internal.accident_revisions "
                           "WHERE rule_version = 'd3-state-fix-v1'") == [("Colorado", "Utah", "agent_correction")]
        again = run_on_conn(name, lambda c: d3_apply.run_d3_state_fix(c, _ns(apply=True, review_file=str(f))))
        assert (again["proposed_total"], again["already_set"]) == (0, 1)


def test_state_fix_refuses_a_state_that_moved_since_review(tmp_path):
    f = tmp_path / "fixes.csv"
    f.write_text("accident_id,old_state,new_state,place_text,evidence,decided_by\n"
                 "2,Wyoming,Utah,Fixture Canyon,place is in Utah,owner 2026-12-22\n", encoding="utf-8")
    with _world() as name:
        dry = run_on_conn(name, lambda c: d3_apply.run_d3_state_fix(c, _ns(apply=False, review_file=str(f))))
        assert dry["report"]["quarantined"] == {"state_changed_since_review": 1}
        with pytest.raises(ValueError, match="reviewed old_state"):
            run_on_conn(name, lambda c: d3_apply.run_d3_state_fix(c, _ns(apply=True, review_file=str(f))))
        assert fetch(name, "SELECT state FROM accidents WHERE accident_id = 2") == [("Colorado",)]
