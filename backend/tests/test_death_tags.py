import argparse
import asyncio
import csv
from pathlib import Path

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from app.data.repair import death_tags
from app.data.repair.__main__ import STEPS
from tests.pgtest import migrated_db, requires_pg, sa_url

COLUMNS = ["accident_id", "source", "verdict", "deaths_stated", "quote", "owner_check", "owner_deaths"]

# 900000021: a lone AAC record. 900000022 heads a group with its park-service record 900000023.
# 900000024: an avalanche-centre record the agent called unclear.
SEED = """
INSERT INTO accidents (accident_id, source, source_id, injury_severity, incident_group_id, is_canonical,
  activity_class, country, date_precision) VALUES
  (900000021, 'AAC', 'a1', 'fatal', NULL, true, 'climbing', 'US', 'month'),
  (900000022, 'AAC', 'a2', 'fatal', 900000022, true, 'climbing', 'US', 'month'),
  (900000023, 'NPS', '1', 'fatal', 900000022, false, 'climbing', 'US', 'day'),
  (900000024, 'avalanche.org', NULL, 'fatal', NULL, true, 'climbing', 'US', 'day');
"""
TAGS_SQL = "SELECT accident_id, deaths, decided_by, rule_version FROM internal.story_death_tags ORDER BY 1"


def _file(path: Path, rows: list[dict[str, object]]) -> str:
    with path.open("w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=COLUMNS)
        writer.writeheader()
        for row in rows:
            writer.writerow({"source": "aac", "quote": "q", "owner_deaths": ""} | row)
    return str(path)


def _row(i, verdict, deaths, check, owner_deaths=""):
    return {"accident_id": i, "verdict": verdict, "deaths_stated": deaths, "owner_check": check,
            "owner_deaths": owner_deaths}


def _args(**kw) -> argparse.Namespace:
    return argparse.Namespace(**({"apply": False, "overwrite": False, "review_file": None} | kw))


def test_cli_registers_the_step():
    assert STEPS["mf-tags-import"] is death_tags.run_mf_tags_import


@pytest.mark.parametrize(("row", "message"), [
    (_row(1, "tag", 2, ""), "owner_check must be one of"),
    (_row(1, "unclear", 3, "ok"), "unclear verdict needs owner_check tag or no"),
    (_row(1, "maybe", 3, "ok"), "verdict must be one of"),
    (_row(1, "tag", 1, "ok"), "a tag needs 2 or more deaths"),
    (_row(1, "unclear", "", "tag"), "a tag needs 2 or more deaths"),
    (_row(1, "tag", "two", "ok"), "deaths_stated must be a whole number"),
])
def test_a_row_without_a_clear_owner_answer_fails_the_file(tmp_path, row, message):
    with pytest.raises(ValueError, match=message):
        death_tags.read_rulings(Path(_file(tmp_path / "t.csv", [row])))


def test_owner_answers_decide_and_owner_deaths_override(tmp_path):
    got = death_tags.read_rulings(Path(_file(tmp_path / "t.csv", [
        _row(1, "tag", 2, "ok"), _row(2, "tag", 2, "no"), _row(3, "unclear", 4, "tag"),
        _row(4, "no", 1, "tag", owner_deaths=2), _row(5, "no", 1, "ok"),
    ])))
    assert [(r.accident_id, r.tag, r.deaths) for r in got.values()] == [
        (1, True, 2), (2, False, None), (3, True, 4), (4, True, 2), (5, False, None)]


@requires_pg
def test_dry_run_previews_apply_writes_once_and_changes_need_overwrite(tmp_path):
    good = _file(tmp_path / "good.csv", [
        _row(900000021, "tag", 2, "ok"), _row(900000022, "tag", 2, "ok"), _row(900000024, "unclear", 3, "no"),
    ])

    async def scenario(url: str) -> None:
        engine = create_async_engine(url)
        try:
            async with engine.begin() as conn:
                dry = await death_tags.run_mf_tags_import(conn, _args(review_file=good))
                assert [tuple(r) for r in await conn.execute(text(TAGS_SQL))] == []
            assert (dry["multi_fatal_before"], dry["multi_fatal_after"]) == (0, 2)
            assert (dry["tag"], dry["no"], dry["inserted"]) == (2, 1, 2)

            async with engine.begin() as conn:
                applied = await death_tags.run_mf_tags_import(conn, _args(review_file=good, apply=True))
            async with engine.begin() as conn:
                again = await death_tags.run_mf_tags_import(conn, _args(review_file=good, apply=True))
                tags = [tuple(r) for r in await conn.execute(text(TAGS_SQL))]
            assert applied["multi_fatal_after"] == 2 and (again["inserted"], again["unchanged"]) == (0, 2)
            assert tags == [(900000021, 2, "owner", "mf-tags-v1"), (900000022, 2, "owner", "mf-tags-v1")]

            changed = _file(tmp_path / "changed.csv", [_row(900000021, "tag", 2, "tag", owner_deaths=3),
                                                       _row(900000022, "tag", 2, "no")])
            async with engine.begin() as conn:
                with pytest.raises(ValueError, match="1 tag\\(s\\) would change and 1 be removed"):
                    await death_tags.run_mf_tags_import(conn, _args(review_file=changed, apply=True))
            async with engine.begin() as conn:
                out = await death_tags.run_mf_tags_import(conn, _args(review_file=changed, apply=True, overwrite=True))
                tags = [tuple(r) for r in await conn.execute(text(TAGS_SQL))]
            assert (out["updated"], out["removed"]) == ([900000021], [900000022])
            assert tags == [(900000021, 3, "owner", "mf-tags-v1")]
            assert out["multi_fatal_after"] == 1
        finally:
            await engine.dispose()

    with migrated_db(seed_sql=SEED) as name:
        asyncio.run(scenario(sa_url(name)))


@requires_pg
def test_missing_ids_and_park_service_records_are_refused(tmp_path):
    async def scenario(url: str) -> None:
        engine = create_async_engine(url)
        try:
            async with engine.begin() as conn:
                with pytest.raises(ValueError, match="not found: \\[900000099\\]"):
                    await death_tags.run_mf_tags_import(conn, _args(review_file=_file(
                        tmp_path / "a.csv", [_row(900000099, "tag", 2, "ok")])))
                with pytest.raises(ValueError, match="not a story record"):
                    await death_tags.run_mf_tags_import(conn, _args(review_file=_file(
                        tmp_path / "b.csv", [_row(900000023, "tag", 2, "ok")])))
                with pytest.raises(SystemExit, match="needs --review-file"):
                    await death_tags.run_mf_tags_import(conn, _args())
        finally:
            await engine.dispose()

    with migrated_db(seed_sql=SEED) as name:
        asyncio.run(scenario(sa_url(name)))
