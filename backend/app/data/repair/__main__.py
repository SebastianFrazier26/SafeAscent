"""python -m app.data.repair <step> [--apply]. Dry-run by default; prints counts only."""

from __future__ import annotations

import argparse
import asyncio
import json
from collections.abc import Awaitable, Callable

from sqlalchemy.ext.asyncio import AsyncConnection

from app.data.repair import (
    activity, area_weekly, d3_apply, date_lookups, dates, death_tags, dedupe, experience, facts_fallback, geocode,
    legacy_links, open_points, severity,
)

Step = Callable[[AsyncConnection, argparse.Namespace], Awaitable[dict[str, object]]]
STEPS: dict[str, Step] = {
    "r2r1": dates.run_r2r1,
    "r9": severity.run_r9,
    "r9-export": severity.run_r9_export,
    "r9-import": severity.run_r9_import,
    "r1-export": severity.run_r1_export,
    "r1-import": severity.run_r1_import,
    "r2l": date_lookups.run_r2l,
    "r2l-export": date_lookups.run_r2l_export,
    "r2m": date_lookups.run_r2m,
    "r1v2": dates.run_r1v2,
    "r1v2-backtest": dates.run_r1v2_backtest,
    "r1v2-export": severity.run_r1v2_export,
    "r1v2-import": severity.run_r1v2_import,
    "r3": geocode.run_r3,
    "r3-clusters": geocode.run_r3_clusters,
    "r3-states": geocode.run_r3_states,
    "r3a-export": geocode.run_r3a_export,
    "r3a-import": geocode.run_r3a_import,
    "r3-plot-export": geocode.run_r3_plot_export,
    "r3-plot-import": geocode.run_r3_plot_import,
    "r3-ambiguous-export": geocode.run_r3_ambiguous_export,
    "r3-ambiguous-import": geocode.run_r3_ambiguous_import,
    "r3o": open_points.run_r3o,
    "r3o-queries": open_points.run_r3o_queries,
    "r3o-review-export": open_points.run_r3o_review_export,
    "r3o-review-import": open_points.run_r3o_review_import,
    "r4": activity.run_r4,
    "r4-golden-export": activity.run_r4_golden_export,
    "r4-review-export": activity.run_r4_review_export,
    "r4-review-import": activity.run_r4_review_import,
    "r5": dedupe.run_r5,
    "r5-import": dedupe.run_r5_import,
    "r5-owner-merge": dedupe.run_r5_owner_merge,
    "r5-same-day-export": dedupe.run_r5_same_day_export,
    "mf-tags-import": death_tags.run_mf_tags_import,
    "r12": experience.run_r12,
    "r12-golden-export": experience.run_r12_golden_export,
    "r7": area_weekly.run_r7,
    "r10": legacy_links.run_r10,
    "r10-export": legacy_links.run_r10_export,
    "r10-import": legacy_links.run_r10_import,
    "d3-states": d3_apply.run_d3_states,
    "d3-links": d3_apply.run_d3_links,
    "d3-state-fix": d3_apply.run_d3_state_fix,
    "r11-fallback": facts_fallback.run_r11_fallback,
}


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m app.data.repair")
    parser.add_argument("step", choices=sorted(STEPS))
    parser.add_argument("--apply", action="store_true", help="write changes (default: dry run)")
    parser.add_argument(
        "--review-file",
        help="decisions CSV for *-import steps (mf-tags-import: accidents absent from the file keep any tag they hold); "
        "r2l/r2l-export/r2m: the reviewed date-lookup CSV",
    )
    parser.add_argument("--out", help="output path for *-export steps")
    parser.add_argument("--kept-file", help="d3-links: the kept-link proposals CSV (held_links_v2 --kept-out)")
    parser.add_argument("--mp-only", action="store_true",
                        help="d3-links: apply only links to MP routes (before the supplemental catalog is applied)")
    parser.add_argument("--accept-unreviewed-sure", action="store_true",
                        help="d3-states: count 'sure' rows with no owner_decision as accepted")
    parser.add_argument(
        "--overwrite", action="store_true", help="*-export (and r5 --apply): replace an existing file (it may hold filled decisions); r5-import / r5-owner-merge / mf-tags-import: replace earlier owner decisions"
    )
    parser.add_argument(
        "--exclude", action="append", default=[], metavar="PATH",
        help="r4-golden-export / r12-golden-export, repeatable: CSV with an accident_id column whose ids are left out of the draw",
    )
    parser.add_argument("--seed", type=int, help="golden exports: draw seed (default 4 for r4, 12 for r12)")
    parser.add_argument("--scale", type=float, default=1.0, help="golden exports: multiply every stratum quota (default 1.0)")
    parser.add_argument(
        "--without-nominatim", action="store_true",
        help="r3o*: leave Nominatim out (rows it would have asked about stay google_fallback) instead of refusing while queries are uncached",
    )
    parser.add_argument(
        "--reviewer", choices=["owner", "agent"],
        help="r3o-review-import (required): who decided the picks; an agent's are recorded apart from the owner's",
    )
    parser.add_argument(
        "--points-file",
        help="r3o-review-import --reviewer agent: the agent's points (source, open_lat, open_lon) for rows left at google_fallback (and state-fix cleared review rows)",
    )
    parser.add_argument("--gnis-file", help="r3o-review-import --points-file: GNIS DomesticNames national file (zip or txt) to check gnis: refs")
    parser.add_argument("--state-file", help="r3o-review-import --points-file: no-state research CSV (accident_id, proposed_state) for rows with no state")
    parser.add_argument("--nominatim-cache", help="r3o*: Nominatim cache file (default data/geocode_cache/nominatim.json)")
    return parser


async def _main(args: argparse.Namespace) -> None:
    from app.pipelines.db import ingest_engine

    engine = ingest_engine()
    try:
        async with engine.begin() as conn:
            result = await STEPS[args.step](conn, args)
    finally:
        await engine.dispose()
    print(json.dumps(result, sort_keys=True, default=str))


if __name__ == "__main__":
    asyncio.run(_main(build_parser().parse_args()))
