import argparse
import asyncio
import csv
import json
from dataclasses import replace

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from app.data.repair import geocode, review
from app.data.repair.__main__ import STEPS
from app.data.repair.framework import LOCATION
from app.data.repair.geocode import (
    DENALI_GNIS_ID,
    KEEP,
    TRUSTED_POINT_PRECISIONS,
    GeoFix,
    MP_CRAG_EXEMPT_KM,
    GeoRow,
    MpArea,
    MpAreaIndex,
    SummitIndex,
    alaska_point_misplaced,
    changes_for,
    clean_mp_name,
    classify_state,
    cluster_summary,
    find_fallback_points,
    foreign_state,
    geocode_fix,
    mp_area_index_from_rows,
    require_crag_areas,
    owner_review_changes,
    plot_stratum,
    rejection_changes,
    review_candidates,
    snapshot_fixes,
    split_fallback_points,
    subtree_route_counts,
    run_r3,
    run_r3_ambiguous_export,
    run_r3_ambiguous_import,
    run_r3_clusters,
    run_r3_plot_export,
    run_r3_plot_import,
    run_r3a_export,
    run_r3a_import,
    with_reviewed_states,
)
from app.pipelines.geo import haversine_km
from app.pipelines.gnis import Summit
from tests.pgtest import migrated_db, requires_pg, sa_url

RAINIER = Summit(10, "Mount Rainier", "rainier", "WA", 46.853, -121.760)
# GNIS lists the Alaska summit under its official name; "Denali" reaches it only through the
# reviewed alias keyed by this feature id (Task 6 ruling).
MCKINLEY = Summit(DENALI_GNIS_ID, "Mount McKinley", "mckinley", "AK", 63.069, -151.007)
MCKINLEY_PEAK = Summit(1423626, "McKinley Peak", "mckinley", "AK", 61.0, -147.0)
BALDY_CO = Summit(12, "Bald Mountain", "bald", "CO", 39.4, -105.9)
BALDY_OR = Summit(13, "Bald Mountain", "bald", "OR", 44.6, -122.1)
INDEX = SummitIndex([RAINIER, MCKINLEY, BALDY_CO, BALDY_OR])
NO_MP = MpAreaIndex([])


def row(i=1, family="aac", mountain=None, state=None, lat=None, lon=None, mp=None):
    return GeoRow(i, family, mountain, state, lat, lon, mp)


def test_r3a_moves_a_city_centroid_to_its_summit():
    fix = geocode_fix(row(mountain="Mt. Rainier", state="WA", lat=47.6, lon=-122.2), INDEX, set())
    assert (fix.location, fix.precision, fix.method, fix.country) == ((46.853, -121.760), "area", "gnis_summit", "US")


def test_mckinley_resolves_to_the_alaska_summit_by_name():
    fix = geocode_fix(row(mountain="Mount McKinley", lat=37.8, lon=-122.0), INDEX, set())
    assert fix.location == (63.069, -151.007)


def test_denali_reaches_the_summit_through_the_gnis_id_alias():
    fix = geocode_fix(row(mountain="Denali", lat=37.8, lon=-122.0), INDEX, set())
    assert (fix.location, fix.method) == ((63.069, -151.007), "gnis_summit")


def test_the_alias_needs_its_gnis_feature_loaded():
    other = SummitIndex([RAINIER, Summit(99, "Mount McKinley", "mckinley", "AK", 63.069, -151.007)])
    fix = geocode_fix(row(mountain="Denali", lat=37.8, lon=-122.0), other, set())
    assert (fix.location, fix.method) == (KEEP, geocode.NO_STATE_UNVERIFIED)


def test_a_name_with_two_summits_in_its_state_is_ambiguous_and_never_moved():
    index = SummitIndex([MCKINLEY, MCKINLEY_PEAK])
    far = geocode_fix(row(mountain="Mount McKinley", state="AK", lat=61.2, lon=-149.9), index, set())
    assert (far.location, far.precision, far.method, far.country) == (KEEP, "unknown", "gnis_ambiguous", "US")
    near = geocode_fix(row(mountain="Mount McKinley", state="AK", lat=63.1, lon=-151.0), index, set())
    assert (near.location, near.precision, near.method) == (KEEP, "area", "source_geocode")
    # The alias names one feature, so "Denali" stays unique where "McKinley" is not.
    denali = geocode_fix(row(mountain="Denali", state="AK", lat=61.2, lon=-149.9), index, set())
    assert (denali.location, denali.method) == ((63.069, -151.007), "gnis_summit")


def test_r3a_leaves_a_close_row_to_r3():
    fix = geocode_fix(row(mountain="Mount Rainier", state="WA", lat=46.85, lon=-121.75), INDEX, set())
    assert (fix.location, fix.precision, fix.method) == (KEEP, "area", "source_geocode")


def test_ambiguous_name_far_from_all_candidates_is_nulled():
    # Spec R3a nulls this case explicitly; it is the one non-foreign null.
    fix = geocode_fix(row(mountain="Bald Mountain", lat=34.0, lon=-118.2), INDEX, set())
    assert (fix.location, fix.precision, fix.method, fix.country) == (None, "unknown", "gnis_ambiguous", None)


def test_a_summit_unique_in_one_other_state_is_reviewed_not_moved():
    # I2: the state or the point is wrong and nothing says which, even with one candidate.
    ca = row(mountain="Mount McKinley", state="CA", lat=37.8, lon=-122.0)
    fix = geocode_fix(ca, INDEX, set())
    assert (fix.location, fix.precision, fix.method, fix.country) == (KEEP, "unknown", "gnis_state_unmatched", "US")
    assert [s.gnis_id for s in review_candidates(ca, INDEX)] == [DENALI_GNIS_ID]


def test_state_fallback_never_uses_a_non_unique_national_match():
    # The named summit exists, just not in the stated state: never trusted at this point.
    fix = geocode_fix(row(mountain="Bald Mountain", state="WA", lat=47.0, lon=-120.0), INDEX, set())
    assert (fix.location, fix.precision, fix.method, fix.country) == (KEEP, "unknown", "gnis_state_unmatched", "US")


def test_a_summit_only_in_other_states_is_untrusted_and_reviewed():
    index = SummitIndex([MCKINLEY, MCKINLEY_PEAK, Summit(30, "McKinley Peak", "mckinley", "WA", 47.0, -121.0)])
    ca = row(mountain="Mount McKinley", state="CA", lat=37.8, lon=-122.0)
    fix = geocode_fix(ca, index, set())
    assert (fix.location, fix.precision, fix.method) == (KEEP, "unknown", "gnis_state_unmatched")
    assert [s.gnis_id for s in review_candidates(ca, index)] == [30, DENALI_GNIS_ID, 1423626]
    # A point already on one of them is settled by its position.
    near = geocode_fix(row(mountain="Mount McKinley", state="CA", lat=47.01, lon=-121.0), index, set())
    assert (near.precision, near.method) == ("area", "source_geocode")


def test_ambiguous_name_near_one_candidate_is_kept():
    fix = geocode_fix(row(mountain="Bald Mountain", lat=39.41, lon=-105.9), INDEX, set())
    assert fix.location is KEEP


def test_source_measured_points_are_never_moved_by_name():
    avalanche = geocode_fix(row(family="avalanche", mountain="Mount Rainier", state="WA", lat=47.6, lon=-122.2), INDEX, set())
    assert (avalanche.location, avalanche.precision) == (KEEP, "exact")
    linked = geocode_fix(row(mountain="Mount Rainier", state="WA", lat=47.6, lon=-122.2, mp=900000001), INDEX, set())
    assert (linked.location, linked.precision) == (KEEP, "crag")


def test_mountain_text_never_makes_a_row_foreign():
    # Synthetic names: foreign words in the mountain field do not decide anything.
    for mountain, state in [("Alberta Gulch Slide 900000001", "CO"), ("Robson Ridge", "Colorado"), ("Alberta Gulch Slide 900000001", None),
                            ("Robson Ridge", None), ("Organ Mountains", "New Mexico"), ("Peru Peak", "VT")]:
        fix = geocode_fix(row(i=900000001, mountain=mountain, state=state, lat=39.6, lon=-105.9), INDEX, set())
        assert fix.method != "foreign_place" and fix.country != "CA", (mountain, state)


def test_foreign_places_get_a_country_and_no_coordinates():
    fix = geocode_fix(row(mountain="Synthetic Peak", state="British Columbia", lat=53.1, lon=-119.2), INDEX, set())
    assert (fix.location, fix.precision, fix.country) == (None, "unknown", "CA")


def test_fallback_cluster_rows_become_region_fallback_with_state():
    rows = [row(i, mountain=f"Place {i}", state="CO", lat=39.739, lon=-104.990) for i in range(6)]
    points = find_fallback_points(rows, INDEX, NO_MP)
    assert points == {(39.739, -104.99)}
    fix = geocode_fix(rows[0], INDEX, points)
    assert (fix.location, fix.precision, fix.method, fix.country) == (KEEP, "region_fallback", "fallback_state", "US")
    assert "region_fallback" not in TRUSTED_POINT_PRECISIONS


def test_a_point_needs_enough_rows_and_names_to_be_a_fallback():
    same_name = [row(i, mountain="Longs Peak", lat=40.255, lon=-105.615) for i in range(9)]
    few = [row(i, mountain=f"Place {i}", lat=39.0, lon=-105.0) for i in range(4)]
    assert find_fallback_points([*same_name, *few, row(99)], INDEX, NO_MP) == set()


def test_fallback_without_a_state_keeps_coordinates_and_is_unknown():
    rows = [row(i, mountain=f"Place {i}", lat=39.739, lon=-104.990) for i in range(6)]
    fix = geocode_fix(rows[0], INDEX, find_fallback_points(rows, INDEX, NO_MP))
    assert (fix.location, fix.precision, fix.method, fix.country) == (KEEP, "unknown", "fallback_no_state", None)


def test_alaska_text_below_55n_is_fallback_and_keeps_its_point():
    fix = geocode_fix(row(mountain="Some Glacier", state="AK", lat=47.6, lon=-122.3), INDEX, set())
    assert (fix.precision, fix.location) == ("region_fallback", KEEP)


def test_only_foreign_rows_lose_coordinates():
    fix = geocode_fix(row(mountain="Fixture Crag", lat=55.0, lon=-100.0), INDEX, set())
    assert (fix.location, fix.method) == (None, "outside_us")


def test_plot_strata_follow_the_precision_label():
    assert plot_stratum({"geocode_precision": "region_fallback", "geocode_method": "fallback_state"}) == "region_fallback"
    assert plot_stratum({"geocode_precision": "area", "geocode_method": "gnis_summit_state_mismatch"}) == "gnis_move"


def test_source_defaults():
    assert geocode_fix(row(family="nps", lat=36.5, lon=-118.3), INDEX, set()).precision == "park_centroid"
    assert geocode_fix(row(family="avalanche", state="CO", lat=39.6, lon=-105.9), INDEX, set()).precision == "exact"
    assert geocode_fix(row(mp=900000001, state="CO", lat=40.0, lon=-105.3), INDEX, set()).precision == "crag"
    assert geocode_fix(row(lat=None, lon=None), INDEX, set()).method == "no_coords"


def test_changes_skip_location_when_kept():
    fix = geocode_fix(row(family="avalanche", lat=39.6, lon=-105.9), INDEX, set())
    assert [c.field for c in changes_for(fix)] == ["geocode_precision", "geocode_method", "country"]


def test_a_move_changes_the_location_first():
    fix = geocode_fix(row(mountain="Rainier", state="WA", lat=47.6, lon=-122.2), INDEX, set())
    assert [(c.field, c.new_value) for c in changes_for(fix)][0] == (LOCATION, (46.853, -121.760))


def test_review_candidates_are_the_summits_that_made_the_row_ambiguous():
    index = SummitIndex([MCKINLEY, MCKINLEY_PEAK, BALDY_CO, BALDY_OR])
    assert [s.gnis_id for s in review_candidates(row(mountain="McKinley", state="Alaska"), index)] == [
        DENALI_GNIS_ID, 1423626,
    ]
    assert [s.gnis_id for s in review_candidates(row(mountain="Bald Mountain"), index)] == [12, 13]


def test_owner_review_moves_only_to_a_listed_candidate():
    candidates = [MCKINLEY, MCKINLEY_PEAK]
    changes = owner_review_changes(5, str(DENALI_GNIS_ID), candidates)
    assert [(c.field, c.new_value, c.method) for c in changes] == [
        (LOCATION, (63.069, -151.007), "owner_summit"),
        ("geocode_precision", "area", "owner_summit"),
        ("geocode_method", "owner_summit", "owner_summit"),
        ("country", "US", "owner_summit"),
    ]
    assert owner_review_changes(5, "none", candidates) == []
    with pytest.raises(ValueError, match="not a candidate"):
        owner_review_changes(5, "12", candidates)


def test_cli_registers_the_geocode_steps():
    assert {
        "r3", "r3-clusters", "r3a-export", "r3a-import", "r3-plot-export", "r3-plot-import",
        "r3-ambiguous-export", "r3-ambiguous-import", "r3-states",
    } <= set(STEPS)


GEO_SEED = f"""
INSERT INTO gnis_summits (gnis_id, name, name_key, state_code, lat, lon) VALUES
  (10, 'Mount Rainier', 'rainier', 'WA', 46.853, -121.76),
  ({DENALI_GNIS_ID}, 'Mount McKinley', 'mckinley', 'AK', 63.069, -151.007),
  (1423626, 'McKinley Peak', 'mckinley', 'AK', 61.0, -147.0);
-- One usable crag area (coordinates, a route), far from every fixture row: R3 refuses without one.
INSERT INTO mp_locations (mp_id, name, latitude, longitude) VALUES (900000900, 'Fixture Area', 44.0, -71.0);
INSERT INTO mp_routes (mp_route_id, name, location_id, type) VALUES (900000900, 'Fixture Line', 900000900, 'Trad');
INSERT INTO accidents (accident_id, source, source_id, mountain, state, latitude, longitude, description) VALUES
  (1, 'AAC', 'a1', 'Mt. Rainier', 'WA', 47.6, -122.2, 'narrative one'),
  (2, 'AAC', 'a2', 'Synthetic Peak', 'Argentina', 40.0, -105.0, 'narrative two'),
  (3, 'NPS', NULL, NULL, NULL, 36.5, -118.3, NULL),
  (4, 'AAC', 'a4', 'Mount McKinley', 'Alaska', 61.2, -149.9, NULL),
  (5, 'avalanche.org', NULL, 'Mount Rainier', 'WA', 47.6, -122.2, NULL),
  (6, 'AAC', 'a6', 'Denali', 'AK', 61.2, -149.9, NULL);
INSERT INTO internal.accidents_raw (accident_id, source, source_id, mountain, state, latitude, longitude, mp_route_id)
  SELECT accident_id, source, source_id, mountain, state, latitude, longitude, mp_route_id FROM accidents;
-- Loaded after the snapshot (like plan 3's R11 rows): never trusted, never moved.
INSERT INTO accidents (accident_id, source, source_id, mountain, state, latitude, longitude) VALUES
  (7, 'AAC', 'a7', 'Mt. Rainier', 'WA', 47.6, -122.2);
"""


