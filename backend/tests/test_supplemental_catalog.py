import csv
from pathlib import Path

import pytest

from app.pipelines import supplemental_catalog as sc

REPO = Path(__file__).resolve().parents[2]
COMMITTED = REPO / "data" / "manual" / "supplemental_routes.csv"


def _row(**kw):
    base = {"route_id": "8000000001", "supp_id": "sr001", "route_name": "Fixture Ridge", "aliases": "Fixture Ridge route; FR", "area_id": "8100000001",
            "area_name": "Fixture Peak", "state_code": "AK", "lat": "63.0692", "lon": "-151.0064", "coord_of": "summit",
            "type_group": "alpine", "grade": "Alaska Grade 2", "source_url": "https://en.wikipedia.org/wiki/Denali",
            "researched_on": "2026-12-21", "status": "active", "check": "no", "review_version": "2026-12-21", "note": ""}
    return base | kw


def test_parses_a_good_row():
    [r] = sc.parse_rows([_row()])
    assert (r.route_id, r.area_id, r.state_code, r.type_group, r.check) == (8000000001, 8100000001, "AK", "alpine", False)
    assert r.aliases == ("FR", "Fixture Ridge route")


@pytest.mark.parametrize("bad, message", [
    ({"route_id": "900000001"}, "route_id"),
    ({"area_id": "7999999999"}, "area_id"),
    ({"state_code": "AB"}, "not a US state"),
    ({"lat": "51.17", "lon": "-115.55"}, "outside the US"),
    ({"type_group": "snow"}, "type_group"),
    ({"source_url": "http://en.wikipedia.org/wiki/Denali"}, "source_url"),
    ({"source_url": "https://www.mountainproject.example/route/1/x"}, "source_url"),
    ({"source_url": "https://openbeta.io/climbs/x"}, "source_url"),
    ({"note": "see mountain project for beta"}, "Mountain Project"),
    ({"status": "deleted"}, "status"),
    ({"check": "maybe"}, "check"),
    ({"route_name": ""}, "required"),
])
def test_rejects_bad_rows(bad, message):
    with pytest.raises(ValueError, match=message):
        sc.parse_rows([_row(**bad)])


def test_rejects_duplicates_and_inconsistent_areas():
    with pytest.raises(ValueError, match="duplicate route_id"):
        sc.parse_rows([_row(), _row(supp_id="sr002")])
    with pytest.raises(ValueError, match="differing"):
        sc.parse_rows([_row(), _row(route_id="8000000002", supp_id="sr002", lat="63.1")])
    with pytest.raises(ValueError, match="also used as an area_id"):
        sc.parse_rows([_row(), _row(route_id="8100000001", supp_id="sr002", area_id="8100000009")])


def test_check_rows_load_only_when_asked():
    rows = sc.parse_rows([_row(), _row(route_id="8000000002", supp_id="sr002", check="yes")])
    assert [r.supp_id for r in sc.selected(rows, False)] == ["sr001"]
    assert len(sc.selected(rows, True)) == 2


def test_area_rows_hang_under_the_state_root_with_their_own_point():
    rows = sc.parse_rows([_row(), _row(route_id="8000000002", supp_id="sr002", route_name="Other Line")])
    [area] = sc.area_rows(rows, {"AK": 900000100})
    assert area["parent_id"] == 900000100 and area["path"] == "900000100.8100000001"
    assert area["point_key"] == "63.06920:-151.00640"
    with pytest.raises(ValueError, match="no state root"):
        sc.area_rows(rows, {"CO": 900000120})


def test_withdrawn_route_stays_but_is_unscorable():
    [r] = sc.route_rows(sc.parse_rows([_row(status="withdrawn")]))
    assert (r["scorable"], r["reason"]) == (False, "withdrawn")
    [a] = sc.route_rows(sc.parse_rows([_row()]))
    assert (a["scorable"], a["reason"]) == (True, None) and a["sha"] != r["sha"]


def test_diff_is_idempotent_and_never_deletes():
    rows = sc.parse_rows([_row()])
    areas, routes = sc.area_rows(rows, {"AK": 900000100}), sc.route_rows(rows)
    first = sc.diff(areas, routes, {}, {})
    assert first["routes"] == {"new": 1} and first["areas"] == {"new": 1}
    stored_a = {int(str(a["area_id"])): str(a["sha"]) for a in areas}
    stored_r = {int(str(r["route_id"])): str(r["sha"]) for r in routes}
    again = sc.diff(areas, routes, stored_a, stored_r)
    assert again["routes"] == {"unchanged": 1} and again["areas"] == {"unchanged": 1}
    assert sc.diff(areas, routes, stored_a, stored_r | {8000000099: "x"})["stored_not_in_file"] == 1


def test_committed_file_is_valid_and_holds_no_mp_ids():
    rows = sc.read_file(COMMITTED)
    assert rows and all((r.route_id is None or r.route_id >= sc.SUPPLEMENTAL_ID_FLOOR) and r.area_id >= sc.SUPPLEMENTAL_ID_FLOOR
                        for r in rows)
    with COMMITTED.open(newline="", encoding="utf-8") as fh:
        assert tuple(csv.DictReader(fh).fieldnames or ()) == sc.COLUMNS


def test_cli_steps_are_plan_and_apply_only(monkeypatch):
    monkeypatch.setattr("sys.argv", ["x", "delete", "--file", "f.csv"])
    with pytest.raises(SystemExit):
        sc.cli()


def test_one_id_floor_everywhere():
    from app.pipelines import mp_catalog

    text = (REPO / "backend" / "alembic" / "versions" / "0010s_supplemental_catalog.py").read_text()
    assert f"FLOOR = {sc.SUPPLEMENTAL_ID_FLOOR:_}" in text
    assert str(sc.SUPPLEMENTAL_ID_FLOOR) in str(mp_catalog.STORED_SCORABLE_SQL)
