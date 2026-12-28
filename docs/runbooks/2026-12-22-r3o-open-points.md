# R3o: open points for the AAC points Google geocoded (2026-12-22)

Owner ruling 2026-12-22: "If open source options EXIST then yes we should replace them. If they dont we'll fallback to using googles." Code: `backend/app/data/repair/open_points.py` (rule `r3o-v1`, owner picks `r3o-review-v1`), `backend/app/data/repair/nominatim.py`, migration `0020_accident_coord_source`. Nothing here has run against production or any Neon branch.

Same conventions as `2026-11-15-prod-rollout.md` ("How to use this runbook"): main checkout, from `backend/`, helpers only from `scripts/runbook_helpers.sh`, `TARGET_HOST` always explicit, STOP means STOP. Every `--apply` below is an owner-session step.

## What the rule does

- **Which points.** AAC rows whose snapshot point (`internal.accidents_raw`) has 5+ decimals in either coordinate, minus rows whose point is exactly their snapshot route link's MP location point (MP points carry 5 decimals; the script never geocoded linked rows). A row is decided only while its live point is still the snapshot point, or one r3o placed; an owner decision (`r3-review-*`, `r3o-review-*`) or any later move (an R3 summit move, an R3 null, a hand edit) leaves it alone.
- **Order.** (1) the route link's catalog area point, same state; (2) a confident name match, GNIS summit then MP area, same state (exact folded name key, every feature with that key within 2 km of each other, and within 25 km of the Google point); (3) the cached Nominatim answer to the query the Google script sent, first in-state outdoor result (natural; leisure park or nature reserve; boundary protected area or national park; tourism viewpoint, hut, camp or picnic site) within 25 km; a town, road, shop or climbing gym is a namesake risk and goes to review; (4) otherwise the Google point stays, `coord_source = 'google_fallback'`. Rows with any candidate from (2) or (3) also go to the owner's review export.
- **Writes.** A move writes `latlon`, `geocode_precision` (`crag` for an own catalog point, else `area`), `geocode_method` (`open_route_catalog`, `open_gnis_summit`, `open_mp_area`, `open_nominatim`) and `coord_source`, each audited in `internal.accident_revisions`. A fallback writes `coord_source` only. R3 now skips any row whose point r3o moved (`skipped.open_point`), so a later `r3` run never puts a Google point back. When R3 (or an R3 owner review) moves or nulls a row r3o labelled, it relabels `coord_source` in the same run (a summit move `gnis`, a null NULL, audited under R3's version), so a label never outlives its point; an owner-rejected R3a move back to a Google point is labelled `google_fallback`.

## Local dry run (2026-12-22, throwaway postgis/postgis:16-3.4)

Built from `~/Developer/safeascent-private/backups/pre-2a/accidents.dump` (4,790 rows), the GNIS national file (68,710 summits), the cached MP tables of 2026-11-23 (`facts_refresh/cache/mp_locations.csv`, 61,017 areas; `mp_routes.csv`, 168,055 routes), `mp_catalog refresh`, then `r3 --apply`. Missing locally, so production will differ: the legacy `routes`/`mountains` data and therefore R10's legacy links (only `accidents.mp_route_id` links count here), every R11 row, every owner decision, the D3 link and state work, and any MP reload after 2026-11-23.

| | rows |
|---|---|
| AAC snapshot points with 5+ decimals | 2,565 |
| of which exactly their linked MP location point (not Google) | 1,003 |
| Google points | 1,562 |
| skipped: moved by R3 (summit) / nulled by R3 | 3 / 1 |
| decided | 1,558 |
| catalog | 0 (no unlinked Google row has a live link here; prod may, through R10) |
| GNIS summit | 324 (184 within 1 km of Google's point, 91 within 5 km, 49 within 25 km) |
| MP area | 448 (107 / 134 / 207) |
| Nominatim | not run; 451 rows would ask it (324 distinct queries, about 6 minutes) |
| google_fallback, no state (blank state field) | 335 |
| without Nominatim: owner review / google_fallback with no candidate | 277 / 174 |

Training effect (same database after `r4` and `r2r1`, `app.ml.incidents.place`): before r3o 1,342 cell / 845 state / 532 dropped of 2,719 clean rows. After r3o with `GOOGLE_FALLBACK_POINTS = "use"`: 1,526 / 661 / 532 (moved rows now carry a trusted `area` label). 673 clean rows are `google_fallback` (131 cell, 270 state, 272 dropped). `"drop_point"`: 1,395 / 792 / 532. `"drop_row"`: 2,046 rows, 1,395 / 391 / 260.

## Live Nominatim run and agent review (2026-12-22)

Owner rulings 2026-12-22: keep Google points as the fallback; training `"use"`; run Nominatim with the project repo URL as contact; an agent reviews the uncertain matches. Run against the throwaway practice database only. Cache, query list and review files live in the private data folder, not in the repo; pass them with `--cache`/`--nominatim-cache`.

| | rows |
|---|---|
| Nominatim queries / any answer / any outdoor answer | 324 / 30 / 13 |
| rows placed by Nominatim (auto) | 18 of 451 asked |
| review pool after Nominatim | 285 (272 of the earlier 277, 13 new with OSM-only candidates) |
| agent verdicts: open point / keep Google / unsure | 255 (200 GNIS, 49 MP area, 6 OSM) / 23 / 7 |
| practice-copy totals after import and `r3o --apply` | gnis 524, mp_area 497, nominatim 24, google_fallback 513 |

`r3o-review-import` now needs `--reviewer owner|agent`. The agent's picks file carries `reviewer=agent` on every row and imports only with `--reviewer agent`: rule version `r3o-agent-review-v1`, methods `agent_open_pick`/`agent_keep_google`, never an owner method. Those rows are frozen against `r3o` (`skipped.agent_decided`). Step 6's owner import adds `--reviewer owner`.

A second agent review covered the 148 rows with no open candidate (`--reviewer agent --points-file <detail file>`: the file gives each picked point's source and coordinates, checked on import): 133 open points (68 GNIS, 50 MP area, 15 OSM), 4 keep Google, 11 left undecided. Points are checked on import (`--gnis-file <GNIS DomesticNames national zip>`, `--state-file <no-state research CSV>`): the ref must exist in its source, the coordinates must match it within 0.1 km, and the point must lie in the record's state. Distance from the Google point is not checked. Refused points are reported and not imported. Rerun 2026-12-22: 4 refused, all cross-border (2726 and 4723: Mount Tammany is in NJ, records say PA; 3569: Twin Arches is in TN, record says KY; 3618: Rainbow Falls is in TN, record says NC). Each needs an owner call on the record's state. Practice-copy totals: gnis 588, mp_area 547, nominatim 39, google_fallback 384 (335 of them have no state).

**3618 and other rows r3-v9 clears (2026-12-23).** Owner ruling 2026-12-23: r3-v9 runs on production before these imports, and the import may re-place a point r3-v9 cleared for a state contradiction the owner corrected. A row whose live point R3 cleared as `fallback_state_contradiction` and that has a `d3-state-fix` revision comes back only through a reviewed import: `r3o --apply` never writes it (quarantined `state_fix_cleared`, counted under `state_fix_cleared` in the summary, not in `coord_source`), and `r3o-review-export` lists it with reason `state_fix_cleared` and all its open candidates, in the corrected state. A keep-Google pick is refused on any row whose history holds that R3 clear and the state fix, before or after it is re-placed. 3618 (stored point in NC, corrected state TN) is imported from its own one-row file, after r3-v9, 0020 and #73's deploy: `ING r3o-review-import --reviewer agent --without-nominatim --review-file <private geocode>/r3o_point_3618_2026-12-23.csv --points-file <same file> --gnis-file <GNIS DomesticNames national zip>`, dry run then `--apply` (details: `docs/runbooks/2026-12-23-3618-location.md`). It stays out of the no-match review file and its `_detail_` points file (removed 2026-12-23; backups beside them, suffix `.bak-2026-12-23`), so it is imported once. Any other id r3-v9 clears without a `d3-state-fix` revision is still skipped (`point_removed`) and must be removed from both no-match files before importing, as must a `google_fallback` answer on a `state_fix_cleared` row. `r3o-queries` now also lists the corrected-state queries of `state_fix_cleared` rows (3618's ends in "Tennessee"); they never block `r3o --apply` or an import.

An owner import may overrule an agent-reviewed row: pass the row in an owner file (`reviewer=owner`) with any of its candidates or `google_fallback`. It is recorded under `r3o-review-v1` beside the agent's revisions; keeping Google restores the Google point.

## Owner decisions

- **Training switch** `GOOGLE_FALLBACK_POINTS` (`use` / `drop_point` / `drop_row`): step 7.
- **The 25 km anchor is the Google point (legal-review note).** Every name and Nominatim match is checked by its distance from the Google point (confident within 25 km; the review export also shows it). That is a use of Google content to pick its replacement, though the Google point is never stored as the result. Alternatives if the legal review rules it out: anchor on the state alone (more namesake risk, more review), or on the owner's review only.
- **ODbL share-alike.** Nominatim points are ODbL. If the accident database (or a derivative of it, such as an export or a dataset release) is ever published, the OSM-derived points must be offered under ODbL with attribution, or replaced first. Internal use and the model are not "publishing"; showing a point on the map needs the "© OpenStreetMap contributors" credit.
- **Review picks** for `r3o-review-export` (step 5).
- **Display** of `google_fallback` points (purge plan item 7).

## Steps (owner session)

**Deploy gate: 0020 goes on production BEFORE #73's code is deployed** (2026-12-23). `models.accident` maps `coord_source` and `GET /mp-routes/{id}/accidents` selects it, so this branch's API fails on a database without the column. Order: step 1 (0020, grants, verify) on production, then deploy.

**1. Migrate, then grants.** Rehearse on a branch first. `0020_accident_coord_source` adds `accidents.coord_source` (checked against the five sources) and appends it to `accidents_clean`/`accidents_clean_daily`. Forward-only (rollback is a pre-0020 snapshot branch). Then `grants_phase2.sql` (grants `UPDATE (coord_source)` to `ingest` once the column exists) and `verify_roles_phase2.sql`. Re-chained 2026-12-23: it runs after `0017_map_hidden_routes` and before `0021_weather_archive` and `0019_accident_date_confidence` (0015 → 0016 → 0017 → 0020 → 0021 → 0019 → 0011; see `docs/runbooks/2026-12-23-migration-rechain.md`); it rebuilds the views on 0006's or 0014/0015's column list and refuses any other (see its docstring).

**2. Dry run.** `ING r3o` reports `outcomes`, `coord_source`, `skipped`, `distance_from_google` and `nominatim_pending_queries`. Save it (`save_once`).

**3. Nominatim queries (read-only).** `ING r3o-queries` writes the uncached queries (place text and state only) to `data/geocode_cache/nominatim_queries.json` (gitignored).

**4. Nominatim fetch (no database).** Dry run first, then the live batch, from the Mac:

```bash
( cd <repo-root>/backend || exit 1
  uv run python -m app.data.repair.nominatim fetch
  uv run python -m app.data.repair.nominatim fetch --live --contact "<project contact URL>" )
```

`--contact` must be a project http(s) URL (it refuses an email address); it goes in the User-Agent. One request every 1.1 s; a 403 or 429 stops the run; a failed query is not cached and is asked again next run. Answers land in `data/geocode_cache/nominatim.json` with the ODbL attribution.

**5. Dry run again, then the review export.** `ING r3o` should now show `nominatim_pending_queries: 0`. `ING r3o-review-export --out ../data/review/r3o_review.csv`: per row the place text, state, Google point and the candidates (`gnis:…`, `mp:…`, `osm:…`, with name, state, point and distance). No narrative, no person names. **OWNER-REVIEW**: `pick` = the candidate the record names, or `google_fallback`; delete undecided rows.

**6. Import, then apply.** `ING r3o-review-import --reviewer owner --review-file … ` (dry run; the agent's file goes in with `--reviewer agent`), then with `--apply`; then `ING r3o --apply`. Order: r3-v9 first (it decides which rows are `state_fix_cleared`), and drop from the no-match files any id it cleared without a `d3-state-fix` revision (3618 is imported from its own file; see the note above the owner decisions). After that, imports and `r3o --apply` may run in either order: an owner pick (or a `google_fallback` answer) is recorded under `r3o-review-v1` and r3o never decides that row again, and `r3o --apply` never writes a `state_fix_cleared` row, so those land only through an import. `r3o --apply` refuses while any Nominatim query is uncached; `--without-nominatim` overrides that (those rows stay `google_fallback`).

**7. Training switch (OWNER decision).** `app/ml/dataset.py` `GOOGLE_FALLBACK_POINTS`: `"use"` (default, today's behaviour), `"drop_point"` (ignore the Google point: a linked row still places by its link, an unlinked one at state level) or `"drop_row"` (leave the incident out). Counts both ways are above; rerun them on the branch.

## Purging the old Google values (plan only, not executed)

Where Google-derived coordinates live after r3o, and what removing them takes. Each line is a separate owner decision; none is done by r3o.

1. **`public.accidents.latitude/longitude/coordinates`** of `google_fallback` rows. Kept by design (owner ruling). To purge: null them (an audited repair step, rule version of its own); `accidents.tz` and the incident's `grid_bucket_series` registration were derived from the point and go with it.
2. **`internal.accidents_raw.latitude/longitude`** (the frozen pre-repair snapshot, every Google point). R3, R3o and R10 decide from it, so it cannot simply be nulled: replace each Google point with its open replacement, or null it, in one owner-run SQL transaction recorded in `source_ingest_log`, then bump `R3_VERSION` and rerun `r3` (the snapshot changed). `ingest` has no UPDATE on it; this is a `migrator` or owner step.
3. **`internal.accident_revisions.old_value`/`new_value` where `field = 'latlon'`**: R3's moves and nulls (old values), R3's `snapshot_point` restores (new values) and r3o's own moves (old values) all hold Google points as text. To purge: overwrite those values with `'redacted'`, keeping the rows (the idempotency key and the audit trail of who changed what stay). Revisions are append-only by convention; this needs an owner ruling and a `migrator` session.
4. **Neon history**: point-in-time restore history and every snapshot branch made before the purge (the pre-2a, `pre-p3-*`, `mpc-2-rehearsal`, `r5v4-rehearsal` branches and any other). Purge by letting the restore window lapse and deleting the old branches once nothing depends on them.
5. **Local files**: `~/Developer/safeascent-private/backups/pre-2a/accidents.dump` (and the `mp_ticks`/`weather` dumps beside it if they carry accident points), any old `data/processed_aac_accidents.csv` or `*.geocode_progress.json` in a clone or backup, review exports under `data/review/` that carry points (`r3_spot_check.csv`/`.geojson`, `r3a_moves.csv`, `r3_ambiguous.csv`, `p2a2_*`), and `SafeAscent-pre-rewrite-2026-09-27.bundle` if its history carried those files. Delete or re-export without points.
6. **Derived data**: `model.route_scores` and registry versions trained with Google points; R5's incident groups and R10 candidate distances were computed from them. Retraining after step 1 (or with `"drop_point"`/`"drop_row"`) replaces the model; the rest stays derived facts, not coordinates.
7. **Display**: `GET /mp-routes/{id}/accidents` omits `coordinates` for `google_fallback` rows (this branch). The bulk `GET /api/v1/accidents` listing and `GET /api/v1/accidents/{id}` are gone: PR #66 (merged on main, 2026-12-22) removed them (checked 2026-12-23), so they no longer show Google points.
