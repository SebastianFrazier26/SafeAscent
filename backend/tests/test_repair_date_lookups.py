import argparse
import asyncio
import csv
from datetime import date
from pathlib import Path

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from app.data.repair.__main__ import STEPS
from app.data.repair.date_lookups import (
    LiveRow,
    LookupRow,
    changes_for,
    held_by_lookups,
    judge,
    mid_month_changes,
    read_lookups,
    run_r2l,
    run_r2m,
)
from app.data.repair.dates import run_r2r1
from app.pipelines.validate import ValidationReport
from tests.pgtest import migrated_db, requires_pg, sa_url

HEADER = ["source_id", "internal_id", "stored_date", "precision", "found_day", "confidence", "source_type",
          "source_url", "batch", "note", "round"]


def _csv(path: Path, rows: list[dict[str, str]]) -> Path:
    with path.open("w", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=HEADER)
        w.writeheader()
        for r in rows:
            w.writerow({k: "" for k in HEADER} | r)
    return path


def _lk(found: date | None = date(2010, 6, 3), confidence: str = "exact", *, source_id: str = "101",
        stored: date | None = date(2010, 6, 15), flags: frozenset[str] = frozenset(), source_type: str = "nps") -> LookupRow:
    return LookupRow(2, 101, source_id, stored, found, confidence, source_type, "", "", flags)


def _live(stored: date | None = date(2010, 6, 15), precision: str | None = "month", *, year: int | None = 2010,
          lo: int | None = None, hi: int | None = None, raw: date | None = None, aac: bool = True) -> LiveRow:
    return LiveRow(101, "101", aac, stored, year, lo, hi, precision, raw or stored)


def test_read_lookups_parses_flags_and_refuses_malformed_rows(tmp_path):
    good = _csv(tmp_path / "a.csv", [
        {"source_id": "101", "internal_id": "101", "stored_date": "2010-06-15", "found_day": "2010-06-03",
         "confidence": "likely", "source_type": "news", "note": "shared_event"},
        {"source_id": "x", "internal_id": "", "confidence": "unsearched"},
    ])
    first, second = read_lookups(good)
    assert (first.accident_id, first.found_day, first.confidence, first.flags) == (
        101, date(2010, 6, 3), "likely", frozenset({"shared_event"}))
    assert (second.accident_id, second.found_day) == (None, None)
    bad = [
        ({"internal_id": "1", "confidence": "maybe"}, "confidence"),
        ({"internal_id": "1", "confidence": "exact"}, "found_day needs"),
        ({"internal_id": "1", "confidence": "none", "found_day": "2010-01-01"}, "found_day needs"),
        ({"internal_id": "1", "confidence": "exact", "found_day": "2010-13-01"}, "YYYY-MM-DD"),
        ({"internal_id": "1", "confidence": "none", "source_type": "a b; c"}, "plain token"),
        ({"internal_id": "1a", "confidence": "none"}, "internal_id"),
    ]
    for i, (row, match) in enumerate(bad):
        with pytest.raises(ValueError, match=match):
            read_lookups(_csv(tmp_path / f"b{i}.csv", [row]))
    with pytest.raises(ValueError, match="duplicate"):
        read_lookups(_csv(tmp_path / "dup.csv", [{"internal_id": "1", "confidence": "none"}] * 2))


JUL1, RAW = date(2010, 7, 1), date(2023, 4, 2)


