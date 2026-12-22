# Unattended production session: merges, states, added routes and links, then the weather run (2026-12-22)

Owner ruling (chat, 2026-12-22): this session may run **without the owner present**: a restorable snapshot first, only
steps already rehearsed, stop at the first count that differs from the rehearsal, and a full report afterwards. It
replaces the "owner present" and "owner's written go-ahead" lines in the runbooks cited below, for these steps only.
Order (owner, 2026-12-21, sequencing (b)): same-day merges, states, added routes and links, then ONE weather run.

This file adds no new procedure. It orders the existing rehearsed runbooks, records what they expect, and marks what
is not ready. Where a cited runbook block and this file differ, the cited block's commands win; this file's STOP
lines are added on top.

Cited runbooks (on `main` once the PRs in section 1 are merged):

- `docs/runbooks/2026-12-21-d3-owner-session.md` (blocks 1-10; "D3 runbook" below)
- `docs/runbooks/2026-12-21-r5-v4-same-day-merge.md` (P1-P5 with P3b; "r5-v4 runbook")
- `docs/runbooks/2026-12-21-supplemental-catalog.md` (S2-S3)
- `docs/runbooks/2026-12-21-0014-multi-fatal.md` (P2-P3 for 0014, T2 for 0015)
- `docs/runbooks/2026-11-15-prod-rollout.md`, "C3 run sheet" (S1-S3, 4a-4g)