async def _rows(conn, sql: str) -> list[tuple]:
    return [tuple(r) for r in await conn.execute(text(sql))]


@requires_pg
def test_r3_labels_moves_and_nulls_with_an_audit_and_a_rerun_changes_nothing():
    async def scenario(url: str) -> None:
        engine = create_async_engine(url)
        try:
            async with engine.connect() as conn:
                dry = await run_r3(conn, argparse.Namespace(apply=False))
                assert dry["mode"] == "dry_run" and dry["missing_alias_ids"] == []
                assert await _rows(conn, "SELECT count(*) FROM accidents WHERE geocode_precision IS NOT NULL") == [(0,)]
                clusters = await run_r3_clusters(conn, argparse.Namespace())
                assert clusters["fallback_points"] == 0
            async with engine.begin() as conn:
                first = await run_r3(conn, argparse.Namespace(apply=True))
            async with engine.begin() as conn:
                again = await run_r3(conn, argparse.Namespace(apply=True))
            async with engine.connect() as conn:
                got = await _rows(
                    conn,
                    "SELECT accident_id, latitude, longitude, geocode_precision, geocode_method, country, "
                    "coordinates IS NULL FROM accidents ORDER BY accident_id",
                )
                audit = await _rows(
                    conn,
                    "SELECT accident_id, old_value, new_value FROM internal.accident_revisions "
                    f"WHERE field = 'latlon' AND rule_version = '{geocode.R3_VERSION}' ORDER BY accident_id",
                )
            assert got == [
                (1, 46.853, -121.76, "area", "gnis_summit", "US", False),
                (2, None, None, "unknown", "foreign_place", "AR", True),
                (3, 36.5, -118.3, "park_centroid", "nps_source", "US", False),
                (4, 61.2, -149.9, "unknown", "gnis_ambiguous", "US", False),
                (5, 47.6, -122.2, "exact", "source_coords", "US", False),
                (6, 63.069, -151.007, "area", "gnis_summit", "US", False),
                (7, 47.6, -122.2, "unknown", "not_in_snapshot", None, False),
            ]
            assert audit == [
                (1, "47.600000,-122.200000", "46.853000,-121.760000"),
                (2, "40.000000,-105.000000", None),
                (6, "61.200000,-149.900000", "63.069000,-151.007000"),
            ]
            assert first["methods"]["gnis_ambiguous"] == 1
            # Inputs come from the snapshot, so the rerun proposes exactly what the first run did.
            assert (first["applied"], first["unchanged"]) == (23, 1)
            assert (again["applied"], again["unchanged"], again["already_recorded"]) == (0, 1, 23)
        finally:
            await engine.dispose()

    with migrated_db(seed_sql=GEO_SEED) as name:
        asyncio.run(scenario(sa_url(name)))


@requires_pg
def test_r3_refuses_without_gnis_summits():
    async def scenario(url: str) -> None:
        engine = create_async_engine(url)
        try:
            async with engine.connect() as conn:
                await conn.execute(text("DELETE FROM gnis_summits"))
                with pytest.raises(SystemExit, match="gnis_summits is empty"):
                    await run_r3(conn, argparse.Namespace(apply=False))
        finally:
            await engine.dispose()

    with migrated_db(seed_sql=GEO_SEED) as name:
        asyncio.run(scenario(sa_url(name)))