@pytest.mark.parametrize(
    ("lookup", "live", "expected"),
    [
        (_lk(), _live(), ("apply", "exact")),
        (_lk(confidence="likely"), _live(), ("apply", "likely")),
        (_lk(found=None, confidence="none"), _live(), ("skip", "no_day")),
        (_lk(found=None, confidence="none", flags=frozenset({"candidate_in_note"})), _live(),
         ("review", "candidate_in_note")),
        # Flagged rows go to the owner whether or not a day was found.
        (_lk(flags=frozenset({"shared_event"})), _live(), ("review", "shared_event")),
        (_lk(found=None, confidence="none", flags=frozenset({"year_check"})), _live(), ("review", "year_check")),
        (_lk(), None, ("review", "not_found")),
        (_lk(), _live(aac=False), ("review", "not_aac")),
        (_lk(source_id="999"), _live(), ("review", "source_id_mismatch")),
        (_lk(found=date(2010, 7, 3)), _live(), ("review", "month_contradiction")),
        (_lk(found=date(2011, 6, 3)), _live(), ("review", "month_contradiction")),
        (_lk(), _live(date(2010, 6, 3), "day"), ("skip", "already_day")),
        (_lk(), _live(date(2010, 6, 4), "day"), ("review", "day_differs")),
        (_lk(), _live(precision=None), ("review", "precision_unset")),
        (_lk(stored=date(2009, 6, 15)), _live(), ("review", "stored_date_changed")),
        # The lookup may have been made against the snapshot date R1 later moved.
        (_lk(stored=date(2023, 6, 15)), _live(raw=date(2023, 6, 15)), ("apply", "exact")),
        # Year rows: R1's range when it left one, else the stored year; the month is free.
        (_lk(found=date(2009, 2, 3), stored=JUL1), _live(JUL1, "year", lo=2009, hi=2010), ("apply", "exact")),
        (_lk(found=date(2008, 2, 3), stored=JUL1), _live(JUL1, "year", lo=2009, hi=2010), ("review", "outside_r1_range")),
        (_lk(found=date(2010, 2, 3), stored=JUL1), _live(JUL1, "year"), ("apply", "exact")),
        (_lk(found=date(2009, 2, 3), stored=JUL1), _live(JUL1, "year"), ("review", "year_contradiction")),
        # Unknown rows only inside R1's range; their lookup was made against the snapshot date.
        (_lk(found=date(2009, 2, 3), stored=RAW), _live(None, "unknown", year=None, lo=2008, hi=2010, raw=RAW),
         ("apply", "exact")),
        (_lk(found=date(2009, 2, 3), stored=RAW), _live(None, "unknown", year=None, raw=RAW),
         ("review", "unknown_without_range")),
        # A found day with no stored date to check against is refused, never written.
        (_lk(stored=None), _live(), ("review", "no_stored_date")),
        (_lk(found=None, confidence="none", stored=None), _live(), ("skip", "no_day")),
    ],
)
def test_judge(lookup, live, expected):
    v = judge(lookup, live)
    assert (v.kind, v.reason) == expected


def test_judge_never_redecides_an_owner_or_other_rule_date():
    assert judge(_lk(), _live(), decided_elsewhere=True).reason == "decided_elsewhere"


def test_changes_write_the_day_tag_first_and_collapse_r1_range():
    live = LiveRow(7, "7", True, None, None, 2008, 2010, "unknown", None)
    lk = LookupRow(2, 7, "7", None, date(2009, 2, 3), "likely", "", "", "", frozenset())
    changes = changes_for(lk, live, excluded_reason="year_unverified", may_lift=True)
    assert [(c.field, c.new_value) for c in changes] == [
        ("date_confidence", "likely"), ("date", date(2009, 2, 3)), ("date_precision", "day"), ("year", 2009),
        ("year_lo", 2009), ("year_hi", 2009), ("year_source", "date_lookup"), ("excluded_reason", None),
    ]
    assert {c.method for c in changes} == {"r2l-lookup:unspecified"}
    kept = changes_for(lk, live, excluded_reason="year_unverified", may_lift=False)
    assert "excluded_reason" not in {c.field for c in kept}
    other = changes_for(lk, live, excluded_reason="non_climbing", may_lift=True)
    assert "excluded_reason" not in {c.field for c in other}


def test_a_month_row_changes_only_day_precision_and_tag():
    changes = changes_for(_lk(), _live(), excluded_reason=None, may_lift=True)
    assert [c.field for c in changes] == ["date_confidence", "date", "date_precision"]
    assert changes[0].method == "r2l-lookup:nps"


def test_mid_month_tags_only_untagged_aac_month_rows_and_moves_odd_days_to_the_15th():
    def r(a, source="AAC", d=date(2010, 6, 15), precision="month", tag=None, sid=None):
        return {"accident_id": a, "source": source, "source_id": sid or str(a), "date": d,
                "date_precision": precision, "date_confidence": tag}

    rows = [
        r(1),
        r(2, d=date(2010, 6, 1)),
        r(3, tag="assumed_mid_month"),
        r(4, precision="day"),
        r(5, source="NPS"),
        r(6, d=date(2010, 7, 15), precision="year"),
        r(7),
        r(8, d=None),
        r(9),
        r(10, d=date(2025, 7, 1), sid="13201217690"),
    ]
    report = ValidationReport("t")
    changes, already = mid_month_changes(rows, {7}, report, ({9}, {"13201217690"}))
    assert [(c.accident_id, c.field, c.new_value, c.method) for c in changes] == [
        (1, "date_confidence", "assumed_mid_month", "r2m-mid-month"),
        (2, "date", date(2010, 6, 15), "r2m-to-15th"),
        (2, "date_confidence", "assumed_mid_month", "r2m-mid-month"),
        # Held for the remaining lookups: moved to the 15th, not tagged (matched by source id too).
        (10, "date", date(2025, 7, 15), "r2m-to-15th"),
    ]
    assert already == 1
    assert dict(report.quarantined) == {"decided_elsewhere": 1, "no_date": 1, "held_unsearched": 2}