Every expected number below is from the re-rehearsal on Neon branch `chain5-rehearsal` (`br-rapid-hat-ajok6jzi`,
created from production 2026-12-22 16:17 UTC), code `rehearsal/chain5-2026-12-22` at `0fe575b` (= `e1d7726`, i.e. #70
with #53 and #54 inside it plus #69, with #54's `2ff333f` no-links rule and `00383a4` `d3-state-fix` cherry-picked),
evidence in `~/Developer/SafeAscent-linksv2/data/review/chain5/` (gitignored). Steps 1-5 reproduced the earlier
`chain-rehearsal` numbers exactly (the R5 dry run after P3b is byte-identical to `chain3_r5_dry.json`).

## 0. Ground rules for this session

- Production stays as it is outside these steps. **Railway auto-deploy is OFF** (owner, 2026-12-21 night) and stays
  off: re-enabling it ("Wait for CI", then auto-deploy) is a relaunch (Stage G) step, not this session's. Merging to
  `main` deploys nothing. Do not run `railway up`, `railway redeploy` or change any Railway setting. No Railway call
  is needed: the paid blocks read `OPEN_METEO_API_KEY` from the owner's key file into the block's subshell (C3-1),
  never printed.
- Never print a secret or a connection string. Neon calls use `--no-secrets`. `TARGET_HOST` is always explicit.
- The blocks run only in the session the owner talks to (the main session), never in a subagent.
  **Superseded (owner, chat, 2026-12-22): "an agent should run everything so we dont degrade context."** The blocks run in a subagent.
- **STOP** means: run nothing further on production, write down the block, the expected and the actual output, and
  report. Do not "fix and continue". The snapshot is the way back.
- Out of scope for this session (not rehearsed, or after `0013` in the chain): 0011-0013 (Stages E2, F, G), #67
  (0016), #68 (0017), #71 (0018), #74 (0019), #73 (0020), the C3 R6 step, any Railway relaunch, branch deletions.

## 1. Merges before the session (main session's merge queue)

Migration chain as it will stand on `main`: `0010` (prod head today) -> `0010s` (#54) -> `0014` (#53, re-chained by
#54) -> `0015` (#70) -> `0011` -> `0012` -> `0013` (all three already on `main`) -> `0016` (#67) -> `0017` (#68).
`0018` (#71), `0019` (#74) and `0020` (#73) each name `0013` as parent today, so they and `0016` would be four heads;
they need renumbering before any of them merges. None of them is needed today.

| PR | What | State 2026-12-22 | Needed today |
|----|------|------------------|--------------|
| #69 `feat/r5-owner-merge-unscored` | `r5-owner-merge` for the 4 unscored pairs (r5-v4 runbook P3b) | open, base `main`, no CI run reported, no recorded review verdict | yes (block 3) |
| #53 `feat/r5-v4-multi-fatal-severity` | `0014` multi-fatal severity, weight 1.5 | open, base `main`, CI green (backend, frontend, guards, ci-ok), no recorded review verdict | yes (via #54/#70) |
| #54 `feat/d3-links-v2` | `0010s` added routes, d3-states/d3-links apply, r3-v8, chain re-order | open, base `main`, contains #53, no CI run reported, no recorded review verdict | yes (blocks 4-9) |
| #70 `feat/multi-fatal-story-tags` | `0015` story death tags, `mf-tags-import` | **draft**, base `feat/r5-v4-multi-fatal-severity`, contains #53 and #54 | yes (block 9c, and the C3 4a gate needs `0015`) |

Merge order: #69, then #53, then #54, then #70 (each retargeted to `main` and hand-merged as main's tree plus only its
own diff, per the stacked-PR rule). #69 and #70 both edit `backend/app/data/repair/__main__.py`; the conflict must be
resolved exactly as on the rehearsal branch (`git show 0fe575b:backend/app/data/repair/__main__.py`). `CHANGELOG.md`
and `CLAUDE.md` also conflict (text only).

**Gate M (read-only, after the last merge, in the main checkout fast-forwarded to `origin/main`).**

```bash
cd <repo-root> && git fetch -q origin && git checkout main && git merge --ff-only origin/main
git diff --stat 0fe575b HEAD -- backend/app/data backend/app/pipelines backend/alembic backend/db backend/scripts
( cd backend && uv run alembic heads )
```

Expected: the `git diff` prints nothing (`0fe575b` is a local branch of this repository; checked 2026-12-22 against
`e1d7726` on a trial merge of main + #69 + #70: the only backend differences were `app/api/v1/mp_routes.py` and two tests, from #64 and main, which no block runs);
`alembic heads` prints one head, `0013_drop_legacy_weather (head)`. Anything else: STOP.

## 2. Input files (gitignored; copy into `<repo-root>/data/review/` before block 1)

Already in the main checkout: `r5v4_same_day.csv`, `r5v4_same_day-FILLED.csv`, `teton_merge_2026-12-21.csv`,
`story_merge_2026-12-21.csv`, `r5_unscored_owner_merge_2026-12-22.csv`, `r5_same_accident_2026-12-22.csv`,
`r5v4_r5_dry_branch.json`, `d3_state_backfill_proposals.csv`, `d3_state_backfill_nonus_2026-12-22.csv`,
`d3_supplemental_links.csv`, `multi_fatal_story_tags_2026-12-22.csv`.
Copy the directory `~/Developer/SafeAscent-linksv2/data/review/chain5/` to `data/review/chain5/` (`held.csv`,
`kept.csv`, `r3_dry.json`, `r3_ids.txt`, `backfilled_ids.txt`, `plan_pre.json`). The `chain3_*` files predate the
no-links ruling; Step 8 compares against `chain5/`.
Private, read in place as `$P=~/Developer/safeascent-private/manual`: `state_corrections_2026-12-22.csv` (Step 5a)
and `no_state_research_2026-12-22.csv` (Step 5). **Before block 1, row 2464 of the no-state file must read
`Puebla, Mexico` in `proposed_state`** (the value the non-US file writes in the same step); as the file stood on
2026-12-22 it reads `Puebla` and `d3-states --apply` refuses the whole file (`has_other_state 1`, nothing written).
The rehearsal used a copy with only that cell changed (B7).
Must NOT exist yet: `gates_r5v4_prod/`, `gates_d3_prod/`, `gates_0014_prod/`, `gates_era5w1_prod/`.

## 3. Steps

Every block runs from `<repo-root>/backend` with `. scripts/runbook_helpers.sh`, the libpq `bin` on `PATH`,
`TARGET_HOST=production`, `R=../data/review`, `P=~/Developer/safeascent-private/manual`.

### Step 1. Preflight (read-only) - D3 runbook block 1

Needs: Gate M passed.

```bash
ANALYST_PSQL -At -c "select version_num from alembic_version"
ANALYST_PSQL -At -c "select count(*) filter (where is_canonical), count(distinct incident_group_id) from accidents" -c "select count(*) from accidents_clean"
```

Expected: `0010_accident_route_links`; `accidents_clean` `3021` (the branch's value when it was reset from production).
STOP if the revision differs or `accidents_clean` is not 3021 (production changed since the rehearsal).

### Step 2. Snapshot `pre-d3` - D3 runbook block 2 (= r5-v4 runbook P2 with the name `pre-d3`)

```bash
GATE_DIR=../data/review/gates_d3_prod
neonctl branches create --project-id still-morning-74008008 --name pre-d3 --parent production --no-secrets --output json \
  | python3 -c 'import json,sys; b=json.load(sys.stdin)["branch"]; print(b["id"], b["name"], b["parent_id"], b["created_at"])'
```

Expected: one line `<id> pre-d3 br-restless-bar-ajw5zy4b <time>`. STOP if the parent is not
`br-restless-bar-ajw5zy4b` or if a branch named `pre-d3` already exists. Record the new branch id in the report.
The r5-v4 runbook's own P2 snapshot (`pre-r5v4`) and the 0014 runbook's P1 snapshot (`pre-0014`) are skipped:
`pre-d3` covers the whole session. (The 0014 runbook's P1 also checks `gates_r5v4_prod/verified_r5v4.ok`; keep that
check, skip only its `neonctl` line.)

### Step 3. Same-day merges - r5-v4 runbook P1, P3, P3b, P4, P5 (needs #52 on main, #69 merged)

Commands: the r5-v4 runbook's gated blocks, with `GATE_DIR=../data/review/gates_r5v4_prod` and P2 replaced by
`gate_pass snapshot` after Step 2 succeeded.

Expected (branch):
- P1: `same_ids` silent (the fresh prod export lists the same 35 pairs as `r5v4_same_day.csv`).
- P3: `cmp r5v4_r5_dry_branch.json r5v4_r5_dry_prod.json` silent.
- P3b: `r5-owner-merge` `"imported": 12`, `"overwritten": []`; `r5-import` `"imported": 4` (the four
  `distinct->merge`); R5 dry run `"groups": 48`, `"review_pending": 0`, `is_canonical=false 63`.
- P4: `r5 --apply` finishes ok (897 s on the branch).
- P5: `"pairs": 0`; `4847|48` (canonical, groups); `accidents_clean` `3001`.

STOP on: any `same_ids` or `cmp` difference, any import refusal, any count above that differs.
Restore: `pre-d3` (section 4). The r5-v4 runbook's "Rollback" lists the reverse-import path; it is not rehearsed
and is not used unattended.

### Step 4. Migrate to `0010s` and grant - D3 runbook block 4 (needs #54 merged)

```bash
MIG upgrade 0010s_supplemental_catalog && MIG current
OWNER_PSQL -q -f db/roles/grants_phase2.sql && OWNER_PSQL -q -f db/roles/verify_roles_phase2.sql | tail -1
```

Expected: `0010s_supplemental_catalog`; `phase 2 grants applied`; `ALL PHASE 2 ROLE CHECKS PASSED`.
STOP on any other line. `grants_phase3.sql` is not run (it waits for 0012).

### Step 5. States - D3 runbook block 5 (needs #51 on main, #54 merged)

```bash
for f in $R/d3_state_backfill_proposals.csv $R/d3_state_backfill_nonus_2026-12-22.csv $P/no_state_research_2026-12-22.csv; do
  ING d3-states --review-file $f || exit 1             # dry run
  ING d3-states --review-file $f --apply || exit 1
  ING d3-states --review-file $f || exit 1             # rerun
done
```

Expected: first file `proposed_total 140`, `by_region {foreign: 132, us: 8}`, nothing quarantined, `applied 140`,
rerun `proposed_total 0, already_set 140`; second file `proposed_total 7`, `by_region {foreign: 7}`, `applied 7`,
rerun `proposed_total 0`; third file `proposed_total 891`, `already_set 7`, `by_region {foreign: 335, us: 563}`,
nothing quarantined, `applied 891`, rerun `proposed_total 0, already_set 898`. `accidents_clean` still `3001`. STOP
on any `has_other_state` or other count. (The D3 runbook's TODO about "nine vs seven" non-US rows is closed: 3094
and 3512 are in the 140-row file.)

### Step 5a. Wrong recorded states - D3 runbook block 5a (`d3-state-fix`, #54)

```bash
ING d3-state-fix --review-file $P/state_corrections_2026-12-22.csv            # dry run
ING d3-state-fix --review-file $P/state_corrections_2026-12-22.csv --apply
ING d3-state-fix --review-file $P/state_corrections_2026-12-22.csv            # rerun
```

Expected: `proposed_total 4` (`state=New Jersey` 2, `state=Tennessee` 2), nothing quarantined, `applied 4`, rerun
`proposed_total 0, already_set 4`; `accidents_clean` `3001`. STOP on any `state_changed_since_review`. (Rehearsed
before the no-state file's apply; the two touch disjoint rows, 5a only stated ones.) After Steps 5 and 5a, 1038
accidents carry a `d3-state-v1` revision.

### Step 5b. r3 (r3-v8) - D3 runbook block 5b (gate `len(got) == 671`)

Owner 2026-12-22, "'leave out' should mean no links too" (B1, resolved): a `foreign_place` row's snapshot link is
never restored and any live link is cleared, audited. Expected: dry run `would_change` `country 671, geocode_method
670, geocode_precision 202, latlon 464, mp_route_id 5`, 671 ids, all in `d3_backfilled_ids_prod.txt` (compare with
`chain5/r3_ids.txt`: identical); `links_cleared` `{fallback_state_contradiction 197, foreign_place 132,
state_level_route 129}`. Apply `applied 2012` (1663 s on the branch; `bg_wait` until 0). After: `4847|48`,
`accidents_clean` `2564`; non-US rows `CA 464`, `MX 4`, `count(mp_route_id) 0` on both; `r3-v8` `mp_route_id`
revisions: exactly 5, all `route_link_restored` (US); `accident_route_links` `751`. STOP on any other count.

For reference (the ruling's effect on the same 147 rows, `chain4-rehearsal`, before the no-state file): restored
links 137 -> 5, apply `applied 577` -> `445`, `accidents_clean` 2864 either way.

### Steps 6-7. Added routes and feature points - D3 runbook blocks 6-7 (needs #54), after 5b

Rehearsed after 5b, the order this session uses: `areas new 87, routes new 107, stored_not_in_file 0`,
`file_sha256 296c0d61…` (other hash: STOP); second plan `unchanged 87/107`; `supplemental|107|107` beside
`mp|168055|163364`; `points 23413`, `scorable_routes_no_tz 0`. Running them before 5b is still not rehearsed.

### Steps 8-9. Proposals and links - D3 runbook blocks 8-9 (needs #50 on main, #54)

Rehearsed: `cmp chain5/held.csv d3_held_prod.csv` and `cmp chain5/kept.csv d3_kept_prod.csv` silent (a difference
is a STOP); 458 held (`deferred_foreign/high 132`, `link/high 314`, `leave_unlinked/high 11`, `leave_unlinked/low 1`;
the 326 non-deferred rows are identical to `chain3_held.csv`), `routes_to_add 0`, kept file 513 rows. Links dry run
`held {link_mp 36, link_supplemental 278, area_only 11, left_held_deferred_foreign_high 132,
left_held_leave_unlinked_low 1}`, `kept {pass_mp 27, pass_supplemental 1, keep 4}`, `proposed_total 28`; apply
`applied 28`, `legacy_links_written 326`; rerun `applied 0, already_recorded 28`, `legacy_links_unchanged 326`,
`held_linked_before 325`, `held_now 133`; `owner|d3-held-v2|325|314|11`, `owner|d3-kept-v1|1|1|0`;
`accident_route_links` `1076|1065|11`; `r10` `d3_decided 326`, `r3_unlinked 35`, `r3_unlinked_mismatch 98`,
`legacy_conflict 507`, `links {}`, `unresolved {}`. After: `accidents_clean` `2564`; the 468 non-US rows have no
`mp_route_id` and no `accident_route_links` row (`468|0|0`).

### Step 9b. `0014` multi-fatal severity - D3 runbook block 9b, 0014 runbook P2-P3 (needs #53)

Rehearsed: `MIG current` `0014_multi_fatal_severity`; `ALL PHASE 2 ROLE CHECKS PASSED` (phase 3 only if its
objects exist; on prod at 0010s run only phase 2, as the D3 runbook says); `multi_fatal` `8`; `accidents_clean`
`2564`.

### Step 9c. `0015` story death tags - 0014 runbook T2 (needs #70)

Rehearsed: P3b check `12|4|3`; `MIG current` `0015_story_death_tags`; `ALL PHASE 2 ROLE CHECKS PASSED`;
`mf-tags-import` dry run and apply `rows 97, tag 48, no 49, inserted 48, multi_fatal_before 8, multi_fatal_after 52`;
final `52`; `accidents_clean` `2564`.

### Step 10. Acceptance (read-only) - D3 runbook block 10

```bash
VERIFY tests/verify/test_phase2a_repair.py tests/verify/test_mp_catalog.py -q
```

Rehearsed (both rehearsals): 27 passed, 2 failed, exactly `test_r3_no_trusted_rows_at_raw_fallback_points_and_no_alaska_text_below_55n`
and `test_cm_training_set_has_no_aac_placeholder_dates` (both already fail on `mpc-2-rehearsal`). Any other
failure: STOP. Run this also at the end of a session that stops after Step 5 (then compare with the branch's
numbers at the same point, which were not recorded: report them, do not gate on them).

### Step C3. The one weather run, as the archive backfill (owner ruling 2026-12-22) - C3 run sheet S1-S3, 4a-4g.
**Not in this session yet: see B2-B4 and B6.**

Owner ruling 2026-12-22: run the weather history now; it is a full archive bought once, then topped up one year a
year, and nothing bought is deleted. Code: `feat/weather-archive` (spec
`docs/superpowers/specs/2026-12-22-weather-archive-design.md`). Normals keep every year they use in
`internal.weather_archive` (migration `0021`) and buy only the years neither the archive nor the stored ERA5 series
hold; the prune moves a route series' complete ERA5 years older than 3 years into the archive and deletes them
only once verified there (owner-approved 2026-12-22). So a December window no longer has to be redone in January (B2 no longer applies
once the archive code runs): January buys only the 90-day re-fetch, the new days, and at most the one new normals
year per bucket the fill did not complete.

**Prerequisites (each a STOP if missing):** `feat/weather-archive` (#75) merged; it is stacked on #70 and chains
`0015 -> 0021 -> 0011`, so prod needs only #53/#54/#70's `0010s`, `0014`, `0015` first, never Stages E2-G; prod
migrated to `0021` (`MIG current` prints it), then `grants_phase2.sql` +
`verify_roles_phase2.sql` and `grants_phase3.sql` + `verify_roles_phase3.sql` all PASS; the C3 run sheet's S1 gate
`owner_purchase_confirmed` and window start file exist.

The blocks below replace 4b-4f's `run` lines; 4a, 4g and every gate of the C3 run sheet stay as written.

<!-- c3-archive:dry -->
```bash
( cd <repo-root>/backend && . scripts/runbook_helpers.sh && export TARGET_HOST=production || exit 1
  # PRODUCTION, read-only
  W="$(cat ../data/review/era5w1_window_start.txt)" || exit 1
  INGMOD app.pipelines.era5_window register >/dev/null || exit 1
  save_once ../data/review/era5w1_topup_dry_prod.json INGMOD app.pipelines.era5_window topup --window-start "$W" \
    --initial-window --dry-run --max-units 4500000 )
```

Expected (rehearsed on `archive-rehearsal`, reset from production 2026-12-22 15:57 UTC, before `register`, window
2026-12-22): `fill_units 659,605`, `chunks 170`, `normals_buckets_due 4,100`, `normals_buckets_buying 3,831`,
`normals_years_to_buy 26,817`, `normals_units 701,073`, `total_units 1,360,678`, `window_units_spent 0`,
`fits_max_units true`. After `register` (9 more route buckets) expect about +2,600 units and 4,109 due buckets; the
merged chain's register (`chain-rehearsal`) gave `series_total 4114`. **STOP** if `total_units` is above 1,400,000,
`window_units_spent` is not 0, or `fits_max_units` is false.

<!-- c3-archive:run -->
```bash
( cd <repo-root>/backend && . scripts/runbook_helpers.sh && export TARGET_HOST=production || exit 1
  # PRODUCTION (paid)
  W="$(cat ../data/review/era5w1_window_start.txt)" || exit 1
  OM_KEY_FILE="$HOME/Developer/safeascent-private/.openmeteo-pro"; [ -s "$OM_KEY_FILE" ] && [ "$(stat -f %Lp "$OM_KEY_FILE")" = 600 ] || { echo "refusing: $OM_KEY_FILE missing, empty or not mode 600" >&2; exit 1; }
  OPEN_METEO_API_KEY="$(tr -d '[:space:]' < "$OM_KEY_FILE")" || exit 1
  [ -n "${OPEN_METEO_API_KEY:-}" ] || { echo "refusing: OPEN_METEO_API_KEY missing" >&2; exit 1; }
  export OPEN_METEO_API_KEY
  bg_start ../data/review/logs/era5w1_topup_prod.log INGMOD app.pipelines.era5_window topup --window-start "$W" \
    --initial-window --max-units 1500000 )
```

`--max-units 1500000` is the dry run's total plus about 10%; the window cap is cumulative, so a rerun after a stop
continues inside it and buys nothing it already holds (idempotent: archived years and stored days are never bought
again). Duration: one to two days wall time, in `bg_start` slices if the 10-minute tool limit applies.

**Stop conditions (STOP: run nothing further on production, report):**

- Any `source_ingest_log` problem containing `HTTP 403` or "requires the API Professional or Enterprise plan" (the
  archive refused the key). Observed on the rehearsal: see below. Check after the first minute:
  `ANALYST_PSQL -At -c "SELECT status, left(validation_report->>'problems', 200) FROM source_ingest_log WHERE source IN ('era5_fill', 'era5_normals') ORDER BY started_at DESC LIMIT 3"`.
- The run's JSON has `fill.stopped_after_failures`, `normals.stopped_after_failures` or `stopped_window_closed` true,
  or `fill.failed + fill.rejected + normals.failed + normals.rejected` above 0, or exit status 1.
- `units_spent_window` above 1,500,000, or above the dry run's `total_units` by more than 5%.
- After the run: `SELECT count(*) FROM internal.weather_archive` differs from 41,000 (4,100 buckets x 10 years; plus
  10 per bucket `register` added) by more than 1%; or any due bucket is left `pending` while the run reported no
  stop (`SELECT count(*) FROM cell_normals_status WHERE status = 'pending'` must be 0).
- `cell_daily_conditions` lost ERA5 rows: `SELECT count(*) FROM cell_daily_conditions WHERE record_kind = 'era5'`
  taken before a rerun must never go down. **This holds for the first run (and its reruns) only:** production holds
  no ERA5 rows today, so nothing is older than the 3-year window. From the first January top-up on, the prune moves
  route years older than 3 years into the archive and the count drops by design; then the check is instead
  `prune.archive.years_refused = 0` in the run JSON and no `era5_archive_prune` row with status `rejected`.

Expected after a complete run: `internal.weather_archive` about 41,000 rows (26,817 `bought`, about 14,200
`derived`), about 276 MB (6,740 bytes/row measured); `normals.years_bought` 26,817 over the whole window;
`units_spent_window` about 1,363,000. A rerun's dry run: `normals_units 0`, `normals_buckets_due 0`.

**Rehearsal on `archive-rehearsal` (2026-12-22).** Prod copy at `0010`; `internal.weather_archive` created from
`0021`'s offline SQL as migrator (alembic_version left at `0010`; that copy predates the re-chain and has no prune
functions, which the slice does not call), ingest SELECT/INSERT/UPDATE and analyst SELECT granted by hand. A 4-bucket
Denver slice (route series 3183935, 3193935, 3193940; incident series 3523935) under initial window 2026-12-22,
code `feat/weather-archive` at `7681dc0`, the key from the C3-1 file.

- ~16:05 UTC, key on Standard: every request refused (`HTTP 403 ... Professional or Enterprise plan`); the branch
  log books 2,635 units for those refused attempts (the code books every sent attempt; Open-Meteo most likely
  billed none). Nothing written.
- **18:14 UTC, key on Professional, `--max-units` equivalent 2,000 above the branch's earlier spend: all ok.**
  - Dry-run estimate fill 1,281 + normals 549 (21 years) = **1,830; billed 1,830** (fill 1,281 over 8 chunks,
    `failed 0`, `rejected 0`, `edge_trimmed 1`; normals 549, `years_bought 21`). Window spend 2,635 -> 4,465.
  - Archive: **40 rows**, 21 `bought` (2016-2022 for each route bucket), 19 `derived` (2023-2025 for each route
    bucket, 2016-2025 for the incident bucket); no NULL tmax day; about 5,850-6,150 bytes per row
    (`pg_column_size`), so the 276 MB full-run estimate stands.
  - Normals: 4 buckets `complete`, `n_years 10`, 12 normals + 366 climatology rows each; incident bucket
    `derived`, route buckets bought.
  - Recompute from the archive (the same buckets again): 0 units, 0 years bought, every normals and climatology
    value identical to the first run; and identical (as REAL) to an in-memory computation from the archived days
    for all 4 buckets.
  - Top-up dry run afterwards: `normals_due 0`, `normals_units 0`. Fill still prices **28 units**: one chunk
    2026-09-17..2026-12-17 for the 4 series, the once-per-window 90-day re-fetch plus the 2 lag-edge days the run
    trimmed (spans end 2026-12-15, before the window's lag edge 2026-12-17). Expected, as the C3 run sheet's "done"
    rule (`fill.chunks == fill.pending_lag_edge + fill.edge_trimmed`) allows.
  - January projection for these 4 series (2027-01-20): fill 36 units, normals 0.
  - `cell_daily_conditions`: 17,839 ERA5 rows for the 4 series (3 x 1,445 from 2023-01-01, plus the incident
    series from 1989-12-26).

**Expected full-run counts** (from the rehearsed dry run and the slice's per-bucket figures): `units_spent_window`
about 1,363,000 (fill 659,605 + normals 701,073 + the 9 unregistered route buckets' ~2,600); archive about 41,090
rows after `register` (4,109 due buckets x 10), about 26,880 `bought` (3,840 route buckets x 7) and the rest
`derived`; every due bucket `complete` or `insufficient`, none `pending`; a rerun's dry run `normals_units 0` and
fill only the lag-edge re-fetch (about 7 units per series whose span was trimmed).

## 4. Restore

Primary, for any STOP after Step 2: restore `production` from `pre-d3`. This is the path every earlier stage named
("Neon Console"); it has never been run on this project. Console: project `safeascent`, branch `production`,
Restore, source `pre-d3` (head). CLI equivalent (from `neonctl branches restore --help`, not run here):

```bash
neonctl branches restore production pre-d3 --project-id still-morning-74008008 --preserve-under-name production-before-restore-2026-12-22
```

After a restore: `MIG current` must print `0010_accident_route_links` and `accidents_clean` `3021`; then re-run
`OWNER_PSQL -f db/roles/verify_roles_phase2.sql`. Not checked: how Neon treats the other branches whose parent is
`production` (12 branches exist today) when `production` itself is restored; read Neon's restore notes before
relying on it, or restore in the Console, which shows the effect first. The app services are down and auto-deploy is
off, so a restore interrupts no traffic.

Partial rollbacks without a restore exist in the cited runbooks (D3 runbook "Rollback", 0014/0015 downgrades,
r5-v4 reverse imports). They are not rehearsed end to end and are not used unattended.

## 5. Not rehearsed (excluded until rehearsed)

- Steps 6-7 before 5b (a different order from the rehearsal).
- The C3 paid slices: S3's 20,000-unit branch slice (owner approved it on the newer practice copy, 2026-12-22) has
  not run, so 4d-4f have no rehearsal.
- The `pre-d3` restore itself.
- #74 (0019): 5047/5070 to the 15th (owner: yes) and the mid-month hold (owner: hold until the remaining lookups
  run). 0019 sits after 0013, so it cannot run before Stages E2-G.
- #73 (0020): written to replace Google points; the owner ruled on 2026-12-22 to keep them (OpenStreetMap first,
  Google as fallback), and the 277 uncertain matches go to an agent review first. Needs rework, then rehearsal.

## 6. Blockers

- **B1. Resolved 2026-12-22.** r3-v8 now leaves every `foreign_place` row unlinked (#54 `2ff333f`); 5b-10
  re-rehearsed on `chain5-rehearsal` with the 898-row no-state file and `d3-state-fix` (counts in Steps 5-10).
- **B7. No-state file row 2464.** `proposed_state` `Puebla` must become `Puebla, Mexico` before Step 5 (section 2);
  otherwise Step 5's third apply refuses and the session stops there (nothing written by that apply).
- **B2. C3 timing against "ONE weather run".** C3-10: a window started before 2027-01-06 buys the 2016-2025 normals;
  from 2027-01-06 every bucket is due again (up to 1,070,100 more units in January) and on 1 January the prune drops
  the 2023 rows of 3,836 series. One run means a window start on or after 2027-01-10. The owner picks the start
  date (S1).
  **Resolved by `feat/weather-archive` once merged (2026-12-22):** the archive keeps the 2016-2025 years and the prune
  keeps ERA5 rows, so a December run is not redone in January; January buys only the new year where the fill left
  it incomplete.
- **B3. Renewal date unverified.** The tier is confirmed (B6: the archive answered 200 after the upgrade); the renewal date decides whether the window sits in one billing month (C3-2).
- **B6. The archive rehearsal's paid calls were refused (2026-12-22). 403 resolved 2026-12-22.** The Open-Meteo
  key on Railway `backend` got `HTTP 403 ... requires the API Professional or Enterprise plan` from the customer
  archive host: the key was on Standard. The owner upgraded that same key to Professional; one archive request
  with it (one point, one day, one variable) then returned 200. C3-1 now reads the key from
  `~/Developer/safeascent-private/.openmeteo-pro` (exists, non-empty, mode 600, never printed), not from Railway.
  No guard refuses a key equal to the Railway runtime key: the owner has one key, now Professional, on both, so
  such a guard would refuse the only working key (phase 4 Task 21's two-key split is not in place). The rehearsal
  slice was rerun at 18:14 UTC with the Professional key: all ok, 1,830 units billed = the dry-run estimate (C3
  step). The re-chain is done on #75: `0015 -> 0021 -> 0011`, block 0021 ranked 10.4 in the role scripts.
- **B4. C3 has owner gates an agent cannot pass alone:** `owner_purchase_confirmed` (S1), and C3-3's "no
  Open-Meteo usage alert email" before `owner_units_confirmed_branch` and `owner_units_confirmed_prod`.
- **B5. PR state.** #70 is a draft on a stacked base; none of #53, #54, #69, #70 has a recorded independent review
  verdict, and CI has not reported on #54, #69 or #70. The #69/#70 `__main__.py` conflict must be resolved to the
  rehearsal's version (Gate M).

## 7. Duration

- Merge queue (#69, #53, #54, #70, with CI): about 30-45 minutes.
- Steps 1-5 (runnable today): about 40 minutes (the R5 apply about 15).
- Steps 5a-10: about 60 minutes (the r3 apply about 28).
- C3 (after B3, B4, B6): register minutes; dry run minutes; paid run one to two days of wall time.
