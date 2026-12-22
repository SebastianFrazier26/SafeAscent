import argparse
import asyncio
import csv
from pathlib import Path

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from app.data.repair import dedupe
from app.data.repair.__main__ import STEPS
from tests.pgtest import migrated_db, requires_pg, sa_url

STORY, NPS_A, NPS_B, ELSEWHERE, OTHER = 900000011, 900000012, 900000013, 900000014, 900000015

# The story row is month-dated with a trusted crag point in CA; the two park-service rows are a
# same-day pair with no point and a WY state, so R5 scores them (r5-v4) but never the story against
# either: the shape of the 2026-12-22 four. ELSEWHERE was marked outside R5; OTHER is an
# unrelated row for the contradiction case.
SEED = f"""
INSERT INTO accidents (accident_id, source, source_id, date, latitude, longitude, accident_type, injury_severity,
                       mountain, state, description, date_precision, geocode_precision, activity) VALUES
  ({STORY}, 'AAC', 's1', '2018-06-15', 37.73, -119.63, 'fall', 'fatal', 'Fixture Wall', 'CA',
   'two climbers fell and both died', 'month', 'crag', 'rock_climbing'),
  ({NPS_A}, 'NPS', '1', '2018-06-02', NULL, NULL, 'fall', 'fatal', 'Sample National Park', 'WY',
   'Climbing - Fall', 'day', 'unknown', 'rock_climbing'),
  ({NPS_B}, 'NPS', '2', '2018-06-02', NULL, NULL, 'fall', 'fatal', 'Sample National Park', 'WY',
   'Climbing - Fall', 'day', 'unknown', 'rock_climbing'),
  ({ELSEWHERE}, 'AAC', 's4', '2018-06-15', 37.73, -119.63, 'fall', 'fatal', 'Fixture Wall', 'CA',
   'another story', 'month', 'crag', 'rock_climbing'),
  ({OTHER}, 'AAC', 's5', '2019-01-15', 40.0, -105.0, 'fall', 'fatal', 'Other Peak', 'CO',
   'unrelated story', 'month', 'crag', 'rock_climbing');
UPDATE accidents SET is_canonical = false WHERE accident_id = {ELSEWHERE};
INSERT INTO source_ingest_log (run_id, source, status) VALUES
  (gen_random_uuid(), 'repair:r3', 'ok'), (gen_random_uuid(), 'repair:r4', 'ok');
"""

GROUPS_SQL = f"SELECT accident_id, incident_group_id, is_canonical FROM accidents WHERE accident_id <= {NPS_B} ORDER BY 1"
DECISIONS_SQL = "SELECT low_id, high_id, decision, decided_by, rule_version FROM internal.duplicate_decisions ORDER BY 1, 2"


def _args(**kw) -> argparse.Namespace:
    return argparse.Namespace(**({"apply": False, "out": None, "overwrite": False, "review_file": None} | kw))


def _file(path, rows: list[tuple[object, object, str, str]]):
    with path.open("w", newline="", encoding="utf-8") as fh:
        writer = csv.writer(fh)
        writer.writerow(["low_id", "high_id", "decision", "reason"])
        writer.writerows(rows)
    return str(path)


async def _all(conn, sql: str) -> list[tuple]:
    return [tuple(x) for x in await conn.execute(text(sql))]


def test_cli_registers_the_owner_merge_step():
    assert STEPS["r5-owner-merge"] is dedupe.run_r5_owner_merge


@pytest.mark.parametrize(("row", "message"), [
    ((1, 2, "distinct", "x"), "decision must be merge"),
    ((1, 2, "", "x"), "decision must be merge"),
    ((2, 1, "merge", "x"), "low < high"),
    ((1, 2, "merge", " "), "reason is blank"),
])
def test_the_file_holds_merges_with_a_reason_only(tmp_path, row, message):
    with pytest.raises(ValueError, match=message):
        dedupe.read_unscored_merges(_path(tmp_path, [row]))


def _path(tmp_path, rows):
    return Path(_file(tmp_path / "f.csv", rows))


def test_a_duplicate_pair_is_refused(tmp_path):
    with pytest.raises(ValueError, match="duplicate pair"):
        dedupe.read_unscored_merges(_path(tmp_path, [(1, 2, "merge", "a"), (1, 2, "merge", "b")]))