def test_held_by_lookups_lists_only_unsearched_rows():
    rows = [LookupRow(2, 5, "5", None, None, "unsearched", "", "", "", frozenset()),
            LookupRow(3, None, "X9", None, None, "unsearched", "", "", "", frozenset()),
            LookupRow(4, 6, "6", None, None, "none", "", "", "", frozenset())]
    assert held_by_lookups(rows) == ({5}, {"5", "x9"})


def test_cli_registers_the_lookup_steps():
    assert {"r2l", "r2l-export", "r2m"} <= set(STEPS)


SEED = "\n".join([
    "INSERT INTO accidents (accident_id, source, source_id, date, year) VALUES "
    "(101, 'AAC', '101', '2010-06-15', 2010), (102, 'AAC', '102', '2011-07-01', 2011), "
    "(103, 'AAC', '103', '2012-03-15', 2012), (104, 'AAC', '104', '2013-08-15', 2013), "
    "(105, 'AAC', '105', '2014-09-15', 2014), (106, 'AAC', '106', '2015-02-15', 2015), "
    "(107, 'NPS', 'n1', '2016-05-04', 2016), (108, 'AAC', '108', '2016-05-15', 2016), "
    "(109, 'AAC', '109', '2017-06-15', 2017);",
    "INSERT INTO internal.accidents_raw (accident_id, source, source_id, date, year) "
    "SELECT accident_id, source, source_id, date, year FROM accidents;",
    # An R11 row loaded after the snapshot, stored on the 1st (as 5047/5070).
    "INSERT INTO accidents (accident_id, source, source_id, date, year, date_precision) VALUES "
    "(110, 'AAC', '13201217688', '2025-04-01', 2025, 'month');",
])


def _ns(**kw: object) -> argparse.Namespace:
    return argparse.Namespace(**({"apply": False, "out": None, "overwrite": False, "review_file": None} | kw))


def _lookup_csv(path: Path) -> Path:
    return _csv(path, [
        {"source_id": "101", "internal_id": "101", "stored_date": "2010-06-15", "found_day": "2010-06-03",
         "confidence": "exact", "source_type": "nps_report", "source_url": "https://example.org/a"},
        {"source_id": "102", "internal_id": "102", "stored_date": "2011-07-01", "found_day": "2011-02-20",
         "confidence": "likely", "source_type": "news"},
        {"source_id": "103", "internal_id": "103", "stored_date": "2012-03-15", "found_day": "2012-04-03",
         "confidence": "exact", "source_type": "news"},
        {"source_id": "104", "internal_id": "104", "stored_date": "2013-08-15", "found_day": "2013-08-20",
         "confidence": "likely", "source_type": "sar"},
        {"source_id": "105", "internal_id": "105", "stored_date": "2014-09-15", "confidence": "none"},
        {"source_id": "106", "internal_id": "106", "stored_date": "2015-02-15", "found_day": "2015-02-11",
         "confidence": "exact", "note": "shared_event"},
        {"source_id": "108", "internal_id": "108", "stored_date": "2016-05-15", "found_day": "2016-05-09",
         "confidence": "exact"},
        {"source_id": "109", "internal_id": "109", "stored_date": "2017-06-15", "confidence": "unsearched"},
    ])


async def _one(conn, sql: str) -> tuple[object, ...]:
    return tuple((await conn.execute(text(sql))).one())


