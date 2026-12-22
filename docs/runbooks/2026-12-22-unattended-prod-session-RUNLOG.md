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
| Step 1 onward | - | not run | **STOP** |

## STOP before Step 1

Section 0 of the runbook: "The blocks run only in the session the owner talks to (the main session), never in a
subagent." This session was a subagent. The owner ruling of 2026-12-22 replaces the "owner present" and "written
go-ahead" lines only, not this one. Nothing was run against production or Neon: no preflight query, no `pre-d3`
snapshot, no migration, no import. Production is unchanged by this session.
