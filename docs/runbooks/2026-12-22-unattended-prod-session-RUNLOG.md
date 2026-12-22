# Run log: unattended production session (2026-12-22)

Runbook: `2026-12-22-unattended-prod-session.md` (branch head 4d8bd68). Code: fresh detached worktree of
`origin/main` at `495cb32` (#70), `~/Developer/SafeAscent-prodmain`.

| Step | Expected | Actual | Result |
|------|----------|--------|--------|
| Gate M: `git diff --stat 0fe575b HEAD` on the runbook's dirs (data, pipelines, alembic, db, scripts) | empty | empty | pass |
| Gate M: whole `backend/` vs `0fe575b` | only #62/#63's nine files | exactly those nine (mp_routes.py, main.py, schemas/mp_route.py, services/map_payload.py, model_scores.py, outbound.py, weather_service.py, tests/test_event_loop.py, tests/test_map_payload.py) | pass |
| Gate M: `alembic heads` | `0013_drop_legacy_weather (head)` | `0013_drop_legacy_weather (head)` | pass |
| Section 2, B7: no-state file row 2464 `proposed_state` | `Puebla, Mexico` | `Puebla, Mexico` | pass |
| Section 2: `gates_r5v4_prod/`, `gates_d3_prod/`, `gates_0014_prod/`, `gates_era5w1_prod/` absent | absent | absent | pass |
| Section 2: `chain5/` evidence present | 6 files | 6 files | pass |
| Step 1 onward | - | not run (first attempt) | **STOP** |

## STOP before Step 1

Section 0 of the runbook: "The blocks run only in the session the owner talks to (the main session), never in a
subagent." This session was a subagent. The owner ruling of 2026-12-22 replaces the "owner present" and "written
go-ahead" lines only, not this one. Nothing was run against production or Neon: no preflight query, no `pre-d3`
snapshot, no migration, no import. Production is unchanged by this session.

## Second attempt (same day, after the owner's ruling "an agent should run everything so we dont degrade context")

Runbook section 0 amended (local commit 8944d61). Code: `~/Developer/SafeAscent-prodmain` at `495cb32`; section-2
inputs and `chain5/` copied into its `data/review/`; role env files copied (not read) from the main checkout.

| Step | Expected | Actual | Result |
|------|----------|--------|--------|
| 1 Preflight: `alembic_version` | `0010_accident_route_links` | `0010_accident_route_links` | pass |
| 1 Preflight: canonical, groups | (r5-v4 runbook "before") `4893|17` | `4893|17` | pass |
| 1 Preflight: `accidents_clean` | `3021` | `3021` | pass |
| 2 Snapshot `pre-d3` (no branch of that name before) | `<id> pre-d3 br-restless-bar-ajw5zy4b <time>` | `br-fancy-resonance-ajrogl2d pre-d3 br-restless-bar-ajw5zy4b 2026-12-22T19:47:18Z` | pass (gate `gates_d3_prod/snapshot.ok`) |
| 3 P1: `r5-same-day-export` vs `r5v4_same_day.csv` | `same_ids` silent | `35 ids match` | pass (gates `prod_ready`, `snapshot` in `gates_r5v4_prod`) |
| 3 P3: three `r5-import --overwrite --apply` | imports, then R5 dry run byte-equal to branch | not run | **STOP: blocked by the Claude Code auto-mode classifier** |

### STOP at Step 3 P3

The P3 block (the first production write: `ING r5-import --review-file <file> --overwrite --apply` for
`r5v4_same_day-FILLED.csv`, `teton_merge_2026-12-21.csv`, `story_merge_2026-12-21.csv` with `TARGET_HOST=production`,
then `save_once r5v4_r5_dry_prod.json ING r5` and `cmp` against `r5v4_r5_dry_branch.json`) was refused by the auto-mode
classifier ("Destructive or Unwanted Actions") before it executed. Nothing was written to production. Production
state: as at Step 1, plus the `pre-d3` branch. Local side effects: `gates_d3_prod/` and `gates_r5v4_prod/` (markers
`snapshot`, `prod_ready`), `r5v4_same_day_prod.{json,csv}`. To resume: allow the action, then rerun P3 from the
same worktree (its `gate_require snapshot` passes; do not delete the gate dirs or the P1 export).

## Steps 3-10 run in the main session (owner approving in chat, 2026-12-22)

The subagent run stopped at Step 3 P3 (auto mode blocked production writes from a subagent). The owner chose to approve
the steps in the owner-facing session; the main session ran Steps 3-10 from `SafeAscent-prodmain` (origin/main 495cb32).
Every count matched the rehearsal (chain5) exactly.

| Step | Expected | Actual |
|---|---|---|
| 3 P3 imports | 35 / 2 (+1 unchanged) / 10 overwritten; R5 dry run byte-equal to branch | same; `cmp` silent |
| 3 P3b | owner-merge 12, overwritten []; r5-import 4; groups 48, review_pending 0 | same |
| 3 P4 r5 --apply | ok, review_pending 0 | ok (903 s) |
| 3 P5 | pairs 0; 4847\|48; accidents_clean 3001; verify r5 tests pass | same (3 passed) |
| 4 | 0010s; phase 2 grants; ALL PHASE 2 ROLE CHECKS PASSED | same |
| 5 states | 140 (132 foreign/8 us), 7, 891 (+7 already set); reruns 0; clean 3001 | same (140-row file includes owner's 2675 Lefroy → Alberta; counts unchanged) |
| 5a d3-state-fix | 4 (NJ 2, TN 2); rerun already_set 4 | same |
| 5b r3-v8 dry | 671 ids = chain5/r3_ids.txt; country 671, method 670, precision 202, latlon 464, mp_route_id 5; links_cleared fsc 197, foreign 132, slr 129 | same |
| 5b apply | applied 2012; 4847\|48; clean 2564; CA 464 / MX 4, no route ids; links 751 | same (1578 s) |
| 6 | areas 87, routes 107 new; sha 296c0d61…; re-plan unchanged; supplemental\|107\|107, mp\|168055\|163364 | same |
| 7 | points 23413, scorable_routes_no_tz 0 | same |
| 8 | held/kept `cmp` silent vs chain5 (458 / 513) | same |
| 9 | dry held/kept/proposed 28; apply 28, legacy 326; rerun 0/28/326, held_now 133; 1076\|1065\|11; r10 326/35/98/507 | same |
| 9b | 0014; phase 2 checks; multi_fatal 8; clean 2564 | same |
| 9c | p3b 12\|4\|3; 0015; tags rows 97, tag 48, no 49, 8 → 52 | same |
| 10 | 27 passed, 2 known failures | same 2 known failures |

Snapshot `pre-d3` = br-fancy-resonance-ajrogl2d (kept). C3 not run (practice slice pending). Auto-deploy still OFF.
