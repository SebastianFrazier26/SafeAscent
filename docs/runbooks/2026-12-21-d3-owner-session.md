# Owner session: same-day merges, states, added routes and route links, then the weather plan (2026-12-21)

One production session, with the owner present, for PRs #47, #49 (merged), #50, #51, #52, #53 and #54.
Owner sequencing (2026-12-21, choice b): merges, states, added routes and links first, then ONE weather run.
Owner ruling 2026-12-21 (mig-order): the added-routes migration runs now, so it is `0010s_supplemental_catalog`,
chained straight after `0010` (production's head) with `0011` after it. Everything below runs at 0010/0010s; #53's
`0014_multi_fatal_severity` still waits behind 0011-0013 (it matters only to training).

Every block runs from `<repo-root>/backend` (the main checkout on `main`, all PRs merged) with
`. scripts/runbook_helpers.sh`, `export PATH=<libpq or postgresql@16 bin>:$PATH`, `TARGET_HOST=production` and
`R=../data/review`. Agents prepare; only the session the owner talks to runs a production block, after the owner's
go-ahead.

Rehearsed end to end on the practice branch `chain-rehearsal` (`br-orange-resonance-ajuk7zqt`, reset to production
2026-12-22 01:28 UTC; code: integration branch `rehearsal/chain-2026-12-21`). Every expected number below is that
branch's. `mpc-2-rehearsal` is kept untouched (owner, 2026-12-21).

## Files (gitignored, in `../data/review/`; copy them into the main checkout first)

- `d3_state_backfill_proposals.csv`: the reviewed state backfill (140 rows, all owner-decided).
- `d3_supplemental_links.csv`: accident -> added route researched for it (271 rows, after the third links page).
- `r5v4_same_day-FILLED.csv`, `teton_merge_2026-12-21.csv`, `story_merge_2026-12-21.csv`: #52's answers.
- Branch evidence: `chain2_held.csv`, `chain2_kept.csv` (the proposals the branch applied), `chain2_plan_*.json`.

`data/manual/supplemental_routes.csv` (committed): 110 rows, 107 routes and 3 area-only entries (Central Buttress,
Toto, Sunset Rock), none still marked `check` (owner answers on the third links page, 2026-12-21).

## Blocks (about 50 minutes with the owner, 15 of them the R5 apply)

**1. Preflight (read-only).** `ANALYST_PSQL -At -c "select version_num from alembic_version"` prints
`0010_accident_route_links`; `git log -1` is `main` with the PRs merged; the files above exist.

**2. Snapshot `pre-d3`** (rollback point for the whole session), exactly as #52's runbook P2 with the name `pre-d3`
and `GATE_DIR=../data/review/gates_d3_prod`. Parent must be `br-restless-bar-ajw5zy4b`.

**3. Same-day merges (#52).** #52's runbook `docs/runbooks/2026-12-21-r5-v4-same-day-merge.md` P3-P5, unchanged
(imports, then `r5 --apply` with `bg_start`/`bg_wait`: 897 s on the branch). Expected: R5 dry run after the imports
`groups 46, review_pairs 0, review_pending 0, is_canonical=false 56`; after the apply `4854|46` (canonical, groups)
and `accidents_clean` 3007.

**4. Migrate to 0010s and grant (owner).**

```bash
MIG upgrade 0010s_supplemental_catalog && MIG current
OWNER_PSQL -q -f db/roles/grants_phase2.sql && OWNER_PSQL -q -f db/roles/verify_roles_phase2.sql | tail -1
```

Expected: `0010s_supplemental_catalog`; `phase 2 grants applied`; `ALL PHASE 2 ROLE CHECKS PASSED` (block 0010 now
grants `ingest` `UPDATE (state)` on `accidents`; block 0010s SELECT/INSERT/UPDATE on the two supplemental tables).
`grants_phase3.sql` waits for 0012 as before.

**5. States (#51, `d3-states`).**

```bash
ING d3-states --review-file $R/d3_state_backfill_proposals.csv            # dry run
ING d3-states --review-file $R/d3_state_backfill_proposals.csv --apply
ING d3-states --review-file $R/d3_state_backfill_proposals.csv            # rerun: proposed_total 0
```

Expected: `proposed_total 140`, `by_region {foreign: 132, us: 8}`, nothing quarantined; apply `applied 140`; rerun
`proposed_total 0, already_set 140`. Any `has_other_state`: STOP (the apply refuses).

**6. Added routes (#54).** `docs/runbooks/2026-12-21-supplemental-catalog.md` S2-S3:

```bash
INGMOD app.pipelines.supplemental_catalog plan --file ../data/manual/supplemental_routes.csv
INGMOD app.pipelines.supplemental_catalog apply --file ../data/manual/supplemental_routes.csv
INGMOD app.pipelines.supplemental_catalog plan --file ../data/manual/supplemental_routes.csv   # all unchanged
ANALYST_PSQL -At -c "SELECT catalog_source, count(*), count(*) FILTER (WHERE scorable) FROM canonical_routes GROUP BY 1"
```

Expected: `areas new 87, routes new 107, stored_not_in_file 0`, `file_sha256 296c0d61…` (any other hash means the
file changed since the rehearsal: STOP); second plan `unchanged 87/107`; `supplemental|107|107` next to
`mp|168055|163364`.

**7. Feature points.** `INGMOD app.pipelines.static_features points`. Expected `points 23413`,
`scorable_routes_no_tz 0`. Elevation and route features follow in the next `catalog_cycle run` (supplemental S4).

**8. Proposals on production (read-only), compared with the branch.**

```bash
ANALYSTMOD app.data.repair.held_links_v2 --out $R/d3_held_prod.csv --kept-out $R/d3_kept_prod.csv \
  --supplemental-file ../data/manual/supplemental_routes.csv --supplemental-links $R/d3_supplemental_links.csv
cmp $R/chain2_held.csv $R/d3_held_prod.csv && cmp $R/chain2_kept.csv $R/d3_kept_prod.csv
```

Expected: 463 rows: `link/high 319` (278 to added routes), `leave_unlinked/high 11` (11 of the owner's 12
place-only answers, each with its area), `leave_unlinked/low 1` (the twelfth, 2818: no area matches, so it stays
held), `deferred_foreign/high 132`; `routes_to_add 0`.
Both `cmp` silent; a difference is a STOP.

**9. Links (#50/#54, `d3-links`).**

```bash
ING d3-links --review-file $R/d3_held_prod.csv --kept-file $R/d3_kept_prod.csv           # dry run
ING d3-links --review-file $R/d3_held_prod.csv --kept-file $R/d3_kept_prod.csv --apply
ING d3-links --review-file $R/d3_held_prod.csv --kept-file $R/d3_kept_prod.csv --apply   # rerun
ANALYST_PSQL -At -c "select method, r10_version, count(*), count(route_id), count(area_id) from accident_legacy_links group by 1,2" \
  -c "select count(*), count(route_id), count(area_id) from accident_route_links"
ING r10
```

Expected dry run: `held {link_mp 41, link_supplemental 278, area_only 11, left_held_deferred_foreign_high 132,
left_held_leave_unlinked_low 1}`, `kept {pass_mp 27, pass_supplemental 1, keep 4}` (k2777, k2783, k3220, k4574),
`proposed_total 28`. Apply: `applied 28`, `legacy_links_written 331`. Rerun: `applied 0, already_recorded 28`,
`legacy_links_written 0`, `legacy_links_unchanged 331` (identical rows are left as they are, `run_id` included),
`held_linked_before 330`, `held_now 133`. Then `owner|d3-held-v2|330|319|11`, `owner|d3-kept-v1|1|1|0`;
`accident_route_links` 746 -> `1076|1065|11`. `r10`: `d3_decided 331`, `r3_unlinked 35`, `r3_unlinked_mismatch 98`,
`links {}`, `unresolved {}`. The 133 still held: 132 outside the US (deferred, owner) and accident 2818 (no route,
no place, owner res-2818).

**10. Acceptance (read-only).** `VERIFY tests/verify/test_phase2a_repair.py tests/verify/test_mp_catalog.py -q`:
on the branch 27 passed, 2 failed (`test_r3_no_trusted_rows_at_raw_fallback_points_and_no_alaska_text_below_55n`,
`test_cm_training_set_has_no_aac_placeholder_dates`), the two that already fail on the untouched `mpc-2-rehearsal`;
any other failure is a STOP.

## Then the weather plan (C3 run sheet)

After block 10, the C3 run sheet (`2026-11-15-prod-rollout.md`, "C3 run sheet", with #49's register step 4c). Its
4a gate (C3-4) now accepts only `0010s_supplemental_catalog` (changed 2026-12-22 from `0010_accident_route_links`, so
the window cannot start before this session); the owner confirms that changed revision when 4a runs, as C3-4 says.
Otherwise the sheet is unchanged. On the branch after block 9:

- before register: `era5_window plan --window-start <W> --initial-window` `total_units 1,733,720`, 2 unregistered
  route buckets (about 730 units, the added routes; production before this session showed 9 buckets, the border rule's);
- `era5_window register`: `border_rule_series 10`, `border_rule_accidents 1`, `route_series 4051`,
  `incident_series 269`, `series_total 4114`;
- after register: exact `total_units 1,733,720` (fill 660,749, normals 1,072,971 over 4,111 buckets),
  `over_plan_stop false`, the same for `W` = 2026-12-22 and 2027-01-10. About 1.73M of the 4.5M stop.

## Rollback

Primary: restore production from the `pre-d3` snapshot (Neon Console, as every prod stage).

Without the snapshot, in this order (as `migrator`, each a reviewed statement, owner present):

1. Delete D3's links: `DELETE FROM accident_legacy_links WHERE method = 'owner' AND r10_version LIKE 'd3-%'`.
2. Put the kept links back: for each `internal.accident_revisions` row with `field = 'mp_route_id'` and
   `rule_version = 'd3-kept-v1'`, set `accidents.mp_route_id` to its `old_value`; then restore `accidents.state`
   from the `d3-state-v1` rows' `old_value` (NULL) the same way. The revision rows stay as the audit trail.
3. Delete the supplemental rows (`feature_points` is keyed by point, not area: block 7's new points can stay,
   unused): `DELETE FROM canonical_routes WHERE route_id >= 8000000000; DELETE FROM
   canonical_areas WHERE area_id >= 8000000000; DELETE FROM supplemental_routes; DELETE FROM supplemental_areas;`.
4. `MIG downgrade 0010_accident_route_links` (refuses while any supplemental row remains), then the grants and
   verify scripts.

#52's merges have their own rollback order in its runbook.
