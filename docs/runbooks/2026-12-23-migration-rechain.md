# Migration re-chain (2026-12-23)

The open migration PRs (#67, #68, #71, #73, #74, #75; #76 has no migration of its own) were written
against different heads. This puts them in one linear order. Revision ids are unchanged; only
`down_revision`, the `0011_exposure_index` link, the grant/verify ranks, tests and docs moved.

Production is at `0015_story_death_tags`. Main's head is `0013_drop_legacy_weather`, because main
already runs `0010 -> 0010s -> 0014 -> 0015 -> 0011 -> 0012 -> 0013`. 0011-0013 wait for the C3
weather run: 0013 drops `public.weather` only behind R6's evidence.

## Order

```
0015_story_death_tags            (prod is here)
-> 0016_search_trgm_indexes      #67  perf/search-trgm-index       rank 10.4
-> 0017_map_hidden_routes        #68  perf/map-hidden-routes-data  rank 10.5
-> 0020_accident_coord_source    #73  feat/r3-open-points          rank 10.6
-> 0021_weather_archive          #75  feat/weather-archive         rank 10.7
-> 0019_accident_date_confidence #74  feat/r2-lookup-dates         rank 10.8
-> 0011_exposure_index -> 0012_model_registry -> 0013_drop_legacy_weather   (main, C3 window)
-> 0018_route_daily_scores       #71  feat/daily-scores (#76 fix/unseen-area-calibration rides on it)
```

"rank" is the value `grants_phase2.sql`/`verify_roles_phase2.sql` give the revision, so a
database at that revision is checked as being before 0011.

Why this order (agent call, 2026-12-23):
- 0016, 0017, 0020, 0021 and 0019 need nothing from 0011-0013. Putting them before 0011 lets an owner
  session apply them now, without waiting for the C3 run. That follows the same pattern as 0010s, 0014 and 0015.
- 0018 needs `model.registry` (0012) and the ERA5 history, so it goes last, after 0013.
- 0020 before 0019: 0020 rebuilds `accidents_clean` on 0014/0015's column list as written, but refuses
  any extra column. 0019 cannot follow 0015 as written in either order (see below). With 0020 first,
  only 0019 needs its view body rebuilt.
- 0019 goes last in the pre-weather block. It is the one revision that cannot run as written, so the
  revisions before it stay applicable whatever is decided about 0019.
- Ids are kept because rehearsal branches (`archive-rehearsal` and others) already record some of them.
  Run order and number order already differ on main (0014, 0015 before 0011).

## Stacking and merge order

Each PR branch merges the branch before it (merge, not rebase). Merge them in this order:
#67 -> #68 -> #73 -> #75 -> #74. #71 is separate: its `down_revision` is main's 0013, so it depends
only on main and can merge any time after #74 (once C3 allows). #76 merges after #71.

On GitHub, retarget each PR's base so its diff shows only its own work: #68 on #67, #73 on #68,
#75 on #73, #74 on #75, #71 on main, #76 on #71.

Because 0020 is forward-only and now sits before 0011, the tests that downgraded across it were
changed on #73:
- `tests/test_migrations.py` gains `LAST_REVERSIBLE = "0017_map_hidden_routes"`.
- The 0003, 0004 and 0006 downgrade tests start there instead of at `PRE_WEATHER_DROP`.
- The 0011 downgrade test steps back one revision (`-1`).

## Tests (2026-12-23, local)

Every branch ran the offline suite with no Postgres, and all of it passed. Each branch also ran the
Postgres tests that touch migrations, on a local `postgis/postgis:16-3.4-alpine` with `jit = off`
(under amd64 emulation, JIT crashed the server).
The rebuild branch ran every Postgres test outside `tests/ml` and `tests/verify` (1,439):
1,432 passed, then the 6 downgrade tests above, which pass after the fix. #74 as it stands fails every
test that upgrades past 0019 (27 of them): that is the ruling above.

Second pass (2026-12-23): main was repaired by #82, which restored what #63's squash dropped. Main
(#82, #83, #80) was merged into #67, then down the stack: #68, #73, #75, #74. #71 merged main,
and #76 merged #71. Every conflict took main's restored content plus the branch's own change. 0019's
rebuild (`rechain/0019-view-rebuild-2026-12-23`) is merged into #74. That was a main-session call:
it fixes a known error, as 0019's docstring asks. It is logged as an agent call for the owner's review.

## 0019's view rebuild (merged into #74)

As first written, 0019's `EXPECTED_BEFORE`/`CLEAN_SELECT` described 0006's view. On any chain after
0014 its upgrade refused, and changed nothing:
`RuntimeError: 0019: accidents_clean is not the view this revision extends`. This was rehearsed.
Its docstring asks for the view body to be rebuilt when it is re-pointed. The rebuild was first
kept on `rechain/0019-view-rebuild-2026-12-23`, then merged into #74 in the second pass:
- `EXPECTED_BEFORE` becomes 0020's view.
- `CLEAN_SELECT` becomes 0020's SQL, verbatim, plus `accidents.date_confidence`.
- The downgrade rebuilds 0020's view, not 0006's.
- `test_migration_0019` pins `CLEAN_SELECT_0020` to 0020's own SQL.


## Production steps this changes (owner session)

- 4a's revision gate in the C3 run sheet (prod-rollout C3-4) accepts only `0015_story_death_tags`. If
  any of 0016-0019 runs before C3, the gate must accept the new pre-weather head instead (0019 once all
  five are in). The gate has not been changed.
- 0016 needs `backend/db/owner/extensions_search.sql` as the owner first.
- 0017 needs `backend/db/owner/data_map_hidden_routes.sql` after it, before the API deploy.
- 0019's downgrade drops the three clean views and loses their grants: rerun the grant and verify scripts after one.
- 0020 is forward-only (rollback = snapshot), as before.

## Rehearsal (2026-12-23, agent)

Branch `rechain-rehearsal-2026-12-23` (`br-late-wildflower-ajiu187i`), created from production at
06:19 UTC and deleted afterwards. The code was the chain above, with 0019 from the rebuild branch.
The run used `runbook_helpers.sh` `MIG`/`OWNER_PSQL`/`ANALYST_PSQL` with `TARGET_HOST` set to the branch host. No write went to production.

| step | result |
| --- | --- |
| owner `extensions_search.sql` | ok, 0.5 s |
| upgrade 0015 -> 0017, then downgrade 0017 -> 0015 | ok, 5.1 s / 2.4 s; 0 trigram indexes and no `map_hidden_routes` after |
| upgrade 0015 -> 0020 -> 0021 -> 0019 | ok, 4.3 / 2.3 / 2.3 s |
| `grants_phase2.sql` + `verify_roles_phase2.sql` at 0019 | ALL PHASE 2 ROLE CHECKS PASSED |
| owner `schema_model_phase3.sql`; upgrade -> 0012; **stamp** 0013; upgrade -> 0018 | ok, 2.6 / 1.7 / 2.8 s |
| `grants_phase2/3.sql`; `verify_roles_phase2.sql` at head | PASSED |
| downgrade 0018 -> 0013; **stamp** 0012; downgrade -> 0011 -> 0019 -> 0021 -> 0020 | ok, 2.0-2.9 s each |
| downgrade 0020 -> 0017 | refused as designed: `NotImplementedError: 0020 is forward-only` |
| upgrade 0020 -> 0019 with #74's unrebuilt 0019 | refused (`RuntimeError: 0019: accidents_clean is not the view this revision extends`); whole transaction rolled back, still at 0020 |
| upgrade again 0020 -> 0012, stamp 0013, -> head; grants; `verify_roles_phase2.sql` | PASSED |

Counts: `accidents_clean` was 2,564 rows, 52 `multi_fatal` and 232 deaths at 0015, and the same at
0019, after the downgrade to 0020 and at head. `accidents_clean_daily` stayed at 1,008. At 0019 the view
definition differs from 0015's only by the appended `coord_source` and `date_confidence`, so the death count
expression is unchanged. After the downgrade to 0020 it differs only by `coord_source`.

0013 was stamped, not run: production's `public.weather` holds 83,204 rows, and 0013 drops it only
behind an `ok` `r6_verify` row (C3). The earlier chain rehearsals did the same.

`verify_roles_phase3.sql` at head failed on this branch, for two reasons outside the re-chain:
- `trainer` can log in, with connection limit 4 (production's state).
- app/analyst grants on 0018's `model.*` tables are missing, because the rehearsal used #74's role scripts,
  not #71's `grants_phase3.sql`/`grants_daily_scores.sql`.

#71's own runbook covers those.

A full downgrade back to 0015 is not possible. 0013's downgrade raises and 0020 is forward-only, so
rolling back below them is a snapshot restore (take one before the owner session, as for every revision).

## Rehearsal of main (2026-12-31, agent)

Branch `rehearsal-main-2026-12-31` (`br-divine-resonance-aj2rt56g`), created from production at 05:41 UTC and kept. The code was main at `4cdd646`, so the merged tree, in the owner's session order. The run used `MIG`/`OWNER_PSQL`/`ANALYST_PSQL` with `TARGET_HOST` set to the branch host. No write went to production.

| step | result |
| --- | --- |
| `r11-fallback` (main) | dry run 4 `[5101, 5102, 5108, 5109]`; applied 4; rerun 0; acceptance 29 passed |
| r3-v9 rerun, main's tree | dry run refused at the read: `column "coord_source" does not exist` (0020's column; nothing written) |
| r3-v9 rerun, `e85181c` | dry run `[3618]`, three fields; applied 3, unchanged 15496; rerun `[]`; 1264 s |
| owner `extensions_search.sql`; upgrade 0015 -> 0016 -> 0017; owner `data_map_hidden_routes.sql` | ok; preview 2, `hidden_routes` 2; 2 trigram indexes |
| upgrade 0017 -> 0020 -> 0021 -> 0019; `grants_phase2.sql` + `verify_roles_phase2.sql` | ALL PHASE 2 ROLE CHECKS PASSED |
| main's r3 dry run at 0019 | `would_change_ids` `[]`: same result as the `e85181c` run |
| downgrade 0019 -> 0020; grants; verify | PASSED; then 0020 -> 0017 refused (`0020 is forward-only`) and left the branch at 0020 |
| upgrade 0020 -> 0019; grants; verify | PASSED |

Counts were the same at every gate: `accidents_clean` 2,564, `multi_fatal` 52, 232 deaths, `accidents_clean_daily` 1,008, `accident_route_links` 1,076 (1,065 routes, 11 areas). `coord_source` and `date_confidence` are null on all 4,910 rows. The branch is left at 0019.

The C3 4g files at 0019 gave 41 passed, 1 skipped and 5 failed. That is expected before C3, and this run was not the 4g gate. None of the 5 is caused by these steps:
- `test_accidents_raw_matches_live_row_count`: raw 4,790 against live 4,910.
- `test_every_clean_day_incident_has_a_seven_day_window`: 605 missing; it needs C3's weather.
- Three `test_mp_features` checks: 76 points pending a DEM read, 107 routes with no feature row, units 163,364 against 163,471 routes.

Only the seven-day window is filled by C3. The other 4 are an open owner question (not decided here): the raw-count check, and a features refresh that no step in the session or in C3 performs. As written, 4g would fail on them after C3.