def _fill(path, column: str, values: dict[str, str]) -> None:
    with path.open(newline="", encoding="utf-8") as fh:
        rows = list(csv.DictReader(fh))
    for r in rows:
        r[column] = values[r["accident_id"]]
    with path.open("w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)


@requires_pg
def test_r3a_check_exports_every_move_with_its_summit_and_records_the_agreement(tmp_path, monkeypatch):
    monkeypatch.setattr(review, "REVIEW_DIR", tmp_path)

    async def scenario(url: str) -> None:
        engine = create_async_engine(url)
        try:
            async with engine.begin() as conn:
                await run_r3(conn, argparse.Namespace(apply=True))
            async with engine.connect() as conn:
                exported = await run_r3a_export(conn, argparse.Namespace(out=None, overwrite=False))
                with pytest.raises(FileExistsError, match="--overwrite"):
                    await run_r3a_export(conn, argparse.Namespace(out=None, overwrite=False))
            path = tmp_path / "r3a_moves.csv"
            assert exported["exported"] == 2
            with path.open(newline="", encoding="utf-8") as fh:
                rows = {r["accident_id"]: r for r in csv.DictReader(fh)}
            assert set(rows) == {"1", "6"}
            assert rows["6"]["summit"] == f"Mount McKinley (AK, GNIS {DENALI_GNIS_ID})"
            assert rows["1"]["previous_location"] == "47.600000,-122.200000"
            assert "narrative" not in path.read_text(encoding="utf-8")
            _fill(path, "correct", {"1": "yes", "6": "yes"})
            stray = tmp_path / "stray.csv"
            with path.open(newline="", encoding="utf-8") as fh:
                header = next(csv.reader(fh))
            stray.write_text(path.read_text(encoding="utf-8") + "4" + "," * (len(header) - 1) + "yes\n")
            async with engine.begin() as conn:
                with pytest.raises(ValueError, match="outside the hand-check pool"):
                    await run_r3a_import(conn, argparse.Namespace(review_file=str(stray), apply=True))
            async with engine.begin() as conn:
                dry = await run_r3a_import(conn, argparse.Namespace(review_file=str(path), apply=False))
                logged = await _rows(conn, "SELECT count(*) FROM source_ingest_log WHERE source = 'repair:r3a-check'")
            # N6: a dry run reports the rate but records nothing.
            assert (dry["mode"], dry["agreement"], logged) == ("dry_run", 1.0, [(0,)])
            async with engine.begin() as conn:
                out = await run_r3a_import(conn, argparse.Namespace(review_file=str(path), apply=True))
            assert out == {"source": "repair:r3a-check", "n": 2, "agreement": 1.0}
        finally:
            await engine.dispose()

    with migrated_db(seed_sql=GEO_SEED) as name:
        asyncio.run(scenario(sa_url(name)))


@requires_pg
def test_r3_plot_check_writes_matching_csv_and_geojson(tmp_path, monkeypatch):
    monkeypatch.setattr(review, "REVIEW_DIR", tmp_path)

    async def scenario(url: str) -> None:
        engine = create_async_engine(url)
        try:
            async with engine.begin() as conn:
                await run_r3(conn, argparse.Namespace(apply=True))
            async with engine.connect() as conn:
                exported = await run_r3_plot_export(conn, argparse.Namespace(out=None, overwrite=False))
            csv_path, geojson_path = tmp_path / "r3_spot_check.csv", tmp_path / "r3_spot_check.geojson"
            assert (exported["csv"], exported["geojson"]) == (str(csv_path), str(geojson_path))
            with csv_path.open(newline="", encoding="utf-8") as fh:
                rows = list(csv.DictReader(fh))
            features = json.loads(geojson_path.read_text())["features"]
            # Every row with a point is in the pool (6 of 7; the foreign row was nulled).
            assert sorted(r["accident_id"] for r in rows) == ["1", "3", "4", "5", "6", "7"]
            # The guide judges route-linked rows on the point, so the export says which (no MP id).
            assert list(rows[0]) == [*geocode.PLOT_COLUMNS, "plausible"] and {r["route_linked"] for r in rows} == {"no"}
            assert "mp_route_id" not in csv_path.read_text()
            assert sorted(str(f["properties"]["accident_id"]) for f in features) == sorted(r["accident_id"] for r in rows)
            moved = next(f for f in features if f["properties"]["accident_id"] == 6)
            assert moved["geometry"]["coordinates"] == [-151.007, 63.069]
            assert "narrative" not in geojson_path.read_text()
            # The stale GeoJSON alone is enough to refuse: it may be what the owner has open.
            csv_path.unlink()
            async with engine.connect() as conn:
                with pytest.raises(FileExistsError, match="--overwrite"):
                    await run_r3_plot_export(conn, argparse.Namespace(out=None, overwrite=False))
                again = await run_r3_plot_export(conn, argparse.Namespace(out=None, overwrite=True))
            assert again["csv"] == str(csv_path)
            _fill(csv_path, "plausible", {r: "yes" if r not in ("4", "7") else "no" for r in ("1", "3", "4", "5", "6", "7")})
            async with engine.begin() as conn:
                out = await run_r3_plot_import(conn, argparse.Namespace(review_file=str(csv_path)))
            assert out == {"source": "repair:r3-plot-check", "n": 6, "agreement": 4 / 6}
        finally:
            await engine.dispose()

    with migrated_db(seed_sql=GEO_SEED) as name:
        asyncio.run(scenario(sa_url(name)))


@requires_pg
def test_ambiguous_rows_go_to_owner_review_and_only_a_listed_summit_is_applied(tmp_path, monkeypatch):
    monkeypatch.setattr(review, "REVIEW_DIR", tmp_path)

    async def scenario(url: str) -> None:
        engine = create_async_engine(url)
        try:
            async with engine.begin() as conn:
                await run_r3(conn, argparse.Namespace(apply=True))
            async with engine.connect() as conn:
                exported = await run_r3_ambiguous_export(conn, argparse.Namespace(out=None, overwrite=False))
            path = tmp_path / "r3_ambiguous.csv"
            assert exported["exported"] == 1
            with path.open(newline="", encoding="utf-8") as fh:
                [only] = list(csv.DictReader(fh))
            assert only["accident_id"] == "4"
            assert only["candidates"] == (
                f"{DENALI_GNIS_ID} Mount McKinley AK 63.069,-151.007; 1423626 McKinley Peak AK 61.0,-147.0"
            )
            _fill(path, "gnis_id", {"4": "10"})
            async with engine.connect() as conn:
                with pytest.raises(ValueError, match="not a candidate"):
                    await run_r3_ambiguous_import(conn, argparse.Namespace(review_file=str(path), apply=False))
            _fill(path, "gnis_id", {"4": str(DENALI_GNIS_ID)})
            async with engine.connect() as conn:
                dry = await run_r3_ambiguous_import(conn, argparse.Namespace(review_file=str(path), apply=False))
            assert dry["mode"] == "dry_run"
            async with engine.begin() as conn:
                applied = await run_r3_ambiguous_import(conn, argparse.Namespace(review_file=str(path), apply=True))
            assert (applied["applied"], applied["unchanged"]) == (3, 1)
            async with engine.connect() as conn:
                got = await _rows(
                    conn,
                    "SELECT latitude, longitude, geocode_precision, geocode_method FROM accidents WHERE accident_id = 4",
                )
                with pytest.raises(ValueError, match="not pending review"):
                    await run_r3_ambiguous_import(conn, argparse.Namespace(review_file=str(path), apply=False))
            assert got == [(63.069, -151.007, "area", "owner_summit")]
        finally:
            await engine.dispose()

    with migrated_db(seed_sql=GEO_SEED) as name:
        asyncio.run(scenario(sa_url(name)))


@requires_pg
def test_r3_decides_from_the_snapshot_so_hand_edits_and_v1_output_never_feed_it(monkeypatch):
    async def scenario(url: str) -> None:
        engine = create_async_engine(url)
        try:
            async with engine.connect() as conn:
                v1_dry = await run_r3(conn, argparse.Namespace(apply=False))
            async with engine.begin() as conn:
                # Hand edits after the snapshot: row 1 dragged next to its summit, row 3 moved off.
                await conn.execute(text("UPDATE accidents SET latitude = 46.85, longitude = -121.75 WHERE accident_id = 1"))
                await conn.execute(text("UPDATE accidents SET latitude = 36.0, longitude = -118.0 WHERE accident_id = 3"))
            async with engine.begin() as conn:
                v1 = await run_r3(conn, argparse.Namespace(apply=True))
            async with engine.connect() as conn:
                got = await _rows(
                    conn, "SELECT accident_id, latitude, longitude, geocode_method FROM accidents WHERE accident_id IN (1, 3) "
                    "ORDER BY 1",
                )
                restored = await _rows(
                    conn, "SELECT method, old_value, new_value FROM internal.accident_revisions "
                    "WHERE accident_id = 3 AND field = 'latlon'",
                )
            assert v1["methods"] == v1_dry["methods"]
            assert got == [(1, 46.853, -121.76, "gnis_summit"), (3, 36.5, -118.3, "nps_source")]
            assert restored == [("snapshot_point", "36.000000,-118.000000", "36.500000,-118.300000")]
            # A later rule version still sees the pre-repair points, not v1's moves and nulls.
            monkeypatch.setattr(geocode, "R3_VERSION", "r3-v99")
            async with engine.connect() as conn:
                v2 = await run_r3(conn, argparse.Namespace(apply=False))
            assert v2["methods"] == v1["methods"]
            assert v2["proposed"]["latlon=moved"] == 2 and v2["proposed"]["latlon=null"] == 1
        finally:
            await engine.dispose()

    with migrated_db(seed_sql=GEO_SEED) as name:
        asyncio.run(scenario(sa_url(name)))


def test_provinces_and_mexican_states_are_foreign_on_the_state_field_only():
    for state, code in [("British Columbia", "CA"), ("BC", "CA"), ("Yukon", "CA"), ("Québec", "CA"),
                        ("Sonora", "MX"), ("Nuevo León", "MX"), ("Canada", "CA")]:
        fix = geocode_fix(row(mountain="Some Peak", state=state, lat=47.0, lon=-120.0), INDEX, set())
        assert (fix.location, fix.method, fix.country) == (None, "foreign_place", code), state
    # The same words in a mountain name with a US state stay US.
    for mountain, state in [("Canada del Oro", "AZ"), ("Cañada del Oro", "Arizona"), ("Ontario Peak", "CA"),
                            ("Sonora Peak", "CA"), ("Yukon River bluffs", "AK")]:
        assert geocode_fix(row(mountain=mountain, state=state, lat=32.4, lon=-110.8), INDEX, set()).method != "foreign_place"


def test_foreign_state_matches_the_whole_field_or_a_country_suffix():
    for value in ("Durango, CO", "Ontario, OR", "Hidalgo County, TX", "New Mexico", "Sonora Pass", "Alberta Creek"):
        assert foreign_state(value) is None, value
        assert geocode_fix(row(mountain="Some Peak", state=value, lat=37.0, lon=-107.9), INDEX, set()).method != "foreign_place"
    for value, code in [("Alberta, Canada", "CA"), ("BC Canada", "CA"), (" Yukon ", "CA"), ("Sonora, Mexico", "MX"),
                        ("Nuevo León, México", "MX"), ("Canada", "CA")]:
        assert foreign_state(value) == code, value
    assert classify_state("Durango, CO") == "unmapped"
    assert foreign_state("Argentina") == "AR"


def test_a_state_that_is_not_a_us_state_never_scopes_a_name_move():
    for state in ("USA", "Unknown", "Wash."):
        fix = geocode_fix(row(mountain="Mt. Rainier", state=state, lat=47.6, lon=-122.2), INDEX, set())
        assert fix.location is KEEP and fix.method != "gnis_summit", state
        far = geocode_fix(row(mountain="Bald Mountain", state=state, lat=34.0, lon=-118.2), INDEX, set())
        assert far.location is KEEP, state


def test_classify_state_flags_values_state_code_cannot_map():
    assert [classify_state(v) for v in (None, "  ", "Colorado", "wa", "British Columbia", "USA")] == [
        "blank", "blank", "us:CO", "us:WA", "foreign:CA", "unmapped",
    ]


def test_aleutian_points_are_exempt_from_the_55n_rule():
    adak = geocode_fix(row(mountain="Some Glacier", state="AK", lat=51.9, lon=-176.6), INDEX, set())
    attu = geocode_fix(row(mountain="Some Glacier", state="AK", lat=52.9, lon=173.2), INDEX, set())
    assert (adak.precision, attu.precision) == ("area", "area")
    for lat, lon in [(21.3, -157.8), (22.0, -159.4), (21.9, -160.15)]:  # Honolulu, Kauai, Niihau
        fix = geocode_fix(row(mountain="Some Glacier", state="AK", lat=lat, lon=lon), INDEX, set())
        assert fix.precision == "region_fallback", (lat, lon)


def test_the_shared_alaska_rule_exempts_only_the_aleutian_band():
    assert [alaska_point_misplaced(lat, lon) for lat, lon in [
        (51.9, -176.6), (52.9, 173.2), (54.8, -163.0), (22.0, -159.4), (21.9, -160.15), (47.6, -122.3), (54.8, -132.0),
        (61.2, -149.9),
    ]] == [False, False, False, True, True, True, True, False]


def test_blank_names_do_not_count_as_distinct_cluster_names():
    rows = [row(i, mountain=m, lat=39.739, lon=-104.99) for i, m in enumerate([None, "", "  ", "Place A", "Place B"])]
    assert find_fallback_points(rows, INDEX, NO_MP) == set()
    assert find_fallback_points([*rows, row(9, mountain="Place C", lat=39.739, lon=-104.99)], INDEX, NO_MP) == {(39.739, -104.99)}


SYNTH_SUMMIT = Summit(900000001, "Synthetic Dome", "syntheticdome", "CO", 39.0, -105.0)
SUMMIT_INDEX = SummitIndex([SYNTH_SUMMIT])
SUMMIT_INDEX_EMPTY = SummitIndex([])


def _cluster(lat, lon, n=6):
    return [row(900000100 + i, mountain=f"Synthetic Route {i}", state="CO", lat=lat, lon=lon) for i in range(n)]


def test_a_cluster_on_a_summit_is_not_a_fallback_but_one_1km_away_is():
    assert find_fallback_points(_cluster(39.0, -105.0), SUMMIT_INDEX, NO_MP) == set()
    # 0.009 degrees of latitude is about 1.0 km.
    assert find_fallback_points(_cluster(39.009, -105.0), SUMMIT_INDEX, NO_MP) == {(39.009, -105.0)}
    assert find_fallback_points(_cluster(39.0, -105.0), SUMMIT_INDEX_EMPTY, NO_MP) == {(39.0, -105.0)}


def test_the_summit_exemption_boundary_is_250_m():
    # Candidate points are rounded to 0.001 degrees (about 111 m), so 0.002 is ~222 m and 0.003 is ~333 m.
    assert find_fallback_points(_cluster(39.002, -105.0), SUMMIT_INDEX, NO_MP) == set()
    assert find_fallback_points(_cluster(39.003, -105.0), SUMMIT_INDEX, NO_MP) == {(39.003, -105.0)}


def test_cluster_summary_lists_each_excluded_point_without_names():
    out = cluster_summary(_cluster(39.002, -105.0, 7), SUMMIT_INDEX, NO_MP)
    assert out["summit_excluded"] == [{"lat": 39.002, "lon": -105.0, "rows": 7, "gnis_id": 900000001, "distance_m": 222}]
    assert "Synthetic" not in str(out)


def test_whole_state_values_naming_foreign_places_are_foreign():
    for value, code in [("Squamish", "CA"), ("Everest", "NP"), ("K2", "PK"), ("Chamonix", "FR"), ("Kilimanjaro", "TZ"),
                        ("Alberta", "CA"), ("Bugaboos", "CA"), ("Robson", "CA"), ("Potrero Chico", "MX"), ("Orizaba", "MX"),
                        ("Peru", "PE"), ("Japan", "JP"), ("Scotland", "GB"), ("United Kingdom", "GB"), ("India", "IN")]:
        assert foreign_state(value) == code, value
    # A mountain name never counts, whatever the state is.
    assert foreign_state("CO") is None
    fix = geocode_fix(row(900000002, mountain="Everest Chamonix Robson", state=None, lat=39.6, lon=-105.9), INDEX, set())
    assert fix.method != "foreign_place"


def test_no_us_state_name_or_code_is_foreign():
    from app.pipelines.gnis import STATE_CODES

    for value in [*STATE_CODES, *STATE_CODES.values()]:
        assert foreign_state(value) is None, value


def test_cluster_summary_counts_what_the_summit_check_excluded():
    rows = [*_cluster(39.0, -105.0, 7), *_cluster(39.5, -105.5, 6)]
    out = cluster_summary(rows, SUMMIT_INDEX, NO_MP)
    assert (out["fallback_points"], out["rows_at_fallback_points"]) == (1, 6)
    assert (out["summit_excluded_points"], out["summit_excluded_rows"]) == (1, 7)


def test_cluster_summary_reports_family_counts_and_no_names():
    rows = [row(i, family="aac" if i < 4 else "nps", mountain=f"Place {i}", lat=39.739, lon=-104.99) for i in range(6)]
    out = cluster_summary([*rows, row(50, mountain="Elsewhere", lat=40.0, lon=-105.0)], INDEX, NO_MP)
    assert out == {
        "fallback_points": 1, "rows_at_fallback_points": 6, "summit_excluded_points": 0, "summit_excluded_rows": 0,
        "summit_excluded": [], "crag_excluded_points": 0, "crag_excluded_rows": 0, "crag_excluded": [],
        "state_undetermined_points": 1, "state_contradiction_points": 0, "state_contradiction_rows": 0,
        "state_contradiction_fallback_rows": 0, "state_contradiction_links": 0, "state_contradictions": [],
        "points": {"39.739,-104.99": {"rows": 6, "families": {"aac": 4, "nps": 2}}},
    }
    assert "Place" not in str(out)


SEATTLE_RAINIER = row(1, mountain="Mt. Rainier", state="WA", lat=47.6, lon=-122.2)
NPS_ROW = row(3, family="nps", lat=36.5, lon=-118.3)


def test_snapshot_fixes_never_re_decide_owner_or_curated_rows():
    raw = {1: SEATTLE_RAINIER, 3: NPS_ROW}
    live = {1: (63.0, -151.0, "area"), 3: (36.5, -118.3, "crag")}
    history = {1: [("latlon", "r3-review-pick-v1"), ("geocode_method", "r3-review-pick-v1")]}
    fixes, changes, skipped = snapshot_fixes(raw, live, INDEX, NO_MP, history)
    assert (fixes, changes, dict(skipped)) == ([], [], {"owner_decided": 1, "labelled_elsewhere": 1})


def test_the_rule_that_set_the_label_last_decides_whether_r3_may_relabel():
    live = {3: (36.5, -118.3, "crag")}
    relabelled = [("geocode_precision", "r3-v2"), ("geocode_precision", "r11-v1")]
    fixes, changes, skipped = snapshot_fixes({3: NPS_ROW}, live, INDEX, NO_MP, {3: relabelled})
    assert (fixes, changes, dict(skipped)) == ([], [], {"labelled_elsewhere": 1})
    fixes, _, skipped = snapshot_fixes({3: NPS_ROW}, live, INDEX, NO_MP, {3: relabelled[::-1]})
    assert [f.method for f in fixes] == ["nps_source"] and not skipped


def test_snapshot_fixes_re_decide_r3s_own_rows_from_the_snapshot():
    # r3-v3 after r3-v2: the live point is r3-v2's move, the labels are r3-v2's; the decision comes from raw.
    history = {1: [("latlon", "r3-v2"), ("geocode_precision", "r3-v2")]}
    fixes, changes, _ = snapshot_fixes({1: SEATTLE_RAINIER}, {1: (46.853, -121.76, "area")}, INDEX, NO_MP, history)
    assert [f.method for f in fixes] == ["gnis_summit"]
    assert changes[0].field == LOCATION and changes[0].new_value == (46.853, -121.76)


def test_snapshot_restore_is_skipped_when_another_rule_moved_the_point():
    nps = {3: NPS_ROW}
    hand = snapshot_fixes(nps, {3: (36.0, -118.0, None)}, INDEX, NO_MP, {})
    assert [(c.field, c.method) for c in hand[1]][0] == (LOCATION, "snapshot_point")
    ruled = snapshot_fixes(nps, {3: (36.0, -118.0, None)}, INDEX, NO_MP, {3: [("latlon", "r11-v1")]})
    assert [(f.precision, f.method, f.location) for f in ruled[0]] == [("unknown", "moved_by_other_rule", KEEP)]
    assert all(c.field != LOCATION for c in ruled[1])


def test_a_rejected_move_returns_to_its_snapshot_point_untrusted():
    assert [(c.field, c.new_value) for c in rejection_changes(SEATTLE_RAINIER)] == [
        (LOCATION, (47.6, -122.2)), ("geocode_precision", "unknown"), ("geocode_method", "gnis_rejected"), ("country", "US"),
    ]
    assert GeoFix(1, KEEP, "unknown", "gnis_rejected", "US").precision not in TRUSTED_POINT_PRECISIONS


@requires_pg
def test_owner_decisions_survive_r3_reruns_and_a_v2(tmp_path, monkeypatch):
    monkeypatch.setattr(review, "REVIEW_DIR", tmp_path)

    async def scenario(url: str) -> None:
        engine = create_async_engine(url)
        try:
            async with engine.begin() as conn:
                await run_r3(conn, argparse.Namespace(apply=True))
            async with engine.connect() as conn:
                await run_r3_ambiguous_export(conn, argparse.Namespace(out=None, overwrite=False))
            path = tmp_path / "r3_ambiguous.csv"
            _fill(path, "gnis_id", {"4": str(DENALI_GNIS_ID)})
            async with engine.begin() as conn:
                await run_r3_ambiguous_import(conn, argparse.Namespace(review_file=str(path), apply=True))
            async with engine.begin() as conn:
                again = await run_r3(conn, argparse.Namespace(apply=True))
            monkeypatch.setattr(geocode, "R3_VERSION", "r3-v99")
            async with engine.connect() as conn:
                v2 = await run_r3(conn, argparse.Namespace(apply=False))
                got = await _rows(
                    conn, "SELECT latitude, longitude, geocode_precision, geocode_method FROM accidents WHERE accident_id = 4"
                )
            # C1: the rerun used to put row 4 back at its old point while it kept a trusted label.
            assert got == [(63.069, -151.007, "area", "owner_summit")]
            assert (again["applied"], again["skipped"]) == (0, {"owner_decided": 1})
            assert v2["skipped"] == {"owner_decided": 1} and "gnis_ambiguous" not in v2["methods"]
        finally:
            await engine.dispose()

    with migrated_db(seed_sql=GEO_SEED) as name:
        asyncio.run(scenario(sa_url(name)))


@requires_pg
def test_a_rejected_r3a_move_goes_back_untrusted_and_into_review(tmp_path, monkeypatch):
    monkeypatch.setattr(review, "REVIEW_DIR", tmp_path)

    async def scenario(url: str) -> None:
        engine = create_async_engine(url)
        try:
            async with engine.begin() as conn:
                await run_r3(conn, argparse.Namespace(apply=True))
            async with engine.connect() as conn:
                await run_r3a_export(conn, argparse.Namespace(out=None, overwrite=False))
            path = tmp_path / "r3a_moves.csv"
            _fill(path, "correct", {"1": "no", "6": "yes"})
            async with engine.connect() as conn:
                dry = await run_r3a_import(conn, argparse.Namespace(review_file=str(path), apply=False))
            assert dry["rejected"]["mode"] == "dry_run" and dry["mode"] == "dry_run"
            async with engine.begin() as conn:
                out = await run_r3a_import(conn, argparse.Namespace(review_file=str(path), apply=True))
            assert (out["agreement"], out["rejected"]["applied"]) == (0.5, 3)
            async with engine.connect() as conn:
                got = await _rows(
                    conn, "SELECT latitude, longitude, geocode_precision, geocode_method FROM accidents WHERE accident_id = 1"
                )
                exported = await run_r3_ambiguous_export(conn, argparse.Namespace(out=None, overwrite=False))
            assert got == [(47.6, -122.2, "unknown", "gnis_rejected")]
            assert exported["exported"] == 2
            async with engine.begin() as conn:
                again = await run_r3(conn, argparse.Namespace(apply=True))
            assert again["applied"] == 0 and again["skipped"] == {"owner_decided": 1}
        finally:
            await engine.dispose()

    with migrated_db(seed_sql=GEO_SEED) as name:
        asyncio.run(scenario(sa_url(name)))


@requires_pg
def test_rows_labelled_outside_r3_are_skipped_and_counted():
    async def scenario(url: str) -> None:
        engine = create_async_engine(url)
        try:
            async with engine.begin() as conn:
                await conn.execute(text("UPDATE accidents SET geocode_precision = 'crag', geocode_method = 'curated' WHERE accident_id = 1"))
            async with engine.begin() as conn:
                out = await run_r3(conn, argparse.Namespace(apply=True))
            async with engine.connect() as conn:
                got = await _rows(conn, "SELECT latitude, longitude, geocode_precision, geocode_method FROM accidents WHERE accident_id = 1")
            assert out["skipped"] == {"labelled_elsewhere": 1}
            assert got == [(47.6, -122.2, "crag", "curated")]
        finally:
            await engine.dispose()

    with migrated_db(seed_sql=GEO_SEED) as name:
        asyncio.run(scenario(sa_url(name)))


@requires_pg
def test_task13_state_precheck_runs_and_flags_unmapped_values():
    from pathlib import Path

    from app.data.repair.geocode import run_r3_states

    path = Path(__file__).resolve().parents[1] / "db" / "checks" / "p2a2_precheck.sql"
    sql = "\n".join(line for line in path.read_text().splitlines() if not line.startswith("--"))

    async def scenario(url: str) -> None:
        engine = create_async_engine(url)
        try:
            async with engine.begin() as conn:
                await conn.execute(text("UPDATE internal.accidents_raw SET state = 'USA' WHERE accident_id = 5"))
                await conn.execute(text("UPDATE internal.accidents_raw SET state = 'Alberta, Canada' WHERE accident_id = 3"))
                for statement in (s for s in sql.split(";") if "SELECT" in s):
                    assert (await conn.execute(text(statement))).all()
                out = await run_r3_states(conn, argparse.Namespace())
            assert out["unmapped"] == [{"state": "USA", "n": 1, "class": "unmapped"}]
            # Owner confirms every foreign classification before r3 --apply nulls those points.
            assert out["foreign"] == [
                {"state": "Alberta, Canada", "n": 1, "class": "foreign:CA"},
                {"state": "Argentina", "n": 1, "class": "foreign:AR"},
            ]
            assert {"state": "Alaska", "n": 1, "class": "us:AK"} in out["states"]
        finally:
            await engine.dispose()

    with migrated_db(seed_sql=GEO_SEED) as name:
        asyncio.run(scenario(sa_url(name)))


# MP crag exemption (r3-v3). Synthetic MP areas and accidents only (ids >= 900000000, made-up names).
CRAG_POINT = (40.5, -106.5)
ZORBLAT = MpArea(900000201, "B. Zorblat Buttress", 40.5, -106.502, 50)
# Accident-only words (Quillon, Vexmoor, Tarnwick) must never reach the cluster output.
ZORBLAT_ROWS = ["Zorblat Buttress", "Zorblat Buttress Quillon Face", "Zorblat Spur", "Zorblat Gully", "Vexmoor Hill",
                "Tarnwick Knob"]


def _crag_rows(mountains, lat=CRAG_POINT[0], lon=CRAG_POINT[1]):
    return [row(900000300 + i, mountain=m, state="CO", lat=lat, lon=lon) for i, m in enumerate(mountains)]


def _split(mountains, *areas, summits=SUMMIT_INDEX_EMPTY):
    return split_fallback_points(_crag_rows(mountains), summits, MpAreaIndex(list(areas)))


def test_a_crag_point_sharing_a_distinctive_mp_name_is_not_a_fallback():
    split = _split(ZORBLAT_ROWS, ZORBLAT)
    assert split.fallback == set() and split.on_summit == set()
    match = split.on_crag[CRAG_POINT]
    assert (match.area.mp_id, match.key, match.rows, round(match.share, 3)) == (900000201, "zorblat", 4, 0.667)
    assert find_fallback_points(_crag_rows(ZORBLAT_ROWS), SUMMIT_INDEX_EMPTY, MpAreaIndex([ZORBLAT])) == set()


def test_a_key_shared_by_under_60_percent_of_rows_is_not_enough():
    rows = ["Zorblat Buttress", "Zorblat Spur", "Zorblat Gully", "Vexmoor Hill", "Tarnwick Knob", "Brindle Dome"]
    assert _split(rows, ZORBLAT).fallback == {CRAG_POINT}
    # 3 of 5 is exactly 60%: exempt.
    assert _split(rows[:5], ZORBLAT).fallback == set()


def test_a_key_needs_at_least_three_rows():
    mp = MpAreaIndex([ZORBLAT])
    assert mp.crag_match(*CRAG_POINT, ["Zorblat Spur", "Zorblat Gully"]) is None
    assert mp.crag_match(*CRAG_POINT, ["Zorblat Spur", "Zorblat Gully", "Zorblat Top"]) is not None


def _glimmer(n_areas):
    fillers = [MpArea(900000400 + i, f"Glimmer Fill {i}", None, None, 0) for i in range(n_areas - 1)]
    return [MpArea(900000399, "Glimmer", 40.5, -106.502, 50), *fillers]


GLIMMER_ROWS = ["Glimmer North", "Glimmer South", "Glimmer East", "Glimmer West", "Glimmer", "Glimmer Top"]


def test_a_token_in_more_than_25_mp_area_names_is_not_distinctive():
    assert _split(GLIMMER_ROWS, *_glimmer(26)).fallback == {CRAG_POINT}
    assert _split(GLIMMER_ROWS, *_glimmer(25)).fallback == set()


def test_an_mp_area_with_more_than_400_routes_is_not_a_crag():
    big = MpArea(900000202, "Zorblat Buttress", 40.5, -106.502, 401)
    assert _split(ZORBLAT_ROWS, big).fallback == {CRAG_POINT}
    assert _split(ZORBLAT_ROWS, MpArea(900000202, "Zorblat Buttress", 40.5, -106.502, 400)).fallback == set()
    # An area holding no route at all is no crag either.
    assert _split(ZORBLAT_ROWS, MpArea(900000202, "Zorblat Buttress", 40.5, -106.502, 0)).fallback == {CRAG_POINT}


def test_an_mp_area_more_than_1_km_away_does_not_exempt():
    # 0.01 degrees of latitude is about 1.11 km, 0.008 about 0.89 km.
    far = MpArea(900000203, "Zorblat Buttress", 40.51, -106.5, 50)
    near = MpArea(900000203, "Zorblat Buttress", 40.508, -106.5, 50)
    assert haversine_km(*CRAG_POINT, 40.51, -106.5) > MP_CRAG_EXEMPT_KM > haversine_km(*CRAG_POINT, 40.508, -106.5)
    assert _split(ZORBLAT_ROWS, far).fallback == {CRAG_POINT}
    assert _split(ZORBLAT_ROWS, near).fallback == set()


def test_the_summit_exemption_is_applied_before_the_crag_exemption():
    summits = SummitIndex([Summit(900000002, "Zorblat Dome", "zorblatdome", "CO", 40.501, -106.5)])
    split = _split(ZORBLAT_ROWS, ZORBLAT, summits=summits)
    assert (split.fallback, split.on_summit, split.on_crag) == (set(), {CRAG_POINT}, {})
    out = cluster_summary(_crag_rows(ZORBLAT_ROWS), summits, MpAreaIndex([ZORBLAT]))
    assert (out["summit_excluded_points"], out["crag_excluded_points"], out["crag_excluded"]) == (1, 0, [])


def test_a_crag_name_of_common_words_matches_as_a_whole_phrase():
    fillers = [MpArea(900000500 + i, f"Fennick Fill {i}", None, None, 0) for i in range(25)]
    fillers += [MpArea(900000600 + i, f"Ledge Fill {i}", None, None, 0) for i in range(25)]
    crag = MpArea(900000499, "*Fennick Ledge", 40.5, -106.502, 30)
    rows = ["Fennick Ledge", "Fennick Ledge Upper", "Fennick Ledge Gully", "Vexmoor Hill", "Tarnwick Knob"]
    split = _split(rows, crag, *fillers)
    assert split.on_crag[CRAG_POINT].key == "fennick ledge"
    # Word-bounded: a longer word does not contain the phrase.
    assert _split(["Fennick Ledges", *rows[1:]], crag, *fillers).fallback == {CRAG_POINT}


def test_crag_output_lists_mp_facts_and_never_accident_names():
    out = cluster_summary(_crag_rows(ZORBLAT_ROWS), SUMMIT_INDEX_EMPTY, MpAreaIndex([ZORBLAT]))
    assert (out["fallback_points"], out["crag_excluded_points"], out["crag_excluded_rows"]) == (0, 1, 6)
    assert out["crag_excluded"] == [{
        "lat": 40.5, "lon": -106.5, "rows": 6, "mp_area_id": 900000201, "mp_area_name": "B. Zorblat Buttress",
        "distance_m": round(haversine_km(40.5, -106.5, 40.5, -106.502) * 1000), "matched_key": "zorblat", "share": 0.667,
    }]
    text_out = json.dumps(out)
    for word in ("Quillon", "Vexmoor", "Tarnwick", "Spur", "Gully", "Knob"):
        assert word not in text_out
    assert not any(m in text_out for m in ZORBLAT_ROWS[1:])


def test_mp_names_lose_sort_prefixes_and_stats_suffixes():
    assert [clean_mp_name(n) for n in ("B. Zorblat Buttress", "05. Zorblat Ravine", "07a. Zorblat Slab", "*Zorblat Ledge",
                                       "Zorblat 1,204/37/2", "Zorblat's Wall", "St. Zorblat", "Mt. Zorblat",
                                       "Zörblat Pêche")] == [
        "zorblat buttress", "zorblat ravine", "zorblat slab", "zorblat ledge", "zorblat", "zorblats wall", "st zorblat",
        "mt zorblat", "zorblat peche"]


def test_route_counts_roll_up_the_area_tree():
    parents = {900000701: None, 900000702: 900000701, 900000703: 900000702, 900000704: 900000705, 900000705: 900000704}
    counts = subtree_route_counts(parents, {900000703: 2, 900000702: 1, 900000704: 1})
    assert (counts[900000701], counts[900000702], counts[900000703]) == (3, 3, 2)
    # A parent cycle stops at the depth guard instead of looping.
    assert counts[900000704] + counts[900000705] == 20


def test_the_index_counts_routes_under_each_area_from_db_rows():
    mp = mp_area_index_from_rows(
        [(900000801, "Zorblat Buttress", None, 40.5, -106.502), (900000802, "Zorblat Left", 900000801, None, None)],
        [(900000802, 5)],
    )
    match = mp.crag_match(*CRAG_POINT, ZORBLAT_ROWS)
    assert match is not None and (match.area.mp_id, match.area.routes) == (900000801, 5)


CRAG_SEED = GEO_SEED + """
INSERT INTO mp_locations (mp_id, name, parent_id, latitude, longitude) VALUES
  (900000901, 'B. Zorblat Buttress', 900000900, 40.5, -106.502),
  (900000902, 'Zorblat Left', 900000901, 40.5, -106.503);
INSERT INTO mp_routes (mp_route_id, name, location_id, type) VALUES
  (900000901, 'Fixture Line One', 900000902, 'Trad'), (900000902, 'Fixture Line Two', 900000901, 'Sport');
INSERT INTO internal.accidents_raw (accident_id, source, source_id, mountain, state, latitude, longitude) VALUES
  (900000301, 'AAC', 'c1', 'Zorblat Buttress', 'CO', 40.5, -106.5),
  (900000302, 'AAC', 'c2', 'Zorblat Spur', 'CO', 40.5, -106.5),
  (900000303, 'AAC', 'c3', 'Zorblat Gully', 'CO', 40.5, -106.5),
  (900000304, 'AAC', 'c4', 'Zorblat Top', 'CO', 40.5, -106.5),
  (900000305, 'AAC', 'c5', 'Vexmoor Hill', 'CO', 40.5, -106.5),
  (900000306, 'AAC', 'c6', 'Tarnwick Knob', 'CO', 40.5, -106.5),
  (900000311, 'AAC', 'f1', 'Brindle Dome', 'CO', 39.739, -104.99),
  (900000312, 'AAC', 'f2', 'Cobble Hill', 'CO', 39.739, -104.99),
  (900000313, 'AAC', 'f3', 'Marrow Point', 'CO', 39.739, -104.99),
  (900000314, 'AAC', 'f4', 'Wexley Knob', 'CO', 39.739, -104.99),
  (900000315, 'AAC', 'f5', 'Pallet Spire', 'CO', 39.739, -104.99);
INSERT INTO accidents (accident_id, source, source_id, mountain, state, latitude, longitude)
  SELECT accident_id, source, source_id, mountain, state, latitude, longitude FROM internal.accidents_raw
  WHERE accident_id >= 900000301;
"""


@requires_pg
def test_r3_and_r3_clusters_share_the_crag_exemption():
    async def scenario(url: str) -> None:
        engine = create_async_engine(url)
        try:
            async with engine.connect() as conn:
                clusters = await run_r3_clusters(conn, argparse.Namespace())
                dry = await run_r3(conn, argparse.Namespace(apply=False))
            assert (clusters["fallback_points"], clusters["crag_excluded_points"], clusters["crag_excluded_rows"]) == (1, 1, 6)
            [crag] = clusters["crag_excluded"]
            assert (crag["mp_area_id"], crag["matched_key"], crag["share"]) == (900000901, "zorblat", 0.667)
            assert "Vexmoor" not in json.dumps(clusters)
            # The apply path labels the crag rows from the same split: only the other point is a fallback.
            assert dry["methods"]["fallback_state"] == 5
            async with engine.begin() as conn:
                await run_r3(conn, argparse.Namespace(apply=True))
            async with engine.connect() as conn:
                got = await _rows(
                    conn, "SELECT geocode_method, count(*) FROM accidents WHERE accident_id >= 900000301 GROUP BY 1 ORDER BY 1"
                )
            assert got == [("fallback_state", 5), ("source_geocode", 6)]
        finally:
            await engine.dispose()

    with migrated_db(seed_sql=CRAG_SEED) as name:
        asyncio.run(scenario(sa_url(name)))


@requires_pg
def test_r3_refuses_without_mp_locations():
    async def scenario(url: str) -> None:
        engine = create_async_engine(url)
        try:
            async with engine.connect() as conn:
                # Areas without any route are no crag: refused already, before mp_locations is empty.
                await conn.execute(text("DELETE FROM mp_routes"))
                with pytest.raises(SystemExit, match="no MP area has coordinates and 1-400 routes"):
                    await run_r3(conn, argparse.Namespace(apply=False))
                await conn.execute(text("DELETE FROM mp_locations"))
                with pytest.raises(SystemExit, match="no MP area has coordinates and 1-400 routes"):
                    await run_r3_clusters(conn, argparse.Namespace())
        finally:
            await engine.dispose()

    with migrated_db(seed_sql=GEO_SEED) as name:
        asyncio.run(scenario(sa_url(name)))


def test_a_stop_word_area_name_is_no_key_once_common():
    fillers = [MpArea(900001000 + i, f"Fill{chr(97 + i % 26)}{i} Cliffs", None, None, 0) for i in range(26)]
    cliffs = MpArea(900000999, "Cliffs", 40.5, -106.502, 30)
    rows = ["Red Cliffs", "Blue Cliffs", "Gray Cliffs", "Red Cliffs North", "Blue Cliffs South"]
    assert MpAreaIndex([cliffs, *fillers])._keys(cliffs) == []
    assert _split(rows, cliffs, *fillers).fallback == {CRAG_POINT}
    # A name made only of stop words is never a phrase key, however rare.
    assert MpAreaIndex([cliffs])._keys(cliffs) == []


def test_r3_refuses_an_mp_index_with_no_usable_crag_area():
    no_routes = MpAreaIndex([MpArea(900000801, "Zorblat Buttress", 40.5, -106.502, 0)])
    no_coords = MpAreaIndex([MpArea(900000801, "Zorblat Buttress", None, None, 5)])
    too_big = MpAreaIndex([MpArea(900000801, "Zorblat Buttress", 40.5, -106.502, 401)])
    for index in (MpAreaIndex([]), no_routes, no_coords, too_big):
        with pytest.raises(SystemExit, match="no MP area has coordinates"):
            require_crag_areas(index)
    assert require_crag_areas(MpAreaIndex([ZORBLAT])).crag_areas == 1


def test_accented_names_fold_to_ascii_keys():
    mp = MpAreaIndex([MpArea(900000802, "Zörblat Buttress", 40.5, -106.502, 50)])
    match = mp.crag_match(*CRAG_POINT, ["Zorblat Spur", "Zörblat Gully", "Zorblat Top", "Vexmoor Hill"])
    assert match is not None and (match.key, match.rows) == ("zorblat", 3)


# State contradiction (r3-v4, all points since r3-v5). Synthetic summits and accidents only (ids >= 900000000, made-up names).
STATE_POINT = (38.2, -120.4)
# About 5.6 km from the point: names the point's state, too far for the summit exemption.
GLIMMET = Summit(900000401, "Glimmet Dome", "glimmet", "CA", 38.25, -120.4)
STATE_ROWS = [
    ("Brackle Spire", "Alaska"), ("Thornel Gap", "AK"), ("Wispen Ridge", "AK"), ("Quorrel Fell", "Oregon"),
    ("Mallow Crest", "California"), ("Dunnick Hollow", None), ("Pellow Bluff", "  "), ("Sorrel Notch", "Ruritania"),
]


def _state_rows(lat=STATE_POINT[0], lon=STATE_POINT[1]):
    return {900000500 + i: row(900000500 + i, mountain=m, state=st, lat=lat, lon=lon) for i, (m, st) in enumerate(STATE_ROWS)}


def _state_fixes(raw, index):
    live = {i: (r.lat, r.lon, None) for i, r in raw.items()}
    fixes, changes, _ = snapshot_fixes(raw, live, index, NO_MP, {})
    return {f.accident_id: (f.location, f.precision, f.method, f.country) for f in fixes}, changes


def test_a_row_naming_another_state_than_its_fallback_point_loses_the_point():
    fixes, changes = _state_fixes(_state_rows(), SummitIndex([GLIMMET]))
    for i in (900000500, 900000501, 900000502, 900000503):
        assert fixes[i] == (None, "unknown", geocode.STATE_CONTRADICTION, "US")
    assert geocode.STATE_CONTRADICTION not in TRUSTED_POINT_PRECISIONS
    assert [c.new_value for c in changes if c.accident_id == 900000500 and c.field == LOCATION] == [None]


def test_matching_blank_and_unmapped_state_rows_keep_the_fallback_point():
    fixes, changes = _state_fixes(_state_rows(), SummitIndex([GLIMMET]))
    assert fixes[900000504] == (KEEP, "region_fallback", "fallback_state", "US")
    assert fixes[900000505] == fixes[900000506] == (KEEP, "unknown", "fallback_no_state", None)
    assert fixes[900000507][:3] == (KEEP, "unknown", "fallback_no_state")
    assert not any(c.field == LOCATION and c.accident_id >= 900000504 for c in changes)


def test_an_undetermined_point_state_changes_nothing():
    # About 33 km away: beyond POINT_STATE_KM, so the point has no state.
    far = Summit(900000402, "Glimmet Dome", "glimmet", "CA", 38.5, -120.4)
    assert haversine_km(*STATE_POINT, far.lat, far.lon) > geocode.POINT_STATE_KM
    fixes, _ = _state_fixes(_state_rows(), SummitIndex([far]))
    assert fixes[900000500] == (KEEP, "region_fallback", "fallback_state", "US")
    assert all(f[2] != geocode.STATE_CONTRADICTION for f in fixes.values())
    out = cluster_summary(list(_state_rows().values()), SummitIndex([far]), NO_MP)
    assert (out["state_undetermined_points"], out["state_contradiction_points"], out["state_contradictions"]) == (1, 0, [])


def test_r3v5_checks_points_that_are_not_fallbacks():
    # On the summit: the summit exemption makes it no fallback, but r3-v5 checks every stated point.
    on_summit = SummitIndex([Summit(900000403, "Glimmet Dome", "glimmet", "CA", *STATE_POINT)])
    fixes, _ = _state_fixes(_state_rows(), on_summit)
    assert fixes[900000503] == (None, "unknown", geocode.STATE_CONTRADICTION, "US")
    assert fixes[900000504] == (KEEP, "area", "source_geocode", "US")
    # Too few rows to be a candidate at all, next to a summit of another state.
    few = {i: r for i, r in _state_rows().items() if i in (900000503, 900000504)}
    fixes, _ = _state_fixes(few, SummitIndex([GLIMMET]))
    assert fixes[900000503] == (None, "unknown", geocode.STATE_CONTRADICTION, "US")
    assert fixes[900000504] == (KEEP, "area", "source_geocode", "US")


def test_state_contradictions_are_reported_as_counts_without_accident_text():
    out = cluster_summary(list(_state_rows().values()), SummitIndex([GLIMMET]), NO_MP)
    assert out["state_contradictions"] == [{
        "lat": 38.2, "lon": -120.4, "point_state": "CA", "fallback": True, "rows_dropped": 4, "links_cleared": 0,
        "row_states": {"AK": 3, "CA": 1, "OR": 1, "blank": 2, "other": 1},
    }]
    assert (out["state_contradiction_points"], out["state_contradiction_rows"], out["state_undetermined_points"]) == (1, 4, 0)
    text_out = json.dumps(out)
    for word in [m for m, _ in STATE_ROWS] + ["Ruritania", "Glimmet"]:
        assert word not in text_out



# Summits named only by the R3a rows below: one out of state, two in AK, one unique in AK.
ZENNOR_WA = Summit(900000411, "Mount Zennor", "zennor", "WA", 47.0, -121.0)
OMBRY_AK = [Summit(900000412, "Mount Ombry", "ombry", "AK", 61.0, -147.0),
            Summit(900000413, "Mount Ombry", "ombry", "AK", 62.0, -148.0)]
KESTREL_AK = Summit(900000414, "Kestrel Horn", "kestrel horn", "AK", 60.5, -145.0)
R3A_INDEX = SummitIndex([GLIMMET, ZENNOR_WA, *OMBRY_AK, KESTREL_AK])


def _r3a_state_rows():
    raw = _state_rows()
    for i, m in ((900000520, "Mount Zennor"), (900000521, "Mount Ombry"), (900000522, "Kestrel Horn")):
        raw[i] = row(i, mountain=m, state="AK", lat=STATE_POINT[0], lon=STATE_POINT[1])
    return raw


def test_a_contradiction_outranks_r3a_kept_point_labels():
    raw = _r3a_state_rows()
    # Off the fallback point the same rows keep R3a's labels and their coordinates.
    assert geocode_fix(raw[900000520], R3A_INDEX, set()).method == "gnis_state_unmatched"
    assert geocode_fix(raw[900000521], R3A_INDEX, set()).method == "gnis_ambiguous"
    fixes, _ = _state_fixes(raw, R3A_INDEX)
    assert fixes[900000520] == fixes[900000521] == (None, "unknown", geocode.STATE_CONTRADICTION, "US")


def test_an_r3a_move_to_a_summit_in_the_rows_own_state_still_moves():
    raw = _r3a_state_rows()
    fixes, _ = _state_fixes(raw, R3A_INDEX)
    assert fixes[900000522] == ((60.5, -145.0), "area", "gnis_summit", "US")
    out = cluster_summary(list(raw.values()), R3A_INDEX, NO_MP)
    [point] = out["state_contradictions"]
    assert point["rows_dropped"] == 6 and point["row_states"]["AK"] == 6


def test_route_linked_and_avalanche_rows_lose_a_contradicted_point_too():
    raw = _state_rows()
    raw[900000530] = row(900000530, mountain="Kestrel Horn", state="AK", lat=STATE_POINT[0], lon=STATE_POINT[1],
                         mp=900000531)
    raw[900000532] = row(900000532, family="avalanche", mountain="Kestrel Horn", state="AK", lat=STATE_POINT[0],
                         lon=STATE_POINT[1])
    fixes, _ = _state_fixes(raw, R3A_INDEX)
    assert fixes[900000530] == fixes[900000532] == (None, "unknown", geocode.STATE_CONTRADICTION, "US")


STATE_SEED = CRAG_SEED + """
-- About 6.8 km from the fallback point (39.739,-104.99): names its state.
INSERT INTO gnis_summits (gnis_id, name, name_key, state_code, lat, lon) VALUES
  (900000404, 'Fixture Dome', 'fixturedome', 'CO', 39.8, -104.99);
INSERT INTO internal.accidents_raw (accident_id, source, source_id, mountain, state, latitude, longitude) VALUES
  (900000316, 'AAC', 'f6', 'Quorrel Fell', 'AK', 39.739, -104.99);
INSERT INTO accidents (accident_id, source, source_id, mountain, state, latitude, longitude) VALUES
  (900000316, 'AAC', 'f6', 'Quorrel Fell', 'AK', 39.739, -104.99);
"""


@requires_pg
def test_r3_and_r3_clusters_share_the_state_contradiction():
    async def scenario(url: str) -> None:
        engine = create_async_engine(url)
        try:
            async with engine.connect() as conn:
                clusters = await run_r3_clusters(conn, argparse.Namespace())
            assert clusters["state_contradictions"] == [{
                "lat": 39.739, "lon": -104.99, "point_state": "CO", "fallback": True, "rows_dropped": 1,
                "links_cleared": 0, "row_states": {"AK": 1, "CO": 5},
            }]
            assert "Quorrel" not in json.dumps(clusters)
            async with engine.begin() as conn:
                applied = await run_r3(conn, argparse.Namespace(apply=True))
            async with engine.connect() as conn:
                got = await _rows(
                    conn, "SELECT accident_id, latitude, longitude, geocode_precision, geocode_method, country, "
                    "coordinates IS NULL FROM accidents WHERE accident_id >= 900000311 ORDER BY 1",
                )
                audit = await _rows(
                    conn, "SELECT old_value, new_value FROM internal.accident_revisions "
                    f"WHERE accident_id = 900000316 AND field = 'latlon' AND rule_version = '{geocode.R3_VERSION}'",
                )
            assert applied["methods"]["fallback_state"] == 5 and applied["methods"][geocode.STATE_CONTRADICTION] == 1
            assert got[-1] == (900000316, None, None, "unknown", geocode.STATE_CONTRADICTION, "US", True)
            assert {g[4] for g in got[:-1]} == {"fallback_state"}
            assert audit == [("39.739000,-104.990000", None)]
        finally:
            await engine.dispose()

    with migrated_db(seed_sql=STATE_SEED) as name:
        asyncio.run(scenario(sa_url(name)))


# r3-v5 (owner, 2026-11-17): every stated row's point is checked, with a border guard, and a contradicted
# route-linked row loses its link. Synthetic summits and accidents only (ids >= 900000000, made-up names).
OR_POINT = (44.0, -121.0)
FIXTURE_KNOB_OR = Summit(900000601, "Fixture Knob", "fixture knob", "OR", 44.01, -121.0)
VELLUM_AK = Summit(900000602, "Vellum Dome", "vellum dome", "AK", 63.0, -150.0)
V5_INDEX = SummitIndex([FIXTURE_KNOB_OR, VELLUM_AK, ZENNOR_WA, KESTREL_AK])


def _v5_fixes(raw, index=V5_INDEX):
    return _state_fixes({r.accident_id: r for r in raw}, index)


def test_an_alaska_row_at_an_oregon_point_loses_the_point_and_its_route_link():
    linked = row(900000600, mountain="Vellum Dome", state="Alaska", lat=OR_POINT[0], lon=OR_POINT[1], mp=900000650)
    local = row(900000601, mountain="Fixture Knob", state="OR", lat=OR_POINT[0], lon=OR_POINT[1], mp=900000650)
    fixes, changes = _v5_fixes([linked, local])
    assert fixes[900000600] == (None, "unknown", geocode.STATE_CONTRADICTION, "US")
    assert fixes[900000601] == (KEEP, "crag", "route_link", "US")
    route_changes = [(c.accident_id, c.new_value, c.method) for c in changes if c.field == "mp_route_id"]
    assert route_changes == [(900000600, None, geocode.STATE_CONTRADICTION)]


def test_a_contradicted_row_without_a_link_keeps_no_link_change():
    avalanche = row(900000602, family="avalanche", mountain="Vellum Dome", state="AK", lat=OR_POINT[0], lon=OR_POINT[1])
    fixes, changes = _v5_fixes([avalanche])
    assert fixes[900000602] == (None, "unknown", geocode.STATE_CONTRADICTION, "US")
    assert not any(c.field == "mp_route_id" for c in changes)


def test_a_moveable_contradicted_row_still_moves_to_its_unique_summit_in_its_own_state():
    geocoded = row(900000603, mountain="Vellum Dome", state="AK", lat=OR_POINT[0], lon=OR_POINT[1])
    fixes, changes = _v5_fixes([geocoded])
    assert fixes[900000603] == ((63.0, -150.0), "area", "gnis_summit", "US")
    assert not any(c.field == "mp_route_id" for c in changes)


def test_the_r3a_kept_point_labels_lose_to_a_contradiction_off_fallback_points_too():
    unmatched = row(900000604, mountain="Mount Zennor", state="AK", lat=OR_POINT[0], lon=OR_POINT[1])
    moved = row(900000605, mountain="Kestrel Horn", state="AK", lat=OR_POINT[0], lon=OR_POINT[1])
    assert geocode_fix(unmatched, V5_INDEX, set()).method == "gnis_state_unmatched"
    fixes, _ = _v5_fixes([unmatched, moved])
    assert fixes[900000604] == (None, "unknown", geocode.STATE_CONTRADICTION, "US")
    assert fixes[900000605] == ((60.5, -145.0), "area", "gnis_summit", "US")


BORDER_POINT = (45.6, -122.0)
# About 2.2 km: the nearest summit, across the line. About 11 km: one in the rows' own state.
BORDER_NEAR = Summit(900000611, "Fixture Knob", "fixture knob", "OR", 45.62, -122.0)
BORDER_OWN = Summit(900000612, "Fixture Butte", "fixture butte", "WA", 45.7, -122.0)


def test_border_guard_keeps_a_point_whose_own_state_has_a_summit_in_range():
    rows = [row(900000610 + i, mountain=f"Fixture Wall {i}", state=st, lat=BORDER_POINT[0], lon=BORDER_POINT[1], mp=mp)
            for i, (st, mp) in enumerate([("WA", 900000650), ("Washington", None), ("OR", None), ("ID", 900000651)])]
    fixes, changes = _v5_fixes(rows, SummitIndex([BORDER_NEAR, BORDER_OWN]))
    assert fixes[900000610] == (KEEP, "crag", "route_link", "US")
    assert fixes[900000611] == fixes[900000612] == (KEEP, "area", "source_geocode", "US")
    assert fixes[900000613] == (None, "unknown", geocode.STATE_CONTRADICTION, "US")
    assert [c.accident_id for c in changes if c.field == "mp_route_id"] == [900000613]
    # The same WA row with its own state's summit beyond POINT_STATE_KM is contradicted.
    far_own = Summit(900000613, "Fixture Butte", "fixture butte", "WA", 45.9, -122.0)
    assert haversine_km(*BORDER_POINT, far_own.lat, far_own.lon) > geocode.POINT_STATE_KM
    fixes, _ = _v5_fixes(rows[:1], SummitIndex([BORDER_NEAR, far_own]))
    assert fixes[900000610] == (None, "unknown", geocode.STATE_CONTRADICTION, "US")


def test_point_states_list_every_state_in_range_and_the_nearest():
    states = geocode.point_states([BORDER_POINT, (10.0, 10.0)], SummitIndex([BORDER_NEAR, BORDER_OWN]))
    assert states == {BORDER_POINT: geocode.PointState("OR", frozenset({"OR", "WA"}))}
    assert not states[BORDER_POINT].contradicts("WA") and not states[BORDER_POINT].contradicts(None)
    assert states[BORDER_POINT].contradicts("ID")


def test_the_lat_band_index_finds_the_same_nearest_summit_as_a_full_scan():
    summits = [Summit(900000700 + i, f"Fixture {i}", f"fixture {i}", "CO", 39.0 + i * 0.05, -105.0 + (i % 3) * 0.05)
               for i in range(40)]
    # Either side of the antimeridian, in the Aleutian band.
    summits += [Summit(900000750, "Fixture West", "fixture west", "AK", 52.0, 179.95),
                Summit(900000751, "Fixture East", "fixture east", "AK", 52.02, -179.97)]
    index = SummitIndex(summits)
    for lat, lon in [(39.0, -105.0), (39.73, -104.97), (40.9, -105.1), (41.5, -105.0), (52.01, -179.99), (52.0, 179.99)]:
        full = [(s, haversine_km(lat, lon, s.lat, s.lon)) for s in summits]
        expected = min(((s, d) for s, d in full if d <= 10.0), key=lambda sd: sd[1], default=None)
        assert index.nearest_summit_within(lat, lon, 10.0) == expected
    near = index.nearest_summit_within(52.01, -179.99, 10.0)
    assert near is not None and near[0].gnis_id == 900000751 and near[1] < 3.0
    assert {s.gnis_id for s, _ in index.summits_within(52.0, 179.99, 10.0)} == {900000750, 900000751}


def test_a_summit_due_north_just_inside_the_radius_is_found_and_one_just_outside_is_not():
    # The latitude band is km / 111 degrees; a degree of latitude is a little over 111 km, so the band
    # always reaches a summit due north at the radius.
    lat, lon, km = 47.0, -121.0, geocode.POINT_STATE_KM
    inside = Summit(900000760, "Fixture Edge", "fixture edge", "WA", lat + (km - 0.02) / 111.195, lon)
    outside = Summit(900000761, "Fixture Over", "fixture over", "WA", lat + (km + 0.02) / 111.195, lon)
    assert haversine_km(lat, lon, inside.lat, inside.lon) < km < haversine_km(lat, lon, outside.lat, outside.lon)
    assert [s.gnis_id for s, _ in SummitIndex([inside, outside]).summits_within(lat, lon, km)] == [900000760]


def test_a_contradiction_rerun_from_the_snapshot_proposes_the_same_link_clear():
    linked = row(900000600, mountain="Vellum Dome", state="Alaska", lat=OR_POINT[0], lon=OR_POINT[1], mp=900000650)
    raw = {linked.accident_id: linked}
    first = snapshot_fixes(raw, {900000600: (OR_POINT[0], OR_POINT[1], None)}, V5_INDEX, NO_MP, {})
    # The live row after the first apply: nulled and labelled by r3-v5, link cleared.
    history = {900000600: [(LOCATION, "r3-v5"), ("geocode_precision", "r3-v5"), ("mp_route_id", "r3-v5")]}
    again = snapshot_fixes(raw, {900000600: (None, None, "unknown")}, V5_INDEX, NO_MP, history)
    assert first[:2] == again[:2]


CLEARED = {900000600: [(LOCATION, "r3-v5"), ("geocode_precision", "r3-v5"), ("mp_route_id", "r3-v5")]}


def test_a_link_an_earlier_rule_cleared_is_restored_once_the_row_is_not_contradicted():
    linked = row(900000600, mountain="Vellum Dome", state="Alaska", lat=OR_POINT[0], lon=OR_POINT[1], mp=900000650)
    raw, live = {900000600: linked}, {900000600: (None, None, "unknown")}
    # A changed rule (here: no summit near the point any more) no longer contradicts the row.
    fixes, changes, _ = snapshot_fixes(raw, live, SummitIndex([VELLUM_AK]), NO_MP, CLEARED, {900000600: None})
    assert fixes[0].method == "fallback_state"
    assert [(c.field, c.new_value, c.method) for c in changes if c.field in ("mp_route_id", LOCATION)] == [
        (LOCATION, OR_POINT, geocode.SNAPSHOT_POINT), ("mp_route_id", 900000650, geocode.LINK_RESTORED)]
    # Already linked again: nothing to restore.
    _, changes, _ = snapshot_fixes(raw, live, SummitIndex([VELLUM_AK]), NO_MP, CLEARED, {900000600: 900000650})
    assert not any(c.field == "mp_route_id" for c in changes)
    # Still contradicted: the clear is proposed again, never a restore.
    _, changes, _ = snapshot_fixes(raw, live, V5_INDEX, NO_MP, CLEARED, {900000600: None})
    assert [(c.field, c.new_value) for c in changes if c.field == "mp_route_id"] == [("mp_route_id", None)]
    # No R3 link revision: the link was never R3's to restore.
    _, changes, _ = snapshot_fixes(raw, live, SummitIndex([VELLUM_AK]), NO_MP, {}, {900000600: None})
    assert not any(c.field == "mp_route_id" for c in changes)


def test_an_owner_decision_after_a_clear_keeps_a_label_that_claims_no_link():
    linked = row(900000600, mountain="Vellum Dome", state="Alaska", lat=OR_POINT[0], lon=OR_POINT[1], mp=900000650)
    history = {900000600: [*CLEARED[900000600], (LOCATION, geocode.R3_PICK_VERSION)]}
    fixes, changes, skipped = snapshot_fixes(
        {900000600: linked}, {900000600: (63.0, -150.0, "area")}, SummitIndex([VELLUM_AK]), NO_MP, history,
        {900000600: None},
    )
    assert (fixes, changes, skipped["owner_decided"]) == ([], [], 1)
    placed = owner_review_changes(900000600, "900000602", [VELLUM_AK])
    assert {c.field: c.new_value for c in placed}["geocode_precision"] == "area"
    assert {c.new_value for c in placed if c.field == "geocode_method"} == {"owner_summit"}
    # A contradicted row is never in an owner review pool.
    assert geocode.STATE_CONTRADICTION not in geocode.REVIEW_METHODS



V5_SEED = GEO_SEED + """
INSERT INTO gnis_summits (gnis_id, name, name_key, state_code, lat, lon) VALUES
  (900000601, 'Fixture Knob', 'fixture knob', 'OR', 44.01, -121.0);
INSERT INTO mp_routes (mp_route_id, name, location_id, type) VALUES (900000650, 'Fixture Line Three', 900000900, 'Trad');
INSERT INTO internal.accidents_raw (accident_id, source, source_id, mountain, state, latitude, longitude, mp_route_id)
VALUES (900000600, 'AAC', 'g1', 'Vellum Dome', 'Alaska', 44.0, -121.0, 900000650),
       (900000601, 'AAC', 'g2', 'Fixture Knob', 'OR', 44.0, -121.0, 900000650);
INSERT INTO accidents (accident_id, source, source_id, mountain, state, latitude, longitude, mp_route_id)
  SELECT accident_id, source, source_id, mountain, state, latitude, longitude, mp_route_id FROM internal.accidents_raw
  WHERE accident_id >= 900000600;
"""


@requires_pg
def test_r3_clears_a_contradicted_route_link_with_an_audit_and_a_rerun_changes_nothing():
    async def scenario(url: str) -> None:
        engine = create_async_engine(url)
        try:
            async with engine.connect() as conn:
                clusters = await run_r3_clusters(conn, argparse.Namespace())
            assert clusters["state_contradictions"] == [{
                "lat": 44.0, "lon": -121.0, "point_state": "OR", "fallback": False, "rows_dropped": 1,
                "links_cleared": 1, "row_states": {"AK": 1, "OR": 1},
            }]
            assert clusters["state_contradiction_links"] == 1 and clusters["state_contradiction_fallback_rows"] == 0
            async with engine.begin() as conn:
                first = await run_r3(conn, argparse.Namespace(apply=True))
            async with engine.begin() as conn:
                again = await run_r3(conn, argparse.Namespace(apply=True))
            async with engine.connect() as conn:
                got = await _rows(
                    conn, "SELECT accident_id, latitude, geocode_method, mp_route_id FROM accidents "
                    "WHERE accident_id >= 900000600 ORDER BY 1",
                )
                audit = await _rows(
                    conn, "SELECT accident_id, old_value, new_value, method FROM internal.accident_revisions "
                    f"WHERE field = 'mp_route_id' AND rule_version = '{geocode.R3_VERSION}'",
                )
            assert got == [(900000600, None, geocode.STATE_CONTRADICTION, None), (900000601, 44.0, "route_link", 900000650)]
            assert audit == [(900000600, "900000650", None, geocode.STATE_CONTRADICTION)]
            assert first["proposed_by_field"]["mp_route_id"] == 1
            assert again["applied"] == 0 and again["already_recorded"] == first["applied"]
        finally:
            await engine.dispose()

    with migrated_db(seed_sql=V5_SEED) as name:
        asyncio.run(scenario(sa_url(name)))


@requires_pg
def test_a_changed_rule_restores_the_cleared_link_and_point_with_an_audit(monkeypatch):
    async def scenario(url: str) -> None:
        engine = create_async_engine(url)
        try:
            monkeypatch.setattr(geocode, "R3_VERSION", "r3-v5")
            async with engine.begin() as conn:
                await run_r3(conn, argparse.Namespace(apply=True))
            # Changed-rule stand-in: the summit that put the point in another state is gone.
            monkeypatch.setattr(geocode, "R3_VERSION", "r3-v99")
            async with engine.begin() as conn:
                await conn.execute(text("DELETE FROM gnis_summits WHERE gnis_id = 900000601"))
                restored = await run_r3(conn, argparse.Namespace(apply=True))
            async with engine.begin() as conn:
                again = await run_r3(conn, argparse.Namespace(apply=True))
            async with engine.connect() as conn:
                got = await _rows(conn, "SELECT latitude, longitude, geocode_method, mp_route_id FROM accidents "
                                  "WHERE accident_id = 900000600")
                audit = await _rows(conn, "SELECT rule_version, old_value, new_value, method FROM internal.accident_revisions "
                                    "WHERE accident_id = 900000600 AND field = 'mp_route_id' ORDER BY id")
            assert got == [(44.0, -121.0, "fallback_state", 900000650)]
            assert audit == [("r3-v5", "900000650", None, geocode.STATE_CONTRADICTION),
                             ("r3-v99", None, "900000650", geocode.LINK_RESTORED)]
            assert restored["proposed_by_field"]["mp_route_id"] == 1
            assert "mp_route_id" not in again["proposed_by_field"] and again["applied"] == 0
        finally:
            await engine.dispose()

    with migrated_db(seed_sql=V5_SEED) as name:
        asyncio.run(scenario(sa_url(name)))


# r3-v6 A (owner, 2026-11-18, option 4): a blank state field never keeps a trusted label.
# Synthetic ids (>= 900000000) and made-up names only.
def test_a_blank_state_row_never_keeps_a_trusted_label_and_keeps_its_point():
    for state in (None, "", "   "):
        for r in (
            row(900000700, mountain="Quillet Crag", state=state, lat=40.0, lon=-81.0),
            row(900000701, mountain="Quillet Crag", state=state, lat=40.0, lon=-81.0, mp=900000750),
            row(900000702, family="avalanche", mountain="Quillet Bowl", state=state, lat=40.0, lon=-81.0),
        ):
            fix = geocode_fix(r, INDEX, set())
            # r3-v7 d1: the linked row loses its link too.
            assert (fix.location, fix.precision, fix.method, fix.country, fix.clear_route_link) == (
                KEEP, "unknown", geocode.NO_STATE_UNVERIFIED, None, r.mp_route_id is not None), (r, state)
    assert "unknown" not in TRUSTED_POINT_PRECISIONS


def test_the_blank_state_rule_leaves_stated_nps_moved_and_unmapped_rows_alone():
    stated = geocode_fix(row(900000703, mountain="Quillet Crag", state="OH", lat=40.0, lon=-81.0), INDEX, set())
    assert (stated.precision, stated.method, stated.country) == ("area", "source_geocode", "US")
    nps = geocode_fix(row(900000704, family="nps", lat=36.5, lon=-118.3), INDEX, set())
    assert (nps.precision, nps.method) == ("park_centroid", "nps_source")
    # An R3a move on a nationally unique summit name is kept (reviewed in Step 5b).
    moved = geocode_fix(row(900000705, mountain="Mount Rainier", lat=40.0, lon=-81.0), INDEX, set())
    assert (moved.precision, moved.method) == ("area", "gnis_summit")
    # Only a blank field counts; an unmapped value is the Step 3 owner list's call.
    unmapped = geocode_fix(row(900000706, mountain="Quillet Crag", state="Ruritania", lat=40.0, lon=-81.0), INDEX, set())
    assert (unmapped.precision, unmapped.method) == ("area", "source_geocode")


def test_a_blank_state_relabel_from_r3v5_is_audited_keeps_the_point_and_clears_the_link():
    linked = row(900000701, mountain="Quillet Crag", lat=40.0, lon=-81.0, mp=900000750)
    history = {900000701: [("geocode_precision", "r3-v5"), ("geocode_method", "r3-v5"), ("country", "r3-v5")]}
    fixes, changes, skipped = snapshot_fixes(
        {900000701: linked}, {900000701: (40.0, -81.0, "crag")}, INDEX, NO_MP, history, {900000701: 900000750},
    )
    assert not skipped and fixes[0].method == geocode.NO_STATE_UNVERIFIED
    assert [(c.field, c.new_value, c.method) for c in changes] == [
        ("geocode_precision", "unknown", geocode.NO_STATE_UNVERIFIED),
        ("geocode_method", geocode.NO_STATE_UNVERIFIED, geocode.NO_STATE_UNVERIFIED),
        ("country", None, geocode.NO_STATE_UNVERIFIED),
        ("mp_route_id", None, geocode.NO_STATE_UNVERIFIED),
    ]


def test_a_cleared_link_is_restored_only_while_the_latest_link_revision_is_r3s():
    linked = row(900000600, mountain="Vellum Dome", state="Alaska", lat=OR_POINT[0], lon=OR_POINT[1], mp=900000650)
    raw, live = {900000600: linked}, {900000600: (None, None, "unknown")}
    later = {900000600: [*CLEARED[900000600], ("mp_route_id", "r10-v1")]}
    _, changes, _ = snapshot_fixes(raw, live, SummitIndex([VELLUM_AK]), NO_MP, later, {900000600: None})
    assert not any(c.field == "mp_route_id" for c in changes)
    # An R3 revision after the other rule's makes the link R3's again.
    again = {900000600: [*later[900000600], ("mp_route_id", "r3-v5")]}
    _, changes, _ = snapshot_fixes(raw, live, SummitIndex([VELLUM_AK]), NO_MP, again, {900000600: None})
    assert [(c.new_value, c.method) for c in changes if c.field == "mp_route_id"] == [(900000650, geocode.LINK_RESTORED)]


def _v5_geocode_fix(row, *args):
    # r3-v5 stand-in: the tail labels a blank-state row as a stated one, and keeps its link.
    fix = _REAL_GEOCODE_FIX(row, *args)
    if fix.method != geocode.NO_STATE_UNVERIFIED:
        return fix
    precision, method = ("crag", "route_link") if row.mp_route_id is not None else (
        ("exact", "source_coords") if row.family == "avalanche" else ("area", "source_geocode"))
    return GeoFix(row.accident_id, KEEP, precision, method, "US")


_REAL_GEOCODE_FIX = geocode.geocode_fix


V6_SEED = GEO_SEED + """
INSERT INTO mp_routes (mp_route_id, name, location_id, type) VALUES (900000750, 'Fixture Line Four', 900000900, 'Trad');
INSERT INTO internal.accidents_raw (accident_id, source, source_id, mountain, state, latitude, longitude, mp_route_id)
VALUES (900000700, 'AAC', 'q1', 'Quillet Crag', NULL, 40.0, -81.0, NULL),
       (900000701, 'AAC', 'q2', 'Quillet Crag', '', 40.0, -81.0, 900000750),
       (900000702, 'AAC', 'q3', 'Quillet Crag', 'OH', 40.0, -81.0, 900000750);
INSERT INTO accidents (accident_id, source, source_id, mountain, state, latitude, longitude, mp_route_id)
  SELECT accident_id, source, source_id, mountain, state, latitude, longitude, mp_route_id FROM internal.accidents_raw
  WHERE accident_id >= 900000700;
"""


@requires_pg
def test_r3_relabels_trusted_blank_state_rows_from_r3v5_keeping_the_point_and_clearing_the_link(monkeypatch):
    async def scenario(url: str) -> None:
        engine = create_async_engine(url)
        current = geocode.R3_VERSION
        try:
            monkeypatch.setattr(geocode, "R3_VERSION", "r3-v5")
            monkeypatch.setattr(geocode, "geocode_fix", _v5_geocode_fix)
            async with engine.begin() as conn:
                await run_r3(conn, argparse.Namespace(apply=True))
            async with engine.connect() as conn:
                before = await _rows(conn, "SELECT accident_id, geocode_precision, geocode_method, country FROM accidents "
                                     "WHERE accident_id >= 900000700 ORDER BY 1")
            assert before == [(900000700, "area", "source_geocode", "US"), (900000701, "crag", "route_link", "US"),
                              (900000702, "crag", "route_link", "US")]
            monkeypatch.undo()
            async with engine.begin() as conn:
                first = await run_r3(conn, argparse.Namespace(apply=True))
            async with engine.begin() as conn:
                again = await run_r3(conn, argparse.Namespace(apply=True))
            async with engine.connect() as conn:
                got = await _rows(conn, "SELECT accident_id, latitude, longitude, geocode_precision, geocode_method, country, "
                                  "mp_route_id FROM accidents WHERE accident_id >= 900000700 ORDER BY 1")
                audit = await _rows(conn, "SELECT accident_id, field, old_value, new_value, method FROM internal.accident_revisions "
                                    f"WHERE accident_id >= 900000700 AND rule_version = '{current}' ORDER BY 1, 2")
            unverified = geocode.NO_STATE_UNVERIFIED
            assert got == [(900000700, 40.0, -81.0, "unknown", unverified, None, None),
                           (900000701, 40.0, -81.0, "unknown", unverified, None, None),
                           (900000702, 40.0, -81.0, "crag", "route_link", "US", 900000750)]
            label = [("country", "US", None, unverified), ("geocode_method", "source_geocode", unverified, unverified),
                     ("geocode_precision", "area", "unknown", unverified)]
            assert [r[1:] for r in audit if r[0] == 900000700] == label
            # r3-v7 d1: the blank-state linked row also loses its link, audited.
            assert [r[1:] for r in audit if r[0] == 900000701] == [
                ("country", "US", None, unverified), ("geocode_method", "route_link", unverified, unverified),
                ("geocode_precision", "crag", "unknown", unverified), ("mp_route_id", "900000750", None, unverified)]
            assert not [r for r in audit if r[0] == 900000702]
            assert first["links_cleared"] == {unverified: 1}
            assert again["applied"] == 0
        finally:
            await engine.dispose()

    with migrated_db(seed_sql=V6_SEED) as name:
        asyncio.run(scenario(sa_url(name)))


@requires_pg
def test_r3_plot_export_flags_route_linked_rows(tmp_path, monkeypatch):
    monkeypatch.setattr(review, "REVIEW_DIR", tmp_path)

    async def scenario(url: str) -> None:
        engine = create_async_engine(url)
        try:
            async with engine.begin() as conn:
                await run_r3(conn, argparse.Namespace(apply=True))
            async with engine.connect() as conn:
                await run_r3_plot_export(conn, argparse.Namespace(out=None, overwrite=False))
            with (tmp_path / "r3_spot_check.csv").open(newline="", encoding="utf-8") as fh:
                linked = {r["accident_id"]: r["route_linked"] for r in csv.DictReader(fh)}
            # 900000701's link is cleared (blank state, d1); the stated 900000702 keeps its link.
            assert (linked["900000700"], linked["900000701"], linked["900000702"]) == ("no", "no", "yes")
            features = json.loads((tmp_path / "r3_spot_check.geojson").read_text())["features"]
            assert {f["properties"]["accident_id"]: f["properties"]["route_linked"] for f in features}[900000702] == "yes"
            assert "900000750" not in (tmp_path / "r3_spot_check.csv").read_text()
        finally:
            await engine.dispose()

    with migrated_db(seed_sql=V6_SEED) as name:
        asyncio.run(scenario(sa_url(name)))


# r3-v7 d2: a made-up state root (parentless, named for a US state) holding a route directly, a child
# that only inherits the root's point (state level too) and a child with its own point (not).
V7_SEED = GEO_SEED + """
INSERT INTO mp_locations (mp_id, name, parent_id, latitude, longitude) VALUES
  (900000961, 'Colorado', NULL, 39.0, -105.5),
  (900000962, 'Fixture Inherit', 900000961, 39.0, -105.5),
  (900000963, 'Fixture Own', 900000961, 39.4, -105.2);
INSERT INTO mp_routes (mp_route_id, name, location_id, type) VALUES
  (900000751, 'Fixture Line Five', 900000961, 'Trad'),
  (900000752, 'Fixture Line Six', 900000962, 'Trad'),
  (900000753, 'Fixture Line Seven', 900000963, 'Trad');
INSERT INTO internal.accidents_raw (accident_id, source, source_id, mountain, state, latitude, longitude, mp_route_id)
VALUES (900000710, 'AAC', 's1', 'Pellock Wall', 'CO', 39.0, -105.5, 900000751),
       (900000711, 'AAC', 's2', 'Pellock Wall', NULL, 39.0, -105.5, 900000751),
       (900000712, 'AAC', 's3', 'Pellock Wall', 'CO', 39.0, -105.5, 900000752),
       (900000713, 'AAC', 's4', 'Pellock Wall', 'CO', 39.4, -105.2, 900000753);
INSERT INTO accidents (accident_id, source, source_id, mountain, state, latitude, longitude, mp_route_id)
  SELECT accident_id, source, source_id, mountain, state, latitude, longitude, mp_route_id FROM internal.accidents_raw
  WHERE accident_id >= 900000710;
"""


@requires_pg
def test_r3_clears_state_level_route_links_with_an_untrusted_label_and_never_restores_them(monkeypatch):
    async def scenario(url: str) -> None:
        engine = create_async_engine(url)
        current = geocode.R3_VERSION
        try:
            async with engine.begin() as conn:
                first = await run_r3(conn, argparse.Namespace(apply=True))
            async with engine.begin() as conn:
                again = await run_r3(conn, argparse.Namespace(apply=True))
            # A later rule version while the route is still on the state root: no restore.
            monkeypatch.setattr(geocode, "R3_VERSION", "r3-v99")
            async with engine.begin() as conn:
                later = await run_r3(conn, argparse.Namespace(apply=True))
            async with engine.connect() as conn:
                got = await _rows(conn, "SELECT accident_id, latitude, longitude, geocode_precision, geocode_method, country, "
                                  "mp_route_id FROM accidents WHERE accident_id >= 900000710 ORDER BY 1")
                links = await _rows(conn, "SELECT accident_id, rule_version, old_value, new_value, method "
                                    "FROM internal.accident_revisions WHERE accident_id >= 900000710 "
                                    "AND field = 'mp_route_id' ORDER BY 1, id")
            root = geocode.STATE_LEVEL_ROUTE
            assert got == [(900000710, 39.0, -105.5, "region_fallback", root, "US", None),
                           (900000711, 39.0, -105.5, "unknown", root, None, None),
                           (900000712, 39.0, -105.5, "region_fallback", root, "US", None),
                           (900000713, 39.4, -105.2, "crag", "route_link", "US", 900000753)]
            # Only the first clear: the r3-v99 run proposes the clear again (unchanged), never a restore.
            assert links == [(900000710, current, "900000751", None, root), (900000711, current, "900000751", None, root),
                             (900000712, current, "900000752", None, root)]
            assert first["links_cleared"] == {root: 3} and first["methods"][root] == 3
            assert again["applied"] == 0
            assert later["applied"] == 0
        finally:
            await engine.dispose()

    with migrated_db(seed_sql=V7_SEED) as name:
        asyncio.run(scenario(sa_url(name)))


# r3-v7 (owner, 2026-11-21): d1 blank-state rows keep no link; d2 links to state-level routes are cleared.
# Synthetic ids (>= 900000000) and made-up names only.
LEVEL_ROUTES = frozenset({900000751})


def test_state_level_areas_follow_the_catalogs_state_level_rule():
    # (mp_id, name, parent_id, lat, lon) as MP_LOCATIONS_SQL reads them; made-up names under real state roots.
    rows = [
        (900000961, "Colorado", None, 39.0, -105.5),
        (900000962, "Fixture Inherit", 900000961, 39.0, -105.5),
        (900000964, "Fixture Inherit Deeper", 900000962, 39.0, -105.5),
        (900000963, "Fixture Own", 900000961, 39.4, -105.2),
        (900000965, "Fixture Below Own", 900000963, 39.4, -105.2),
        (900000969, "Fixture No Point", 900000961, None, None),
        (900000968, "Wyoming", None, None, None),
        (900000966, "British Columbia", None, 50.0, -120.0),
        (900000967, "Fixture Abroad", 900000966, 50.0, -120.0),
    ]
    # The root, and any depth of descendants that only copy its point; never an area with its own
    # point (or below one), an area with no point, or a foreign tree.
    assert geocode.state_level_areas(rows) == frozenset({900000961, 900000962, 900000964, 900000968})


def test_a_state_level_route_link_is_cleared_with_an_untrusted_label_and_the_point_kept():
    stated = geocode_fix(row(900000710, mountain="Pellock Wall", state="CO", lat=39.0, lon=-105.5, mp=900000751),
                         INDEX, set(), None, LEVEL_ROUTES)
    assert (stated.location, stated.precision, stated.method, stated.country, stated.clear_route_link) == (
        KEEP, "region_fallback", geocode.STATE_LEVEL_ROUTE, "US", True)
    blank = geocode_fix(row(900000711, mountain="Pellock Wall", lat=39.0, lon=-105.5, mp=900000751),
                        INDEX, set(), None, LEVEL_ROUTES)
    assert (blank.location, blank.precision, blank.method, blank.country, blank.clear_route_link) == (
        KEEP, "unknown", geocode.STATE_LEVEL_ROUTE, None, True)
    # A route under a real area keeps its link and trusted label.
    other = geocode_fix(row(900000712, mountain="Pellock Wall", state="CO", lat=39.0, lon=-105.5, mp=900000750),
                        INDEX, set(), None, LEVEL_ROUTES)
    assert (other.precision, other.method, other.clear_route_link) == ("crag", "route_link", False)
    # No coordinates: the link still goes.
    bare = geocode_fix(row(900000713, state="CO", mp=900000751), INDEX, set(), None, LEVEL_ROUTES)
    assert (bare.location, bare.method, bare.clear_route_link) == (KEEP, geocode.STATE_LEVEL_ROUTE, True)


def test_a_contradiction_outranks_the_state_level_rule():
    linked = row(900000600, mountain="Vellum Dome", state="Alaska", lat=OR_POINT[0], lon=OR_POINT[1], mp=900000751)
    fixes, changes = _state_fixes({900000600: linked}, V5_INDEX)
    assert fixes[900000600] == (None, "unknown", geocode.STATE_CONTRADICTION, "US")
    live = {900000600: (OR_POINT[0], OR_POINT[1], None)}
    fixes, _, _ = snapshot_fixes({900000600: linked}, live, V5_INDEX, NO_MP, {}, None, LEVEL_ROUTES)
    assert (fixes[0].method, fixes[0].clear_route_link) == (geocode.STATE_CONTRADICTION, True)


def test_a_blank_state_row_loses_its_link_on_every_path():
    cluster = [row(900000720 + i, mountain=f"Place {i}", lat=39.739, lon=-104.990, mp=900000750 if i == 0 else None)
               for i in range(6)]
    fix = geocode_fix(cluster[0], INDEX, find_fallback_points(cluster, INDEX, NO_MP))
    assert (fix.location, fix.method, fix.clear_route_link) == (KEEP, "fallback_no_state", True)
    assert [c.method for c in changes_for(fix) if c.field == "mp_route_id"] == ["fallback_no_state"]
    bare = geocode_fix(row(900000730, mp=900000750), INDEX, set())
    assert (bare.method, bare.clear_route_link) == ("no_coords", True)
    unlinked = geocode_fix(row(900000731, lat=40.0, lon=-81.0), INDEX, set())
    assert not unlinked.clear_route_link


R3_CLEARED_LINK = [("geocode_precision", "r3-v7"), ("mp_route_id", "r3-v7")]


def test_a_d1_or_d2_cleared_link_is_never_restored_while_the_condition_holds():
    blank = row(900000701, mountain="Quillet Crag", lat=40.0, lon=-81.0, mp=900000750)
    rooted = row(900000710, mountain="Pellock Wall", state="CO", lat=39.0, lon=-105.5, mp=900000751)
    raw = {r.accident_id: r for r in (blank, rooted)}
    live = {900000701: (40.0, -81.0, "unknown"), 900000710: (39.0, -105.5, "region_fallback")}
    history = {900000701: R3_CLEARED_LINK, 900000710: R3_CLEARED_LINK}
    links = {900000701: None, 900000710: None}
    _, changes, _ = snapshot_fixes(raw, live, INDEX, NO_MP, history, links, LEVEL_ROUTES)
    assert sorted((c.accident_id, c.new_value) for c in changes if c.field == "mp_route_id") == [
        (900000701, None), (900000710, None)]
    # Once the route leaves the state root (a catalog repair), the d2 clear is undone from the snapshot.
    _, changes, _ = snapshot_fixes(raw, live, INDEX, NO_MP, history, links, frozenset())
    assert [(c.accident_id, c.new_value, c.method) for c in changes if c.field == "mp_route_id"] == [
        (900000701, None, geocode.NO_STATE_UNVERIFIED), (900000710, 900000751, geocode.LINK_RESTORED)]


def test_a_point_moved_by_another_rule_keeps_the_link_clear():
    blank = row(900000701, mountain="Quillet Crag", lat=40.0, lon=-81.0, mp=900000750)
    history = {900000701: [(LOCATION, "fixture")]}
    fixes, changes, _ = snapshot_fixes({900000701: blank}, {900000701: (41.0, -82.0, None)}, INDEX, NO_MP, history,
                                       {900000701: 900000750})
    assert (fixes[0].method, fixes[0].clear_route_link) == (geocode.MOVED_BY_OTHER_RULE, True)
    assert [(c.field, c.new_value) for c in changes if c.field == "mp_route_id"] == [("mp_route_id", None)]


@requires_pg
def test_r3_reads_the_reviewed_d3_state_for_a_blank_snapshot_state(monkeypatch):
    async def scenario(url: str) -> None:
        engine = create_async_engine(url)
        try:
            current = geocode.R3_VERSION
            monkeypatch.setattr(geocode, "R3_VERSION", "r3-v7")
            async with engine.begin() as conn:
                await run_r3(conn, argparse.Namespace(apply=True))
            monkeypatch.setattr(geocode, "R3_VERSION", current)
            async with engine.begin() as conn:
                # d3-states filled row 3's blank state (audited); the snapshot still holds the blank.
                await conn.execute(text("UPDATE accidents SET state = 'Alberta' WHERE accident_id = 3"))
                await conn.execute(text(
                    "INSERT INTO internal.accident_revisions (accident_id, field, old_value, new_value, method, "
                    "rule_version, run_id) VALUES (3, 'state', NULL, 'Alberta', 'owner_backfill', 'd3-state-v1', "
                    "gen_random_uuid()), (1, 'state', NULL, 'Alberta', 'owner_backfill', 'd3-state-v1', gen_random_uuid())"))
                dry = await run_r3(conn, argparse.Namespace(apply=False))
                # Only the backfilled row changes under the new version: the rest is as r3-v7 left it.
                assert dry["would_change_ids"] == [3]
                assert dry["would_change"] == {"country": 1, "geocode_method": 1, "geocode_precision": 1, "latlon": 1}
                await run_r3(conn, argparse.Namespace(apply=True))
            async with engine.connect() as conn:
                got = await _rows(conn, "SELECT accident_id, latitude, geocode_method, country FROM accidents "
                                        "WHERE accident_id IN (1, 3) ORDER BY 1")
                clean = await _rows(conn, "SELECT count(*) FROM accidents_clean WHERE accident_id = 3")
            # Row 1's snapshot state is set ('WA'), so a backfill revision never overrides it.
            assert got == [(1, 46.853, "gnis_summit", "US"), (3, None, "foreign_place", "CA")]
            assert clean == [(0,)]
        finally:
            await engine.dispose()

    with migrated_db(seed_sql=GEO_SEED) as name:
        asyncio.run(scenario(sa_url(name)))


def test_a_state_fix_replaces_a_stated_snapshot_state_and_a_backfill_never_does():
    raw = {i: row(i, state=st) for i, st in ((1, "Pennsylvania"), (2, None), (3, "  "), (4, "Kentucky"))}
    got = with_reviewed_states(raw, [
        (1, "New Jersey", "d3-state-fix-v1"), (2, "Alberta", "d3-state-v1"), (3, "Ohio", "d3-state-fix-v1"),
        (4, "Ohio", "d3-state-v1"), (5, "Utah", "d3-state-fix-v1"), (4, None, "d3-state-fix-v1"),
    ])
    assert {i: r.state for i, r in got.items()} == {1: "New Jersey", 2: "Alberta", 3: "Ohio", 4: "Kentucky"}
    assert raw[1].state == "Pennsylvania"


def test_r3v9_differs_from_r3v8_only_on_the_rows_a_state_fix_corrected():
    # r3-v8 read only blank-state backfills; r3-v9 also reads d3-state-fix. 900000503 named Oregon at a California
    # point (contradiction, point dropped); the owner corrected it to California, so it keeps the fallback point.
    raw = _state_rows()
    backfills = [(900000505, "AK", "d3-state-v1"), (900000504, "Oregon", "d3-state-v1")]
    fix = [(900000503, "California", "d3-state-fix-v1")]
    index = SummitIndex([GLIMMET])
    v8_rows = {i: r for i, r in raw.items()}
    for aid, state, _ in backfills:
        if not (v8_rows[aid].state or "").strip():
            v8_rows[aid] = replace(v8_rows[aid], state=state)
    v8, v8_changes = _state_fixes(v8_rows, index)
    v9, v9_changes = _state_fixes(with_reviewed_states(raw, backfills + fix), index)
    assert _state_fixes(with_reviewed_states(raw, backfills), index) == (v8, v8_changes)
    assert v8[900000503] == (None, "unknown", geocode.STATE_CONTRADICTION, "US")
    assert v9[900000503] == (KEEP, "region_fallback", "fallback_state", "US")
    assert {i: f for i, f in v9.items() if i != 900000503} == {i: f for i, f in v8.items() if i != 900000503}
    assert [c for c in v9_changes if c.accident_id != 900000503] == [c for c in v8_changes if c.accident_id != 900000503]


@requires_pg
def test_r3_rerun_reads_a_d3_state_fix_over_a_stated_snapshot_state(monkeypatch):
    async def scenario(url: str) -> None:
        engine = create_async_engine(url)
        try:
            current = geocode.R3_VERSION
            monkeypatch.setattr(geocode, "R3_VERSION", "r3-v8")
            async with engine.begin() as conn:
                await run_r3(conn, argparse.Namespace(apply=True))
            monkeypatch.setattr(geocode, "R3_VERSION", current)
            async with engine.begin() as conn:
                # With no correction recorded, the new version writes nothing over r3-v8's output.
                assert (await run_r3(conn, argparse.Namespace(apply=False)))["would_change_ids"] == []
                # d3-state-fix corrected row 2's recorded state (audited); the snapshot still holds the wrong one.
                await conn.execute(text("UPDATE accidents SET state = 'Colorado' WHERE accident_id = 2"))
                await conn.execute(text(
                    "INSERT INTO internal.accident_revisions (accident_id, field, old_value, new_value, method, "
                    "rule_version, run_id) VALUES (2, 'state', 'Argentina', 'Colorado', 'agent_correction', "
                    "'d3-state-fix-v1', gen_random_uuid())"))
                dry = await run_r3(conn, argparse.Namespace(apply=False))
                assert dry["would_change_ids"] == [2]
                await run_r3(conn, argparse.Namespace(apply=True))
            async with engine.begin() as conn:
                again = await run_r3(conn, argparse.Namespace(apply=False))
            async with engine.connect() as conn:
                got = await _rows(conn, "SELECT accident_id, latitude, longitude, country FROM accidents "
                                        "WHERE accident_id = 2")
            assert got == [(2, 40.0, -105.0, "US")]
            assert again["would_change_ids"] == []
        finally:
            await engine.dispose()

    with migrated_db(seed_sql=GEO_SEED) as name:
        asyncio.run(scenario(sa_url(name)))


@requires_pg
def test_d3_state_sql_returns_the_latest_revision_a_fix_after_a_backfill():
    async def scenario(url: str) -> None:
        engine = create_async_engine(url)
        try:
            async with engine.begin() as conn:
                await conn.execute(text(
                    "INSERT INTO internal.accident_revisions (accident_id, field, old_value, new_value, method, "
                    "rule_version, run_id) VALUES (3, 'state', NULL, 'Alberta', 'owner_backfill', 'd3-state-v1', "
                    "gen_random_uuid())"))
                await conn.execute(text(
                    "INSERT INTO internal.accident_revisions (accident_id, field, old_value, new_value, method, "
                    "rule_version, run_id) VALUES (3, 'state', 'Alberta', 'Montana', 'agent_correction', "
                    "'d3-state-fix-v1', gen_random_uuid())"))
                got = (await conn.execute(text(geocode.D3_STATE_SQL))).all()
                rows = await geocode.raw_geo_rows(conn)
            assert [tuple(r) for r in got] == [(3, "Montana", "d3-state-fix-v1")]
            assert rows[3].state == "Montana"
        finally:
            await engine.dispose()

    with migrated_db(seed_sql=GEO_SEED) as name:
        asyncio.run(scenario(sa_url(name)))


def test_a_foreign_row_never_has_its_snapshot_link_restored_and_a_us_row_still_does():
    # Owner, 2026-12-22: "'leave out' should mean no links too". Both rows had their link cleared by r3-v7 d1
    # (blank state); the D3 backfill then named a Canadian province for one and a US state for the other.
    canadian = row(900000770, mountain="Quillet Crag", state="British Columbia", lat=40.0, lon=-81.0, mp=900000750)
    ohio = row(900000771, mountain="Quillet Crag", state="OH", lat=40.0, lon=-81.0, mp=900000750)
    raw = {r.accident_id: r for r in (canadian, ohio)}
    live = {900000770: (40.0, -81.0, "unknown"), 900000771: (40.0, -81.0, "unknown")}
    history = {900000770: R3_CLEARED_LINK, 900000771: R3_CLEARED_LINK}
    fixes, changes, _ = snapshot_fixes(raw, live, INDEX, NO_MP, history, {900000770: None, 900000771: None})
    assert [(f.method, f.country, f.clear_route_link) for f in fixes] == [
        (geocode.FOREIGN_PLACE, "CA", True), ("route_link", "US", False)]
    assert [(c.accident_id, c.new_value, c.method) for c in changes if c.field == "mp_route_id"] == [
        (900000770, None, geocode.FOREIGN_PLACE), (900000771, 900000750, geocode.LINK_RESTORED)]


def test_a_foreign_row_loses_a_live_link_whoever_wrote_it_and_an_unlinked_one_proposes_nothing():
    unlinked = row(900000772, mountain="Synthetic Peak", state="Yukon", lat=60.7, lon=-135.0)
    assert not geocode_fix(unlinked, INDEX, set()).clear_route_link
    live = {900000772: (60.7, -135.0, None)}
    _, changes, _ = snapshot_fixes({900000772: unlinked}, live, INDEX, NO_MP, {}, {900000772: None})
    assert not any(c.field == "mp_route_id" for c in changes)
    # A link written after the snapshot (by another rule or by hand) goes too.
    fixes, changes, _ = snapshot_fixes({900000772: unlinked}, live, INDEX, NO_MP, {}, {900000772: 900000750})
    assert fixes[0].clear_route_link
    assert [(c.new_value, c.method) for c in changes if c.field == "mp_route_id"] == [(None, geocode.FOREIGN_PLACE)]
    linked = row(900000773, mountain="Synthetic Peak", state="Alberta", lat=51.0, lon=-115.0, mp=900000750)
    assert [(c.field, c.new_value) for c in changes_for(geocode_fix(linked, INDEX, set())) if c.field == "mp_route_id"] == [
        ("mp_route_id", None)]


LEFT_OUT_SEED = """
INSERT INTO mp_locations (mp_id, name, latitude, longitude) VALUES (900000900, 'Fixture Area', 44.0, -71.0);
INSERT INTO mp_routes (mp_route_id, name, location_id, type) VALUES (900000900, 'Fixture Line', 900000900, 'Trad');
INSERT INTO gnis_summits (gnis_id, name, name_key, state_code, lat, lon) VALUES
  (10, 'Mount Rainier', 'rainier', 'WA', 46.853, -121.76),
  (1423626, 'McKinley Peak', 'mckinley', 'AK', 61.0, -147.0);
INSERT INTO accidents (accident_id, source, source_id, mountain, state, latitude, longitude, mp_route_id) VALUES
  (11, 'AAC', 'a11', 'Quillet Crag', NULL, 40.0, -81.0, 900000900),
  (12, 'AAC', 'a12', 'Quillet Crag', NULL, 40.0, -81.0, 900000900),
  (13, 'AAC', 'a13', 'Synthetic Peak', 'British Columbia', 50.0, -120.0, 900000900),
  (14, 'AAC', 'a14', 'Synthetic Peak', 'British Columbia', 50.1, -120.1, NULL);
INSERT INTO internal.accidents_raw (accident_id, source, source_id, mountain, state, latitude, longitude, mp_route_id)
  SELECT accident_id, source, source_id, mountain, state, latitude, longitude, mp_route_id FROM accidents;
"""


@requires_pg
def test_r3_leaves_left_out_rows_with_no_link_audited_and_a_rerun_changes_nothing(monkeypatch):
    async def scenario(url: str) -> None:
        engine = create_async_engine(url)
        try:
            current = geocode.R3_VERSION
            monkeypatch.setattr(geocode, "R3_VERSION", "r3-v7")
            async with engine.begin() as conn:
                await run_r3(conn, argparse.Namespace(apply=True))
            monkeypatch.setattr(geocode, "R3_VERSION", current)
            async with engine.begin() as conn:
                # As r3-v7 (before this rule) left a foreign row: labelled, link kept.
                await conn.execute(text("UPDATE accidents SET mp_route_id = 900000900 WHERE accident_id = 13"))
                await conn.execute(text("DELETE FROM internal.accident_revisions WHERE accident_id = 13 "
                                        "AND field = 'mp_route_id'"))
                assert await _rows(conn, "SELECT accident_id, mp_route_id FROM accidents ORDER BY 1") == [
                    (11, None), (12, None), (13, 900000900), (14, None)]
                # d3-states fills 11 (Canadian) and 12 (US); a later write links 14.
                await conn.execute(text("UPDATE accidents SET state = CASE accident_id WHEN 11 THEN 'Alberta' "
                                        "ELSE 'OH' END WHERE accident_id IN (11, 12)"))
                await conn.execute(text(
                    "INSERT INTO internal.accident_revisions (accident_id, field, old_value, new_value, method, "
                    "rule_version, run_id) VALUES (11, 'state', NULL, 'Alberta', 'owner_backfill', 'd3-state-v1', "
                    "gen_random_uuid()), (12, 'state', NULL, 'OH', 'owner_backfill', 'd3-state-v1', gen_random_uuid())"))
                await conn.execute(text("UPDATE accidents SET mp_route_id = 900000900 WHERE accident_id = 14"))
                dry = await run_r3(conn, argparse.Namespace(apply=False))
                assert dry["links_cleared"] == {geocode.FOREIGN_PLACE: 3}
                first = await run_r3(conn, argparse.Namespace(apply=True))
            async with engine.begin() as conn:
                again = await run_r3(conn, argparse.Namespace(apply=True))
            async with engine.connect() as conn:
                got = await _rows(conn, "SELECT accident_id, mp_route_id, geocode_method, country FROM accidents ORDER BY 1")
                links = await _rows(conn, "SELECT accident_id, old_value, new_value, method FROM internal.accident_revisions "
                                          f"WHERE field = 'mp_route_id' AND rule_version = '{current}' ORDER BY 1")
            assert got == [(11, None, geocode.FOREIGN_PLACE, "CA"), (12, 900000900, "route_link", "US"),
                           (13, None, geocode.FOREIGN_PLACE, "CA"), (14, None, geocode.FOREIGN_PLACE, "CA")]
            # 11 was already unlinked (nothing to write); each clear keeps the old id, so it can be put back.
            assert links == [(12, None, "900000900", geocode.LINK_RESTORED), (13, "900000900", None, geocode.FOREIGN_PLACE),
                             (14, "900000900", None, geocode.FOREIGN_PLACE)]
            assert first["applied"] > 0 and again["applied"] == 0
        finally:
            await engine.dispose()

    with migrated_db(seed_sql=LEFT_OUT_SEED) as name:
        asyncio.run(scenario(sa_url(name)))
