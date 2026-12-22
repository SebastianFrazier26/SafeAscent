import argparse
import asyncio
import csv
import json

import pytest

from app.data.repair import state_backfill as sb
from app.data.repair.held_links import HIGH, LEAVE, LINK, LOW, CatalogRoute, HeldRow, Proposal


def _write(path, rows):
    with path.open("w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=sb.COLUMNS)
        w.writeheader()
        for r in rows:
            w.writerow({c: "" for c in sb.COLUMNS} | r)
    return path


def _r(aid, state, country, conf, decision="", owner_state=""):
    return dict(accident_id=str(aid), place_text="Fixture Place", proposed_state=state, country=country,
                confidence=conf, owner_decision=decision, owner_state=owner_state)


def _held(aid=1, state=None, place="Fixture Canyon, Fixture Wall", route="Fixture Crack", cleared=900000009):
    return HeldRow(aid, "r3_unlinked", "no_state_unverified", state, place, route, route, cleared, cleared)


def test_reads_us_foreign_and_unknown_rows(tmp_path):
    rows = sb.read_backfill(_write(tmp_path / "b.csv", [
        _r(1, "Alberta", "Canada", "sure"), _r(2, "Arizona", "US", "likely"), _r(3, "", "", "unknown")]))
    assert [(r.accident_id, r.proposed_state, r.confidence) for r in rows] == [
        (1, "Alberta", "sure"), (2, "Arizona", "likely"), (3, None, "unknown")]


@pytest.mark.parametrize("row, message", [
    (_r(1, "Alberta", "US", "sure"), "does not agree with country"),
    (_r(1, "Arizona", "Canada", "sure"), "does not agree with country"),
    (_r(1, "Narnia", "Canada", "sure"), "not a US state"),
    (_r(1, "Alberta", "Canada", "unknown"), "proposes no state"),
    (_r(1, "", "", "likely"), "needs a proposed_state"),
    (_r(1, "Alberta", "Canada", "maybe"), "confidence"),
    (_r(1, "Alberta", "Canada", "sure", "yes"), "owner_decision"),
    (_r(1, "Alberta", "Canada", "sure", "different"), "needs owner_state"),
    (_r(1, "Alberta", "Canada", "sure", "different", "Atlantis"), "not a US state"),
    (_r(1, "Alberta", "Canada", "sure", "agree", "Ontario"), "only read with 'different'"),
    (_r(1, "", "", "unknown", "agree"), "proposes no state"),
    (dict(_r(1, "Alberta", "Canada", "sure"), accident_id="1.0"), "invalid accident_id"),
])
def test_rejects_bad_rows(tmp_path, row, message):
    with pytest.raises(ValueError, match=message):
        sb.read_backfill(_write(tmp_path / "b.csv", [row]))


def test_rejects_duplicate_ids_and_missing_columns(tmp_path):
    with pytest.raises(ValueError, match="duplicate"):
        sb.read_backfill(_write(tmp_path / "b.csv", [_r(1, "Alberta", "Canada", "sure")] * 2))
    bad = tmp_path / "c.csv"
    bad.write_text("accident_id,proposed_state\n1,Alberta\n", encoding="utf-8")
    with pytest.raises(ValueError, match="missing columns"):
        sb.read_backfill(bad)


def test_resolve_owner_decision_wins_and_unreviewed_sure_needs_the_flag(tmp_path):
    rows = sb.read_backfill(_write(tmp_path / "b.csv", [
        _r(1, "Alberta", "Canada", "sure"),
        _r(2, "Alberta", "Canada", "likely"),
        _r(3, "Alberta", "Canada", "likely", "agree"),
        _r(4, "Alberta", "Canada", "sure", "different", "British Columbia"),
        _r(5, "Alberta", "Canada", "sure", "leave_blank"),
        _r(6, "", "", "unknown", "different", "Yukon"),
    ]))
    assert sb.resolve(rows, accept_unreviewed_sure=False) == {3: "Alberta", 4: "British Columbia", 6: "Yukon"}
    assert sb.resolve(rows, accept_unreviewed_sure=True) == {
        1: "Alberta", 3: "Alberta", 4: "British Columbia", 6: "Yukon"}


def test_fill_states_never_overwrites_a_state():
    filled = sb.fill_states([_held(1), _held(2)], {1: "Utah"})
    assert [h.state for h in filled] == ["Utah", None]
    with pytest.raises(ValueError, match="already has a state"):
        sb.fill_states([_held(1, state="Utah")], {1: "Nevada"})


def test_outcome_and_leave_reason():
    assert sb.outcome(Proposal(1, LINK, 9, HIGH, "")) == "confident_link"
    assert sb.outcome(Proposal(1, LEAVE, None, HIGH, "")) == "confident_leave_unlinked"
    assert sb.outcome(Proposal(1, LINK, 9, LOW, "")) == "unsure"
    assert sb.leave_reason(Proposal(1, LEAVE, None, HIGH, "The record's state ('Alberta') is outside the US; …")) == "outside_us"
    assert sb.leave_reason(Proposal(1, LEAVE, None, HIGH, "Old link x is in another state than the record")) == "wrong_state"


def test_dry_run_turns_a_blank_state_name_match_into_a_link_and_a_foreign_place_into_leave():
    route = CatalogRoute(900000009, "Fixture Crack", "UT", ("Fixture Canyon",), False, (40,))
    catalog = {route.route_id: route}
    held = [_held(1), _held(2), _held(3, state="Utah", cleared=None)]
    before, after, result = sb.dry_run(held, catalog, {1: "Utah", 2: "Alberta"})
    a = {p.accident_id: p for p in after}
    assert (a[1].action, a[1].route_id, a[1].confidence) == (LINK, 900000009, HIGH)
    assert (a[2].action, a[2].confidence) == (LEAVE, HIGH)
    assert "outside the US" in a[2].reason
    assert {p.accident_id: sb.outcome(p) for p in before}[1] == "unsure"
    assert result["before"] == {"unsure": 2}
    assert result["after"] == {"confident_leave_unlinked": 1, "confident_link": 1}
    assert result["after_leave_reason"] == {"outside_us": 1}
    assert (result["held_blank_state"], result["filled"], result["left_blank"], result["changed"]) == (2, 2, 0, 2)


def test_cli_has_no_apply_flag():
    opts = {a for action in sb.build_parser()._actions for a in action.option_strings}
    assert not any("apply" in o for o in opts)


def test_the_cli_goes_through_the_shared_read_only_path(monkeypatch, tmp_path):
    # Review of PR #51: _main opened its own transaction; it now uses held_links.read_only and
    # held_links.analyst_engine, which refuses without an explicit TARGET_HOST.
    from app.data.repair import held_links

    calls = []

    async def fake_read_only(engine, fn):
        calls.append(engine)
        return {"dry_run": True}

    monkeypatch.setattr(held_links, "analyst_engine", lambda: "engine")
    monkeypatch.setattr(held_links, "read_only", fake_read_only)
    args = argparse.Namespace(review_file=str(tmp_path / "b.csv"), accept_unreviewed_sure=False, out=None, overwrite=False)
    asyncio.run(sb._main(args))
    assert calls == ["engine"]


def test_the_module_docstring_runs_through_the_target_checking_helper():
    doc = sb.__doc__ or ""
    assert "ANALYSTMOD app.data.repair.state_backfill" in doc and "uv run python -m" not in doc


# Postgres-backed (review of PR #51): the dry run over the real loaders, on test_held_links' world
# (held 2 has state Colorado; held 3 and 6 have none).
from tests.pgtest import requires_pg, run_on_conn, sa_url  # noqa: E402
from tests.test_held_links import _held_world  # noqa: E402


@requires_pg
def test_dry_run_over_the_database_fills_only_blank_held_rows(tmp_path):
    review_file = _write(tmp_path / "b.csv", [_r(6, "Colorado", "US", "sure", "agree"), _r(3, "", "", "unknown")])
    with _held_world() as name:
        result = run_on_conn(name, lambda c: sb.run(c, review_file, False, None, False))
        clash = _write(tmp_path / "clash.csv", [_r(2, "Utah", "US", "sure", "agree")])
        with pytest.raises(ValueError, match="already has a state"):
            run_on_conn(name, lambda c: sb.run(c, clash, False, None, False))
    assert (result["held_blank_state"], result["filled"], result["left_blank"]) == (2, 1, 1)
    assert result["backfill_ids_not_held_blank"] == 0 and result["rows"] == 1


@requires_pg
def test_main_runs_read_only_and_writes_only_the_dry_run_csv(tmp_path, monkeypatch, capsys):
    from app.data.repair import held_links, review

    monkeypatch.setattr(review, "REVIEW_DIR", tmp_path)
    review_file = _write(tmp_path / "b.csv", [_r(6, "Colorado", "US", "sure", "agree")])
    with _held_world() as name:
        monkeypatch.setattr(held_links, "_engine_url", lambda: sa_url(name))
        args = argparse.Namespace(review_file=str(review_file), accept_unreviewed_sure=False,
                                  out=str(tmp_path / "dry.csv"), overwrite=False)
        asyncio.run(sb._main(args))
    summary = json.loads(capsys.readouterr().out)
    assert summary["filled"] == 1 and summary["out"] == str(tmp_path / "dry.csv")
    [row] = list(csv.DictReader((tmp_path / "dry.csv").open()))
    assert (row["accident_id"], row["state_used"]) == ("6", "Colorado")
