# Owner session: same-day merges, states, added routes and route links, then the weather plan (2026-12-21)

One production session, with the owner present, for PRs #47, #49 (merged), #50, #51, #52, #53 and #54.
Owner sequencing (2026-12-21, choice b): merges, states, added routes and links first, then ONE weather run.
Owner ruling 2026-12-21 (mig-order): the added-routes migration runs now, so it is `0010s_supplemental_catalog`,
chained straight after `0010` (production's head) with `0011` after it. Everything below runs at 0010/0010s.

## Session order

| # | Step | PR | Revision after | `accidents_clean` after (branch) |
|---|------|----|----------------|----------------------------------|
| 1-2 | Preflight, snapshot `pre-d3` | | 0010 | 3021 |
| 3 | Same-day merges: #52's runbook P1-P5, including P3b (#69: `r5-owner-merge` unscored file, then `r5_same_accident_2026-12-22.csv`) | #52, #69 | 0010 | 3001 (canonical/groups `4847|48`) |
| 4 | `MIG upgrade 0010s_supplemental_catalog`, grants, verify | #54 | 0010s | 3001 |
| 5 | `d3-states`: reviewed backfill (140), the non-US file (7), the no-state research file (898); 5a `d3-state-fix` (4) | #51, #54 | 0010s | 3001 |
| 5b | `r3` (r3-v8) dry run, row gate, apply: the backfilled foreign places get their country and leave | #54 | 0010s | 2564 |
| 6-7 | Added routes, feature points | #54 | 0010s | 2564 |
| 8-9 | Proposals (compared with the branch), links | #50, #54 | 0010s | 2564 |
| 9b | `MIG upgrade 0014_multi_fatal_severity`, grants, verify (#53's runbook, at its new chain position) | #53 | 0014 | 2564 |
| 9c | `0015_story_death_tags` and `mf-tags-import` (#70's runbook, once #70 is merged; it chains 0015 after 0014) | #70 | 0015 | 2564 |
| 10 | Acceptance checks | | 0014 (0015 with #70) | 2564 |
| C3 | Weather plan and window (C3 run sheet; its 4a gate needs 0014, or 0015 once #70 is merged) | #47, #49 | as above | 2564 |
| later | 0011-0013 (Stages E2, F, G) | | 0013 | |

Chain (main session, 2026-12-22, so the owner's order works and training is not blocked): 0010 -> 0010s -> 0014 ->
0015 -> 0011 -> 0012 -> 0013. 0014 and 0015 depend on nothing 0011-0013 create (they change only the
`accidents_clean` views and add `internal.story_death_tags`), and 0011-0013 never read those views; the grant and
verify scripts rank blocks in chain order, not number order.

TODO (main session, open): the owner excluded nine "tagged, outside the US, country blank" records; the non-US file
holds seven. Add the two missing rows to `d3_state_backfill_nonus_2026-12-22.csv` (or confirm seven) before block 5.

Every block runs from `<repo-root>/backend` (the main checkout on `main`, all PRs merged) with
`. scripts/runbook_helpers.sh`, `export PATH=<libpq or postgresql@16 bin>:$PATH`, `TARGET_HOST=production` and
`R=../data/review`. Agents prepare; only the session the owner talks to runs a production block, after the owner's
go-ahead.

Rehearsed end to end on the practice branch `chain-rehearsal` (`br-orange-resonance-ajuk7zqt`, reset to production
2026-12-22 04:22 UTC; code: integration branch `rehearsal/chain-2026-12-21`, which also carries #69). Every expected number below is that
branch's. `mpc-2-rehearsal` is kept untouched (owner, 2026-12-21).

## Files (gitignored, in `../data/review/`; copy them into the main checkout first)

- `d3_state_backfill_proposals.csv`: the reviewed state backfill (140 rows, all owner-decided).
- `d3_supplemental_links.csv`: accident -> added route researched for it (271 rows, after the third links page).
- `d3_state_backfill_nonus_2026-12-22.csv`: 7 more non-US places for blank-state records (owner, death-tags
  sheet 2026-12-22: "exclude them as non-US"; 6 Canada, 1 Mexico).
- `r5v4_same_day-FILLED.csv`, `teton_merge_2026-12-21.csv`, `story_merge_2026-12-21.csv`: #52's answers;
  `r5_unscored_owner_merge_2026-12-22.csv`, `r5_same_accident_2026-12-22.csv`: #69's (P3b).
- `$P/no_state_research_2026-12-22.csv` (`$P` = `~/Developer/safeascent-private/manual`, private): the
  owner-reviewed no-state research, 996 rows, 898 `agree` (563 US, 335 non-US). **Row 2464 must read
  `Puebla, Mexico`** (the value the non-US file already wrote), not `Puebla`: as the file stands the apply refuses
  (`has_other_state 1`). The rehearsal used a copy with only that cell changed.
- Branch evidence (re-rehearsal 2026-12-22 under the no-links rule, `chain5-rehearsal`): `chain5/held.csv`,
  `chain5/kept.csv` (the proposals the branch applied), `chain5/r3_dry.json`, `chain5/r3_ids.txt` (the 671 accidents
  r3-v8 changed), `chain5/plan_pre.json`. The `chain3_*` files are from before the ruling and no longer match.

`data/manual/supplemental_routes.csv` (committed): 110 rows, 107 routes and 3 area-only entries (Central Buttress,
Toto, Sunset Rock), none still marked `check` (owner answers on the third links page, 2026-12-21).

## Blocks (about 85 minutes with the owner: 15 of them the R5 apply, about 35 the r3 apply)

**1. Preflight (read-only).** `ANALYST_PSQL -At -c "select version_num from alembic_version"` prints
`0010_accident_route_links`; `git log -1` is `main` with the PRs merged; the files above exist.

**2. Snapshot `pre-d3`** (rollback point for the whole session), exactly as #52's runbook P2 with the name `pre-d3`
and `GATE_DIR=../data/review/gates_d3_prod`. Parent must be `br-restless-bar-ajw5zy4b`.

**3. Same-day merges (#52, #69).** #52's runbook `docs/runbooks/2026-12-21-r5-v4-same-day-merge.md` P1-P5 with
#69's P3b (its P2 snapshot is this session's `pre-d3`; skip a second one). On the branch: the three P3 files, then
P3b's `r5-owner-merge` (`imported 12`) and `r5-import` of `r5_same_accident_2026-12-22.csv` (`imported 4`, the four
`distinct->merge`); R5 dry run after them `groups 48, review_pairs 0, review_pending 0, is_canonical=false 63`;
`r5 --apply` with `bg_start`/`bg_wait` (897 s); after it `4847|48` (canonical, groups) and `accidents_clean` 3001.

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

Then the same three lines with `--review-file $R/d3_state_backfill_nonus_2026-12-22.csv`, then with
`--review-file $P/no_state_research_2026-12-22.csv`.

Expected: first file `proposed_total 140`, `by_region {foreign: 132, us: 8}`, nothing quarantined, apply
`applied 140`, rerun `proposed_total 0, already_set 140`; second file `applied 7`, `by_region {foreign: 7}`; third
file `proposed_total 891`, `already_set 7` (the non-US file's seven), `by_region {foreign: 335, us: 563}`, `applied
891`, rerun `already_set 898`. Any `has_other_state`: STOP (the apply refuses). `accidents_clean` is still 3001:
`country` is r3's to set (5b). After 5 and 5a: 1038 accidents carry a `d3-state-v1` revision.

**5a. Wrong recorded states (`d3-state-fix`, owner 2026-12-22).** Before the r3o agent-point imports (#73):
those imports refuse a point whose state differs from the recorded one, so 2726, 4723, 3569 and 3618 import only
after this step.

```bash
ING d3-state-fix --review-file $P/state_corrections_2026-12-22.csv            # dry run
ING d3-state-fix --review-file $P/state_corrections_2026-12-22.csv --apply
ING d3-state-fix --review-file $P/state_corrections_2026-12-22.csv            # rerun: proposed_total 0
```

`$P` is `~/Developer/safeascent-private/manual` (the file is private, never committed). Expected: `proposed_total 4`
(`state=New Jersey` 2, `state=Tennessee` 2), nothing quarantined, apply `applied 4`, rerun `already_set 4`. Any
`state_changed_since_review`: STOP (the apply refuses). Undo: the `d3-state-fix-v1` revisions hold each old value.
Since r3-v9 (2026-12-23) r3 reads the latest `d3-state-fix` revision over the snapshot state, so restoring
`accidents.state` alone is not an undo: also delete the `d3-state-fix-v1` revisions (or record a superseding
`d3-state-fix` revision carrying the old state) before any r3 rerun, or r3 re-applies the correction.

**5b. r3 (r3-v8): the backfilled places get their country.** r3 reads the frozen snapshot, where these 1038 states
are blank; r3-v8 reads the `d3-state-v1` value for a blank snapshot state (never over a stated one), so a backfilled
foreign place becomes `foreign_place` (country CA/MX, point cleared, as r3 treats every foreign row) and leaves
`accidents_clean`, with no route link (owner 2026-12-22, "'leave out' should mean no links too": a snapshot link
is never restored, and a live one is cleared, audited). A new rule version, so every field is re-decided; the dry run's `would_change_ids` must be
exactly the backfilled accidents.

```bash
save_once $R/d3_r3_dry_prod.json ING r3 >/dev/null || exit 1
ANALYST_PSQL -At -c "select distinct accident_id from internal.accident_revisions where rule_version = 'd3-state-v1' order by 1" > $R/d3_backfilled_ids_prod.txt
python3 -c 'import json,sys; d=json.load(open(sys.argv[1])); got=d["would_change_ids"]; want=[int(x) for x in open(sys.argv[2]).read().split()]
print(len(got), d["would_change"]); sys.exit(0 if set(got) <= set(want) and len(got) == 671 else 1)' $R/d3_r3_dry_prod.json $R/d3_backfilled_ids_prod.txt || { echo "r3 would change rows outside the backfill: STOP" >&2; exit 1; }
bg_start $R/logs/d3_r3_apply_prod.log ING r3 --apply      # about 28 minutes on the branch; bg_wait until 0
```

Expected (branch, re-rehearsed 2026-12-22 on `chain5-rehearsal`): `would_change` `country 671, geocode_method 670,
geocode_precision 202, latlon 464, mp_route_id 5`, 671 ids, all backfilled (the other 367 backfilled rows are
park-service rows r3 already labelled `nps_source`/US); `links_cleared` `foreign_place 132` (snapshot links, already
NULL live, so nothing to write); apply `applied 2012` (1663 s). Changed: 467 `foreign_place` (463 CA, 4 MX:
coordinates cleared, no link), 192 `fallback_state`, 5 `route_link`, 4 `source_geocode`, 1 `state_level_route`, 2
`fallback_state_contradiction` (all US); 5 snapshot links restored (`route_link_restored`, all US). After:
canonical/groups `4847|48` unchanged, `accidents_clean` 2564; non-US rows `CA 464`, `MX 4`, none with
`mp_route_id`; `accident_route_links` 751.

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
cmp $R/chain5/held.csv $R/d3_held_prod.csv && cmp $R/chain5/kept.csv $R/d3_kept_prod.csv
```

Expected: 458 held rows: `deferred_foreign/high 132` (the Canadian rows whose link r3-v8 no longer restores; they
stay held and unlinked), `link/high 314`
(278 to added routes), `leave_unlinked/high 11` (11 of the owner's 12 place-only answers, each with its area),
`leave_unlinked/low 1` (the twelfth, 2818: no area matches, so it stays held); the 326 non-deferred rows are
byte-identical to the pre-ruling `chain3_held.csv`; `routes_to_add 0`; 513 kept-link conflicts (611 before the
ruling: 98 of them were Canadian rows with a restored link).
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

Expected dry run: `held {link_mp 36, link_supplemental 278, area_only 11, left_held_deferred_foreign_high 132,
left_held_leave_unlinked_low 1}`,
`kept {pass_mp 27, pass_supplemental 1, keep 4}` (k2777, k2783, k3220, k4574), `proposed_total 28`. Apply:
`applied 28`, `legacy_links_written 326`. Rerun: `applied 0, already_recorded 28`, `legacy_links_written 0`,
`legacy_links_unchanged 326` (identical rows are left as they are, `run_id` included), `held_linked_before 325`,
`held_now 133`. Then `owner|d3-held-v2|325|314|11`, `owner|d3-kept-v1|1|1|0`; `accident_route_links` ->
`1076|1065|11`. `r10`: `d3_decided 326`, `r3_unlinked 35`, `r3_unlinked_mismatch 98`, `legacy_conflict 507`,
`links {}`, `unresolved {}`. Still held: the 132 Canadian rows and 2818 (no route, no place, owner res-2818).
`accidents_clean` stays 2564; the 468 non-US rows have no `mp_route_id` and no `accident_route_links` row.

**9b. Multi-fatal severity (#53).** #53's runbook `docs/runbooks/2026-12-21-0014-multi-fatal.md` P-blocks
(its prod gate now expects `0010s_supplemental_catalog`): `MIG upgrade 0014_multi_fatal_severity`, then the owner runs
`grants_phase2.sql`/`verify_roles_phase2.sql` (and phase 3's once 0012 exists). Expected on the branch:
`0014_multi_fatal_severity`; `accidents_clean` 2564, of which `severity_level = 'multi_fatal'` 8 (park-service
deaths only, before 9c's story tags).

**9c. Story death tags (#70).** When #70 is merged: its runbook's 0015 blocks (`MIG upgrade 0015_story_death_tags`,
grants, `mf-tags-import`). Rehearsed on `chain-rehearsal` at this position (2026-12-22, after block 9b): P3b check
`12|4|3`, `MIG current` `0015_story_death_tags`, `ALL PHASE 2 ROLE CHECKS PASSED`, `mf-tags-import` dry run and apply
`rows 97, tag 48, no 49, inserted 48, multi_fatal_before 8, multi_fatal_after 52`; `accidents_clean` 2564, 52
`multi_fatal`. Acceptance checks after it: 27 passed, the same 2 known failures.

**10. Acceptance (read-only).** `VERIFY tests/verify/test_phase2a_repair.py tests/verify/test_mp_catalog.py -q`:
on the branch 27 passed, 2 failed (`test_r3_no_trusted_rows_at_raw_fallback_points_and_no_alaska_text_below_55n`,
`test_cm_training_set_has_no_aac_placeholder_dates`), the two that already fail on the untouched `mpc-2-rehearsal`;
any other failure is a STOP.

## Then the weather plan (C3 run sheet)

After block 10, the C3 run sheet (`2026-11-15-prod-rollout.md`, "C3 run sheet", with #49's register step 4c). Its
4a gate (C3-4) now accepts only `0010s_supplemental_catalog` (changed 2026-12-22 from `0010_accident_route_links`, so
the window cannot start before this session); the owner confirms that changed revision when 4a runs, as C3-4 says.
Otherwise the sheet is unchanged. On the branch after block 10 (the same totals as before 5b: the foreign rows
have no point, so they had no weather series; re-checked on `chain5-rehearsal` with the 898-row file: the
pre-register plan is identical, `chain5/plan_pre.json`; `register` was not re-run there):

- before register: `era5_window plan --window-start <W> --initial-window` `total_units 1,733,720`, 2 unregistered
  route buckets (about 730 units, the added routes; production before this session showed 9 buckets, the border rule's);
- `era5_window register`: `accident_tz_changed 20`, `border_rule_series 10`, `border_rule_accidents 1`,
  `route_series 4051`, `incident_series 269`, `series_total 4114`;
- after register: exact `total_units 1,733,720` (fill 660,749, normals 1,072,971 over 4,111 buckets),
  `over_plan_stop false`, the same for `W` = 2026-12-22 and 2027-01-10. About 1.73M of the 4.5M stop.

## Rollback

Primary: restore production from the `pre-d3` snapshot (Neon Console, as every prod stage).

Without the snapshot, in this order (as `migrator`, each a reviewed statement, owner present):

1. Delete D3's links: `DELETE FROM accident_legacy_links WHERE method = 'owner' AND r10_version LIKE 'd3-%'`.
2. Put the kept links back: for each `internal.accident_revisions` row with `field = 'mp_route_id'` and
   `rule_version = 'd3-kept-v1'`, set `accidents.mp_route_id` to its `old_value`. Then undo r3-v8 the same way, every
   field from its `r3-v8` revisions' `old_value` (location, labels, country, the 5 restored links and the cleared ones), and restore
   `accidents.state` from the `d3-state-v1` rows' `old_value` (NULL). The revision rows stay as the audit trail.
3. Delete the supplemental rows (`feature_points` is keyed by point, not area: block 7's new points can stay,
   unused): `DELETE FROM canonical_routes WHERE route_id >= 8000000000; DELETE FROM
   canonical_areas WHERE area_id >= 8000000000; DELETE FROM supplemental_routes; DELETE FROM supplemental_areas;`.
4. `MIG downgrade 0010_accident_route_links` (refuses while any supplemental row remains), then the grants and
   verify scripts.

#52's merges have their own rollback order in its runbook.
