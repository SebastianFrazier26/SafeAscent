# Owner session: same-day merges, states, added routes and route links, then the weather plan (2026-12-21)

One production session, with the owner present, for PRs #47, #49, #50, #51, #52, #53 and #54 in that order of
merge. Owner sequencing (2026-12-21, choice b): merges, states, added routes and links first, then ONE weather run.
Every block below runs from `<repo-root>/backend` (the main checkout on `main`, all seven PRs merged) with
`. scripts/runbook_helpers.sh`, `export PATH=<libpq or postgresql@16 bin>:$PATH`, and `TARGET_HOST=production`.
Agents prepare; only the session the owner talks to runs a production block, after the owner's go-ahead.

Rehearsed end to end on the practice branch `chain-rehearsal` (`br-orange-resonance-ajuk7zqt`, cut from
production 2026-12-22 00:42 UTC, integration branch `rehearsal/chain-2026-12-21`). Every expected number below is
that branch's. `mpc-2-rehearsal` is kept as it is (owner, 2026-12-21).

## STOP first: the migration chain blocks Part B

Production is at `0010_accident_route_links`. `0014_multi_fatal_severity` (#53) and `0015_supplemental_catalog`
(#54) sit after `0011`, `0012` and `0013`, and `0013_drop_legacy_weather` refuses while `weather` holds rows
(83,204) without a passing `r6_verify` row, which R6 cannot produce as written (rollout runbook K6). So, as merged,
the added routes (Part B) cannot reach production before Stage G, which comes after the weather window, against
the owner's sequencing. The rehearsal got past 0013 only with `alembic stamp 0013_drop_legacy_weather` on the
practice branch (weather table kept); that shortcut is never for production.

Options for the owner (recommendation first):
- (a) Re-parent `0015_supplemental_catalog` (and, if wanted before training, `0014`) to follow `0010`, with `0011`'s
  `down_revision` moved after it. No database holds 0011+ except practice branches, so the edit is safe; it needs a
  small reviewed PR and a re-rehearsal of `MIG upgrade` only.
- (b) Keep the chain: run Part A now, the weather run (Part C) next, and Part B at Stage G. The 101 added routes then
  miss the one weather run (their 2 extra route buckets, about 730 units, would need a later top-up).

Part A needs none of this: it runs at 0010.

## Files (gitignored, in `../data/review/`)

- `d3_state_backfill_proposals.csv`: the reviewed state backfill (140 rows, all owner-decided).
- `d3_supplemental_links.csv`: accident -> added route researched for it (277 rows; 4860 -> sr112 Horseman).
- `r5v4_same_day-FILLED.csv`, `teton_merge_2026-12-21.csv`, `story_merge_2026-12-21.csv`: #52's answers.
- Branch evidence: `chain_held_v2d.csv`, `chain_kept_v2d.csv` (the files the branch applied), `chain_plan_final_*.json`.

`data/manual/supplemental_routes.csv` (committed): 112 routes, 101 loadable (11 still `check=yes`, left out until
the owner rules on them).

## Part A: at 0010 (about 35 minutes with the owner)

**A0. Preflight (read-only).** `ANALYST_PSQL -At -c "select version_num from alembic_version"` prints
`0010_accident_route_links`; `git log -1` is `main` with the seven PRs; the files above exist.

**A1. Snapshot `pre-d3a`** (rollback point for all of Part A), exactly as #52's runbook P2 with the name
`pre-d3a` and `GATE_DIR=../data/review/gates_d3_prod`. Parent must be `br-restless-bar-ajw5zy4b`.

**A2. Same-day merges (#52).** #52's runbook `docs/runbooks/2026-12-21-r5-v4-same-day-merge.md` P3-P5, unchanged
(imports, then `r5 --apply` with `bg_start`/`bg_wait`, about 15 minutes: 881 s on the branch).
Expected: R5 dry run after the imports `groups 46, review_pairs 0, review_pending 0, is_canonical=false 56`;
after the apply `4854|46` canonical/groups and `accidents_clean` 3007.

**A3. Grants (owner).** `grants_phase2.sql` now grants `ingest` `UPDATE (state)` on `accidents` (block 0010).

```bash
OWNER_PSQL -q -f db/roles/grants_phase2.sql && OWNER_PSQL -q -f db/roles/verify_roles_phase2.sql | tail -1
```

Expected: `phase 2 grants applied`, then `ALL PHASE 2 ROLE CHECKS PASSED`.

**A4. States (#51, `d3-states`).**

```bash
R=../data/review
ING d3-states --review-file $R/d3_state_backfill_proposals.csv            # dry run
ING d3-states --review-file $R/d3_state_backfill_proposals.csv --apply
ING d3-states --review-file $R/d3_state_backfill_proposals.csv            # rerun: proposed_total 0
```

Expected: `proposed_total 140`, `by_region {foreign: 132, us: 8}`, no quarantine; apply `applied 140`; rerun
`proposed_total 0, already_set 140`. Any `has_other_state`: STOP (a state arrived since review; the apply refuses).

**A5. Proposals on production (read-only), compared with the branch.**

```bash
ANALYSTMOD app.data.repair.held_links_v2 --out $R/d3_held_prod.csv --kept-out $R/d3_kept_prod.csv \
  --supplemental-file ../data/manual/supplemental_routes.csv --supplemental-links $R/d3_supplemental_links.csv
cmp $R/chain_held_v2d.csv $R/d3_held_prod.csv && cmp $R/chain_kept_v2d.csv $R/d3_kept_prod.csv
```

Expected summary: 463 rows; `link/high 313, link/low 12, add_route/high 3, add_route/low 2, leave_unlinked/high 1,
deferred_foreign/high 132`; `links_to_added_routes 284`. Both `cmp` silent. A difference: STOP and diff with the
owner (production changed since the branch was cut).

**A6. Links to MP routes now (#50/#54, `d3-links --mp-only`).**

```bash
ING d3-links --review-file $R/d3_held_prod.csv --kept-file $R/d3_kept_prod.csv --mp-only           # dry run
ING d3-links --review-file $R/d3_held_prod.csv --kept-file $R/d3_kept_prod.csv --mp-only --apply
ING d3-links --review-file $R/d3_held_prod.csv --kept-file $R/d3_kept_prod.csv --mp-only --apply   # rerun
ANALYST_PSQL -At -c "select method, r10_version, count(*) from accident_legacy_links group by 1,2" \
  -c "select count(*) from accident_route_links"
```

Expected dry run: `held {link_mp 41, area_only 1, waiting_supplemental 272, left_held_link_low 12,
left_held_add_route_high 3, left_held_add_route_low 2, left_held_deferred_foreign_high 132}`, `kept {pass_mp 28,
keep 3, waiting_supplemental 1}`, `proposed_total 28` (`mp_route_id`). Apply: `applied 28`,
`legacy_links_written 42`. Rerun: `applied 0, already_recorded 28`. Then `owner|d3-held-v2|42` and
`accident_route_links` 746 -> 788.

**A7. R10 still agrees (read-only).** `ING r10`: `links {}`, `unresolved {}`, `d3_decided 42` (not run on the branch
between A6 and B; B5's `r10` was).

Part A ends here. Keep `pre-d3a` until the owner says otherwise.

## Part B: added routes and their links (needs production at 0013, or option (a) above)

**B1. Snapshot `pre-d3b`**, as A1.

**B2. Migrate and grant.** `MIG upgrade 0014_multi_fatal_severity`, `MIG upgrade 0015_supplemental_catalog`, then
the owner runs `grants_phase2.sql`, `verify_roles_phase2.sql`, `grants_phase3.sql`, `verify_roles_phase3.sql`.
Expected: `0015_supplemental_catalog (head)`; `ALL PHASE 2 ROLE CHECKS PASSED`. (On the branch, at 0013 before
Stage F, `verify_roles_phase3.sql` failed only on `trainer can log in; trainer connection limit is 4`: trainer
login is a Stage F step.) `accidents_clean` stays 3007, 8 of them `multi_fatal`.

**B3. Added routes (#54).** `docs/runbooks/2026-12-21-supplemental-catalog.md` S2-S3:
`INGMOD app.pipelines.supplemental_catalog plan|apply --file ../data/manual/supplemental_routes.csv`.
Expected: `areas new 81, routes new 101, stored_not_in_file 0`; a second plan all `unchanged`;
`canonical_routes` `supplemental|101|101` (all scorable) next to `mp|168055|163364`.

**B4. Feature points.** `bg_start ../data/review/logs/d3_points_prod.log INGMOD app.pipelines.static_features points`.
Expected: `points 23410`, `scorable_routes_no_tz 0` (5 s on the branch). Elevation and route features follow in the
next `catalog_cycle run` (S4); the weather plan needs only the points.

**B5. The rest of the links.** The same A5 files (they are still the reviewed proposals):

```bash
ING d3-links --review-file $R/d3_held_prod.csv --kept-file $R/d3_kept_prod.csv           # dry run
ING d3-links --review-file $R/d3_held_prod.csv --kept-file $R/d3_kept_prod.csv --apply
ING d3-links --review-file $R/d3_held_prod.csv --kept-file $R/d3_kept_prod.csv --apply   # rerun
ING r10
```

Expected: dry run `held link_supplemental 272, link_mp 41, area_only 1`, `kept pass_supplemental 1, pass_mp 28`,
`proposed_total 29`, `held_linked_before 42`; apply `applied 1, already_recorded 28, legacy_links_written 315`;
rerun `applied 0, already_recorded 29`. `accident_legacy_links`: `owner|d3-held-v2|314`, `owner|d3-kept-v1|1`;
`accident_route_links` 1060 (273 on added routes). `r10`: `d3_decided 315`, `r3_unlinked 37`,
`r3_unlinked_mismatch 112`, `links {}`, `unresolved {}`. The 149 still held are 132 outside the US (deferred,
owner) and 17 for the owner page (12 links to routes still marked `check`, 5 routes still to research).

**B6. Acceptance (read-only).** `VERIFY tests/verify/test_phase2a_repair.py tests/verify/test_mp_catalog.py -q`:
on the branch 27 passed, 2 failed (`test_r3_no_trusted_rows_at_raw_fallback_points_and_no_alaska_text_below_55n`,
`test_cm_training_set_has_no_aac_placeholder_dates`), the same two that fail on the untouched `mpc-2-rehearsal`
(#52's runbook); any other failure is a STOP.

## Part C: the weather plan (then the C3 run sheet)

After A (and B, if it ran), the C3 run sheet (`2026-11-15-prod-rollout.md`, "C3 run sheet", with #49's
register step 4c) runs as written. On the branch, after A and B:

- before any register: `era5_window plan --window-start <W> --initial-window` `total_units 1,732,990`
  (9 unregistered route buckets, about 3,285 units, all from #49's border rule);
- after B4's points: `1,733,720`, 2 unregistered buckets left (about 730 units: the added routes);
- after `era5_window register` (`border_rule_series 10`, `border_rule_accidents 1`, `route_series 4051`,
  `incident_series 269`, `series_total 4114`): exact `total_units 1,733,720` (fill 660,749, normals 1,072,971,
  4,111 normals buckets), `over_plan_stop false`. The same for `W` = 2026-12-22 and 2027-01-10.

So the added routes cost about 730 units; the whole window about 1.73M of the 4.5M stop.

## Rollback

Part A: restore from `pre-d3a`. A finer undo, by rule version: `d3-state-v1` and `d3-kept-v1` revisions in
`internal.accident_revisions` hold every old value; D3's links are the `accident_legacy_links` rows with
`method = 'owner' AND r10_version LIKE 'd3-%'`. Part B: before B4, #54's supplemental runbook rollback; after B4,
restore from `pre-d3b`.

## Time

Owner present: A about 35 minutes (A2's apply 15), B about 15 minutes, C's plan a minute (the paid run is the C3
sheet's own session).
