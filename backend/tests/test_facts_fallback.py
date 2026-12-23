import argparse
import asyncio

from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from app.data.repair import facts_fallback
from app.data.repair.__main__ import STEPS
from app.data.repair.facts_fallback import RULE_VERSION, FactsPoint, relabel_changes, run_r11_fallback
from tests.pgtest import migrated_db, requires_pg, sa_url

POINT = {(37.865, -119.538)}


def _row(aid, lat=37.8651, lon=-119.5383, precision="park_centroid", tz=None, route=None):
    return FactsPoint(aid, lat, lon, precision, tz, route)


def test_step_is_registered():
    assert STEPS["r11-fallback"] is facts_fallback.run_r11_fallback


def test_only_trusted_labels_at_a_fallback_point_are_relabelled():
    rows = [
        _row(1),
        _row(2, precision="crag"),
        _row(3, precision="region_fallback"),
        _row(4, precision="unknown"),
        _row(5, lat=37.87, lon=-119.54),
        _row(6, lat=37.8654, lon=-119.5376),  # rounds onto the point
    ]
    changes, skipped = relabel_changes(rows, POINT, {})
    assert [(c.accident_id, c.field, c.new_value) for c in changes] == [
        (1, "geocode_precision", "region_fallback"), (2, "geocode_precision", "region_fallback"),
        (6, "geocode_precision", "region_fallback"),
    ]
    assert not skipped


def test_a_label_another_rule_set_is_left_alone_but_its_own_is_not():
    changes, skipped = relabel_changes([_row(1), _row(2)], POINT, {1: {"r3-review-v1"}, 2: {RULE_VERSION}})
    assert [c.accident_id for c in changes] == [2]
    assert skipped == {"labelled_elsewhere": 1}


SEED = """
INSERT INTO accidents (accident_id, source, source_id, state, latitude, longitude, geocode_precision, geocode_method, tz)
VALUES
  (900000001, 'NPS', 'old-1', 'CA', 37.865, -119.538, 'region_fallback', 'fallback_state', NULL),
  (900000002, 'NPS', 'new-1', 'CA', 37.8651, -119.5383, 'park_centroid', 'facts_csv', NULL),
  (900000003, 'NPS', 'new-2', 'CA', 37.8651, -119.5383, 'park_centroid', 'facts_csv', 'America/Los_Angeles'),
  (900000004, 'NPS', 'new-3', 'CO', 40.25, -105.6, 'park_centroid', 'facts_csv', NULL),
  (900000005, 'AAC', 'old-2', 'CA', 37.8651, -119.5383, 'park_centroid', 'nps_source', NULL);
"""


@requires_pg
def test_dry_run_apply_rerun():
    async def scenario(url):
        engine = create_async_engine(url)
        try:
            out = []
            for apply in (False, True, False, True):
                async with engine.begin() as conn:
                    out.append(await run_r11_fallback(conn, argparse.Namespace(apply=apply)))
            async with engine.begin() as conn:
                labels = (await conn.execute(text(
                    "SELECT accident_id, geocode_precision, geocode_method FROM accidents ORDER BY 1"))).all()
                revs = (await conn.execute(text(
                    "SELECT accident_id, field, old_value, new_value, rule_version FROM internal.accident_revisions "
                    "ORDER BY accident_id"))).all()
            return out, [tuple(r) for r in labels], [tuple(r) for r in revs]
        finally:
            await engine.dispose()

    with migrated_db(seed_sql=SEED) as name:
        (dry, applied, dry_again, reapplied), labels, revs = asyncio.run(scenario(sa_url(name)))
    assert dry["mode"] == "dry_run"
    assert dry["would_change_ids"] == [900000002, 900000003]
    assert dry["tz_held_ids"] == [900000003] and dry["route_held_ids"] == []
    assert applied["applied"] == 2
    # Relabelled rows are no longer trusted, so a rerun proposes nothing at all.
    assert (dry_again["proposed_total"], dry_again["would_change_ids"]) == (0, [])
    assert (reapplied["proposed_total"], reapplied["applied"]) == (0, 0)
    assert labels == [
        (900000001, "region_fallback", "fallback_state"), (900000002, "region_fallback", "facts_csv"),
        (900000003, "region_fallback", "facts_csv"), (900000004, "park_centroid", "facts_csv"),
        (900000005, "park_centroid", "nps_source"),
    ]
    assert revs == [
        (900000002, "geocode_precision", "park_centroid", "region_fallback", RULE_VERSION),
        (900000003, "geocode_precision", "park_centroid", "region_fallback", RULE_VERSION),
    ]
