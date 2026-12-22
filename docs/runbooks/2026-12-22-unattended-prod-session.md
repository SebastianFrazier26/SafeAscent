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

Every expected number below is from the rehearsal on Neon branch `chain-rehearsal` (`br-orange-resonance-ajuk7zqt`,
reset from production 2026-12-22 04:22 UTC), code `rehearsal/chain-2026-12-21` at `e1d7726` (= #70 with #53 and #54
inside it, plus #69), evidence in that worktree's `data/review/chain3_*` and `logs3/`.

## 0. Ground rules for this session

- Production stays as it is outside these steps. **Railway auto-deploy is OFF** (owner, 2026-12-21 night) and stays
  off: re-enabling it ("Wait for CI", then auto-deploy) is a relaunch (Stage G) step, not this session's. Merging to
  `main` deploys nothing. Do not run `railway up`, `railway redeploy` or change any Railway setting. The only Railway
  call allowed is the read of `OPEN_METEO_API_KEY` into a block's subshell (C3-1), never printed.
- Never print a secret or a connection string. Neon calls use `--no-secrets`. `TARGET_HOST` is always explicit.
- The blocks run only in the session the owner talks to (the main session), never in a subagent.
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
resolved exactly as on the rehearsal branch (`git show e1d7726:backend/app/data/repair/__main__.py`). `CHANGELOG.md`
and `CLAUDE.md` also conflict (text only).

**Gate M (read-only, after the last merge, in the main checkout fast-forwarded to `origin/main`).**

```bash
cd <repo-root> && git fetch -q origin && git checkout main && git merge --ff-only origin/main
git diff --stat e1d7726 HEAD -- backend/app/data backend/app/pipelines backend/alembic backend/db backend/scripts
( cd backend && uv run alembic heads )
```

Expected: the `git diff` prints nothing (checked 2026-12-22 on a trial merge of main + #69 + #70: the only backend
differences from `e1d7726` were `app/api/v1/mp_routes.py` and two tests, from #64 and main, which no block runs);
`alembic heads` prints one head, `0013_drop_legacy_weather (head)`. Anything else: STOP.

## 2. Input files (gitignored; copy into `<repo-root>/data/review/` before block 1)

Already in the main checkout: `r5v4_same_day.csv`, `r5v4_same_day-FILLED.csv`, `teton_merge_2026-12-21.csv`,
`story_merge_2026-12-21.csv`, `r5_unscored_owner_merge_2026-12-22.csv`, `r5_same_accident_2026-12-22.csv`,
`r5v4_r5_dry_branch.json`, `d3_state_backfill_proposals.csv`, `d3_state_backfill_nonus_2026-12-22.csv`,
`d3_supplemental_links.csv`, `multi_fatal_story_tags_2026-12-22.csv`.
Copy from the rehearsal worktree's `data/review/` (also in `~/Developer/SafeAscent-linksv2/data/review/`):
`chain3_held.csv`, `chain3_kept.csv`, `chain3_r3_dry.json`, `chain3_r3_ids.txt`, `chain3_plan_*.json`.
Must NOT exist yet: `gates_r5v4_prod/`, `gates_d3_prod/`, `gates_0014_prod/`, `gates_era5w1_prod/`.

## 3. Steps

Every block runs from `<repo-root>/backend` with `. scripts/runbook_helpers.sh`, the libpq `bin` on `PATH`,
`TARGET_HOST=production`, `R=../data/review`.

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
ING d3-states --review-file $R/d3_state_backfill_proposals.csv            # dry run
ING d3-states --review-file $R/d3_state_backfill_proposals.csv --apply
ING d3-states --review-file $R/d3_state_backfill_proposals.csv            # rerun
ING d3-states --review-file $R/d3_state_backfill_nonus_2026-12-22.csv
ING d3-states --review-file $R/d3_state_backfill_nonus_2026-12-22.csv --apply
ING d3-states --review-file $R/d3_state_backfill_nonus_2026-12-22.csv
```

Expected: first file `proposed_total 140`, `by_region {foreign: 132, us: 8}`, nothing quarantined, `applied 140`,
rerun `proposed_total 0, already_set 140`; second file `proposed_total 7`, `by_region {foreign: 7}`, `applied 7`,
rerun `proposed_total 0`. `accidents_clean` still `3001`. STOP on any `has_other_state` or other count.
(The D3 runbook's TODO about "nine vs seven" non-US rows is closed: 3094 and 3512 are in the 140-row file.)

### Step 5b. r3 (r3-v8) - D3 runbook block 5b. **HELD: see blocker B1.**

As rehearsed it restores 137 snapshot links (`route_link_restored`), 132 of them on Canadian rows. The owner ruled
on 2026-12-22 that "leave out" means no links too. Running 5b as rehearsed would write those links; changing the rule
first makes 5b unrehearsed. Do not run 5b or anything after it until B1 is resolved and re-rehearsed.

Rehearsed expectation, for the re-rehearsal to compare against: dry run `would_change` `country 147, geocode_method
146, geocode_precision 6, latlon 141, mp_route_id 137`, 147 ids, all in `d3_backfilled_ids_prod.txt`; apply
`applied 577` (about 35 minutes); after it `4847|48`, `accidents_clean` `2864`.

### Steps 6-7. Added routes and feature points - D3 runbook blocks 6-7 (needs #54). Held behind 5b (B1).

Rehearsed: `areas new 87, routes new 107, stored_not_in_file 0`, `file_sha256 296c0d61…` (other hash: STOP);
second plan `unchanged 87/107`; `supplemental|107|107` beside `mp|168055|163364`; `points 23413`,
`scorable_routes_no_tz 0`. These blocks touch only catalog tables, but the rehearsal ran them after 5b; running
them before 5b is a different order and is not done unattended.

### Steps 8-9. Proposals and links - D3 runbook blocks 8-9 (needs #50 on main, #54). Held behind 5b (B1).

Rehearsed: `cmp chain3_held.csv d3_held_prod.csv` and `cmp chain3_kept.csv d3_kept_prod.csv` silent; 326 held
(`link/high 314`, `leave_unlinked/high 11`, `leave_unlinked/low 1`); links dry run `proposed_total 28`; apply
`applied 28`, `legacy_links_written 326`; rerun `applied 0`, `held_now 1`; `accident_route_links` `1208|1197|11`;
`r10` `d3_decided 326`, `legacy_conflict 605`. These numbers depend on 5b's 137 restored links and will change
once B1 is fixed.

### Step 9b. `0014` multi-fatal severity - D3 runbook block 9b, 0014 runbook P2-P3 (needs #53). Held behind 5b.

Rehearsed: `MIG current` `0014_multi_fatal_severity`; phase 2 and phase 3 verify scripts pass (phase 3 only if
its objects exist; on prod at 0010s run only phase 2, as the D3 runbook says); `multi_fatal` `8`;
`accidents_clean` `2864`.

### Step 9c. `0015` story death tags - 0014 runbook T2 (needs #70). Held behind 5b.

Rehearsed: P3b check `12|4|3`; `MIG current` `0015_story_death_tags`; `ALL PHASE 2 ROLE CHECKS PASSED`;
`mf-tags-import` `rows 97, tag 48, no 49, inserted 48, multi_fatal_before 8, multi_fatal_after 52`; final `52`.

### Step 10. Acceptance (read-only) - D3 runbook block 10

```bash
VERIFY tests/verify/test_phase2a_repair.py tests/verify/test_mp_catalog.py -q
```

Rehearsed: 27 passed, 2 failed, exactly `test_r3_no_trusted_rows_at_raw_fallback_points_and_no_alaska_text_below_55n`
and `test_cm_training_set_has_no_aac_placeholder_dates` (both already fail on `mpc-2-rehearsal`). Any other
failure: STOP. Run this also at the end of a session that stops after Step 5 (then compare with the branch's
numbers at the same point, which were not recorded: report them, do not gate on them).

### Step C3. The one weather run, as the archive backfill (owner ruling 2026-12-22) - C3 run sheet S1-S3, 4a-4g.
**Not in this session yet: see B2-B4 and B6.**

Owner ruling 2026-12-22: run the weather history now; it is a full archive bought once, then topped up one year a
year, and nothing bought is deleted. Code: `feat/weather-archive` (spec
`docs/superpowers/specs/2026-12-22-weather-archive-design.md`). Normals keep every year they use in
`internal.weather_archive` (migration `0021`) and buy only the years neither the archive nor the stored ERA5 series
hold; the prune keeps ERA5 rows. So a December window no longer has to be redone in January (B2 no longer applies
once the archive code runs): January buys only the 90-day re-fetch, the new days, and at most the one new normals
year per bucket the fill did not complete.

**Prerequisites (each a STOP if missing):** `feat/weather-archive` merged with `0021` re-chained after the last
revision on `main`; prod migrated to `0021` (`MIG current` prints it), then `grants_phase2.sql` +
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
  OPEN_METEO_API_KEY="$(railway variable list --service backend --json | python3 -c 'import json,sys; print(json.load(sys.stdin).get("OPEN_METEO_API_KEY", ""))')" || exit 1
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
  taken before a rerun must never go down.

Expected after a complete run: `internal.weather_archive` about 41,000 rows (26,817 `bought`, about 14,200
`derived`), about 276 MB (6,740 bytes/row measured); `normals.years_bought` 26,817 over the whole window;
`units_spent_window` about 1,363,000. A rerun's dry run: `normals_units 0`, `normals_buckets_due 0`.

**Rehearsal on `archive-rehearsal` (2026-12-22, ~16:05 UTC).** Prod copy at `0010`; `internal.weather_archive`
created from `0021`'s offline SQL as migrator (alembic_version left at `0010`, as `0011-0013` cannot run on a prod
copy: `public.weather` is non-empty with no `r6_verify` row, and schema `model` is absent), with ingest
SELECT/INSERT/UPDATE and analyst SELECT granted by hand. A 4-bucket Denver slice (3 route series, 1 incident series)
under an initial window: planned fill 1,281 units, normals 549 (21 years). **Every paid request was refused:
`HTTP 403: This API endpoint requires the API Professional or Enterprise plan`** with the key read from Railway
`backend` (C3-1 line). Logged spend on the branch: 2,635 units (2 fill chunks, 2 normals batches; the code books
every sent attempt, a refused one included; Open-Meteo most likely did not bill a 403). Nothing was archived; the
slice buckets stay pending. The archive write, recompute and top-up paths are covered by the DB tests on
`feat/weather-archive`, not by a live paid call.

## 4. Restore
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

- 5b-9c and 10 under the 2026-12-22 "no links for left-out rows" ruling (B1).
- Steps 6-7 before 5b (a different order from the rehearsal).
- The C3 paid slices: S3's 20,000-unit branch slice (owner approved it on the newer practice copy, 2026-12-22) has
  not run, so 4d-4f have no rehearsal.
- The `pre-d3` restore itself.
- #74 (0019): 5047/5070 to the 15th (owner: yes) and the mid-month hold (owner: hold until the remaining lookups
  run). 0019 sits after 0013, so it cannot run before Stages E2-G.
- #73 (0020): written to replace Google points; the owner ruled on 2026-12-22 to keep them (OpenStreetMap first,
  Google as fallback), and the 277 uncertain matches go to an agent review first. Needs rework, then rehearsal.

## 6. Blockers

- **B1. Left-out rows keep their restored links.** r3-v8 (5b) restores 137 snapshot links, 132 on Canadian rows
  (plus 1 Mexican foreign row and 5 US rows among the 147 changed). Owner 2026-12-22: "'Leave out' should mean no
  links too". Needs a decision on the fix (r3 stops restoring a link on a row it marks `foreign_place`, or a
  separate audited clear after 5b), then the code, then a fresh rehearsal of 5b-10 on `chain-rehearsal` reset
  from production, with new expected counts for 8-9. Reading to confirm: the 5 US restored links stay (those rows
  are not left out).
- **B2. C3 timing against "ONE weather run".** C3-10: a window started before 2027-01-06 buys the 2016-2025 normals;
  from 2027-01-06 every bucket is due again (up to 1,070,100 more units in January) and on 1 January the prune drops
  the 2023 rows of 3,836 series. One run means a window start on or after 2027-01-10. The owner picks the start
  date (S1).
  **Resolved by `feat/weather-archive` once merged (2026-12-22):** the archive keeps the 2016-2025 years and the prune
  keeps ERA5 rows, so a December run is not redone in January; January buys only the new year where the fill left
  it incomplete.
- **B3. Plan tier and renewal date unverified.** Only the owner's Open-Meteo portal (S1), or the first paid call,
  shows that the key is Professional; the renewal date decides whether the window sits in one billing month (C3-2).
  The S3 branch slice would prove the tier (the archive refuses lower plans) for 20,000 units of allowance.
- **B6. The archive rehearsal's paid calls were refused (2026-12-22).** The Open-Meteo key on Railway `backend`
  got `HTTP 403 ... requires the API Professional or Enterprise plan` from the customer archive host. C3 cannot buy
  until a key the archive accepts is on Railway (or exported in the block). Also: `0021` sits after `0013` today, and
  `0011-0013` are Stages E2-G; for C3 to run before them, `0021` would have to be re-chained right after `0015`
  (it needs only `0004`'s schema `internal` and `0007`'s tables), and `verify_roles_phase2.sql`'s
  "presence matches alembic_version" check compares revision numbers, so it would need the same treatment as the
  `0014`/`0015`-before-`0011` order.
- **B4. C3 has owner gates an agent cannot pass alone:** `owner_purchase_confirmed` (S1), and C3-3's "no
  Open-Meteo usage alert email" before `owner_units_confirmed_branch` and `owner_units_confirmed_prod`.
- **B5. PR state.** #70 is a draft on a stacked base; none of #53, #54, #69, #70 has a recorded independent review
  verdict, and CI has not reported on #54, #69 or #70. The #69/#70 `__main__.py` conflict must be resolved to the
  rehearsal's version (Gate M).

## 7. Duration

- Merge queue (#69, #53, #54, #70, with CI): about 30-45 minutes.
- Steps 1-5 (runnable today): about 40 minutes (the R5 apply about 15).
- Steps 5b-10 (after B1 and a re-rehearsal of about 90 minutes): about 65 minutes (the r3 apply about 35).
- C3 (after B3, B4, B6): register minutes; dry run minutes; paid run one to two days of wall time.