@requires_pg
def test_owner_merges_of_unscored_pairs_are_recorded_once_and_merge_on_the_next_r5(tmp_path):
    good = _file(tmp_path / "good.csv", [(STORY, NPS_A, "merge", "same accident"), (STORY, NPS_B, "Merge", "same")])

    async def scenario(url: str) -> None:
        engine = create_async_engine(url)
        try:
            async with engine.begin() as conn:
                # The same-day pair is merged by r5-v4; the story stays apart, as on production.
                await dedupe.run_r5(conn, _args(apply=True))
                assert await _all(conn, GROUPS_SQL) == [(STORY, None, True), (NPS_A, NPS_A, True), (NPS_B, NPS_A, False)]
            async with engine.connect() as conn:
                dry = await dedupe.run_r5_owner_merge(conn, _args(review_file=good))
                assert await _all(conn, "SELECT count(*) FROM internal.duplicate_decisions WHERE decided_by = 'owner'") == [(0,)]
            assert dry["mode"] == "dry_run" and dry["imported"] == 2
            # The day-dated park-service row stays the head.
            assert dry["heads"] == {str(STORY): NPS_A, str(NPS_A): NPS_A, str(NPS_B): NPS_A}

            async with engine.begin() as conn:
                applied = await dedupe.run_r5_owner_merge(conn, _args(review_file=good, apply=True))
            async with engine.begin() as conn:
                again = await dedupe.run_r5_owner_merge(conn, _args(review_file=good, apply=True))
            assert applied["imported"] == 2 and (again["imported"], again["unchanged"]) == (0, 2)
            async with engine.begin() as conn:
                decisions = await _all(conn, DECISIONS_SQL)
                run = await dedupe.run_r5(conn, _args(apply=True))
                groups = await _all(conn, GROUPS_SQL)
            assert [d for d in decisions if d[0] == STORY] == [
                (STORY, NPS_A, "merge", "owner", "r5-v4-unscored"), (STORY, NPS_B, "merge", "owner", "r5-v4-unscored"),
            ]
            assert run["review_pending"] == 0
            assert groups == [(STORY, NPS_A, False), (NPS_A, NPS_A, True), (NPS_B, NPS_A, False)]

            # r5-import now accepts the pair (it is an owner decision), so a later answer has a path.
            async with engine.connect() as conn:
                same = await dedupe.run_r5_import(
                    conn, _args(review_file=_import_file(tmp_path, [(STORY, NPS_A, "merge")])))
            assert same["imported"] == 0
        finally:
            await engine.dispose()

    with migrated_db(seed_sql=SEED) as name:
        asyncio.run(scenario(sa_url(name)))


def _import_file(tmp_path, rows):
    path = tmp_path / "import.csv"
    with path.open("w", newline="", encoding="utf-8") as fh:
        writer = csv.writer(fh)
        writer.writerow(["low_id", "high_id", "score", "decision"])
        for lo, hi, d in rows:
            writer.writerow([lo, hi, 0.5, d])
    return str(path)


@requires_pg
def test_scored_missing_foreign_and_contradicting_pairs_are_refused(tmp_path):
    async def scenario(url: str) -> None:
        engine = create_async_engine(url)
        try:
            async with engine.connect() as conn:
                with pytest.raises(ValueError, match="scored by R5, use r5-import"):
                    await dedupe.run_r5_owner_merge(conn, _args(review_file=_file(
                        tmp_path / "a.csv", [(NPS_A, NPS_B, "merge", "same day")])))
                with pytest.raises(ValueError, match=r"not found: \[900000099\]"):
                    await dedupe.run_r5_owner_merge(conn, _args(review_file=_file(
                        tmp_path / "b.csv", [(STORY, 900000099, "merge", "x")])))
                with pytest.raises(ValueError, match=rf"R5 does not own.*{ELSEWHERE}"):
                    await dedupe.run_r5_owner_merge(conn, _args(review_file=_file(
                        tmp_path / "c.csv", [(NPS_A, ELSEWHERE, "merge", "x")])))
                with pytest.raises(SystemExit, match="needs --review-file"):
                    await dedupe.run_r5_owner_merge(conn, _args())

            async with engine.begin() as conn:
                await conn.execute(text(
                    "INSERT INTO internal.duplicate_decisions (low_id, high_id, score, decision, decided_by, rule_version) "
                    f"VALUES ({STORY}, {NPS_A}, 0.4, 'distinct', 'owner', 'r5-v3')"))
            flip = _file(tmp_path / "d.csv", [(STORY, NPS_A, "merge", "same accident")])
            async with engine.connect() as conn:
                with pytest.raises(ValueError, match="owner 'distinct'.*--overwrite"):
                    await dedupe.run_r5_owner_merge(conn, _args(review_file=flip))
            # STORY-NPS_B would join STORY to NPS_A through the same-day pair, against the owner's distinct.
            async with engine.connect() as conn:
                await conn.execute(text(
                    "INSERT INTO internal.duplicate_decisions (low_id, high_id, score, decision, decided_by, rule_version) "
                    f"VALUES ({NPS_A}, {NPS_B}, 1.0, 'merge', 'owner', 'r5-v4')"))
                with pytest.raises(ValueError, match="owner decisions contradict"):
                    await dedupe.run_r5_owner_merge(conn, _args(review_file=_file(
                        tmp_path / "e.csv", [(STORY, NPS_B, "merge", "x")])))
                await conn.rollback()
            async with engine.begin() as conn:
                out = await dedupe.run_r5_owner_merge(conn, _args(review_file=flip, overwrite=True, apply=True))
                got = await _all(conn, f"SELECT decision, rule_version FROM internal.duplicate_decisions WHERE low_id = {STORY}")
            assert out["overwritten"] == [f"{STORY}-{NPS_A}: distinct->merge"]
            assert got == [("merge", "r5-v4-unscored")]
        finally:
            await engine.dispose()

    with migrated_db(seed_sql=SEED) as name:
        asyncio.run(scenario(sa_url(name)))