@requires_pg
def test_r2l_then_r2m_end_to_end(tmp_path):
    lookups = _lookup_csv(tmp_path / "lookups.csv")

    async def scenario(url: str) -> None:
        engine = create_async_engine(url)
        try:
            async with engine.begin() as conn:
                await run_r2r1(conn, _ns(apply=True))
                # An owner decision on a date field is never re-made.
                await conn.execute(text(
                    "INSERT INTO internal.accident_revisions (accident_id, field, old_value, new_value, method, "
                    "rule_version, run_id) VALUES (108, 'date', '2016-05-15', '2016-05-15', 'owner', 'owner-x', "
                    "gen_random_uuid())"))
            async with engine.connect() as conn:
                with pytest.raises(SystemExit, match="apply r2l"):
                    await run_r2m(conn, _ns(review_file=str(lookups)))
                dry = await run_r2l(conn, _ns(review_file=str(lookups)))
            assert dry["r2l"]["mode"] == "dry_run"
            assert dry["dated"] == {"exact": 1, "likely": 2}
            assert dry["owner_review"] == 3
            assert dry["verdicts"]["review"] == {"decided_elsewhere": 1, "month_contradiction": 1, "shared_event": 1}
            async with engine.connect() as conn:
                assert await _one(conn, "SELECT count(*) FROM internal.accident_revisions WHERE rule_version = "
                                        "'r2-lookup-v1'") == (0,)
            async with engine.begin() as conn:
                first = await run_r2l(conn, _ns(apply=True, review_file=str(lookups)))
            assert first["r2l"]["applied"] > 0
            cols = "date, date_precision, date_confidence, year"
            async with engine.connect() as conn:
                assert await _one(conn, f"SELECT {cols} FROM accidents WHERE accident_id = 101") == (
                    date(2010, 6, 3), "day", "exact", 2010.0)
                assert await _one(conn, f"SELECT {cols} FROM accidents WHERE accident_id = 102") == (
                    date(2011, 2, 20), "day", "likely", 2011.0)
                assert await _one(conn, f"SELECT {cols} FROM accidents WHERE accident_id = 103") == (
                    date(2012, 3, 15), "month", None, 2012.0)
                audit = (await conn.execute(text(
                    "SELECT field, old_value, new_value, method FROM internal.accident_revisions "
                    "WHERE rule_version = 'r2-lookup-v1' AND accident_id = 101 ORDER BY field"))).all()
                assert [tuple(r) for r in audit] == [
                    ("date", "2010-06-15", "2010-06-03", "r2l-lookup:nps_report"),
                    ("date_confidence", None, "exact", "r2l-lookup:nps_report"),
                    ("date_precision", "month", "day", "r2l-lookup:nps_report"),
                ]
                # The URL lives only in the private CSV.
                assert await _one(conn, "SELECT count(*) FROM internal.accident_revisions "
                                        "WHERE new_value LIKE '%example.org%' OR method LIKE '%example.org%'") == (0,)
            async with engine.begin() as conn:
                again = await run_r2l(conn, _ns(apply=True, review_file=str(lookups)))
            assert again["r2l"]["proposed_total"] == 0
            assert again["verdicts"]["skip"]["already_day"] == 3
            # R1/R2 reruns leave a lookup day alone.
            async with engine.begin() as conn:
                rerun = await run_r2r1(conn, _ns(apply=True))
            assert rerun["dated_by_r2l"] == 3
            async with engine.begin() as conn:
                mid = await run_r2m(conn, _ns(apply=True, review_file=str(lookups)))
            assert (mid["tagged"], mid["moved_to_15th"], mid["decided_elsewhere"], mid["held_unsearched"]) == (
                4, 1, 1, 1)
            async with engine.begin() as conn:
                mid_again = await run_r2m(conn, _ns(apply=True, review_file=str(lookups)))
            assert (mid_again["tagged"], mid_again["moved_to_15th"], mid_again["already_tagged"]) == (0, 0, 4)
            assert mid_again["r2m"]["proposed_total"] == 0
            async with engine.connect() as conn:
                tagged = (await conn.execute(text(
                    "SELECT accident_id, date, date_precision FROM accidents "
                    "WHERE date_confidence = 'assumed_mid_month' ORDER BY 1"))).all()
            assert [tuple(r) for r in tagged] == [
                (103, date(2012, 3, 15), "month"), (105, date(2014, 9, 15), "month"), (106, date(2015, 2, 15), "month"),
                (110, date(2025, 4, 15), "month"),
            ]
            async with engine.connect() as conn:
                assert await _one(conn, "SELECT date_confidence FROM accidents WHERE accident_id = 109") == (None,)
                assert await _one(conn, "SELECT old_value, new_value, method FROM internal.accident_revisions "
                                        "WHERE accident_id = 110 AND field = 'date'") == (
                    "2025-04-01", "2025-04-15", "r2m-to-15th")
            # A later lookup that finds a tagged row's day replaces the tag.
            later = _csv(tmp_path / "later.csv", [
                {"source_id": "105", "internal_id": "105", "stored_date": "2014-09-15", "found_day": "2014-09-27",
                 "confidence": "exact", "source_type": "news"},
            ])
            async with engine.begin() as conn:
                await run_r2l(conn, _ns(apply=True, review_file=str(later)))
            async with engine.connect() as conn:
                assert await _one(conn, f"SELECT {cols} FROM accidents WHERE accident_id = 105") == (
                    date(2014, 9, 27), "day", "exact", 2014.0)
        finally:
            await engine.dispose()

    with migrated_db(seed_sql=SEED) as name:
        asyncio.run(scenario(sa_url(name)))
