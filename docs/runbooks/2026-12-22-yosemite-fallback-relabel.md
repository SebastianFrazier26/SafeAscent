# R11 fallback relabel: the 4 Yosemite NPS rows (2026-12-22)

PR #77 made the facts loader store a trusted label on an R3 fallback point as `region_fallback` (no zone, no route match). Production still holds 4 NPS rows the loader inserted before that fix, at the Yosemite fallback point (37.865, -119.538), labelled `park_centroid`: accident_id 5101, 5102, 5108, 5109. The 85 older rows at that point are `region_fallback`/`fallback_state`. This is why `test_r3_no_trusted_rows_at_raw_fallback_points_and_no_alaska_text_below_55n` fails on production.

No existing step can fix them: R3 skips rows it did not label (`labelled_elsewhere`), and the loader inserts new rows only. The new repair step `r11-fallback` (`app/data/repair/facts_fallback.py`, rule `r11-fallback-v1`) re-decides every `facts_csv` row with the loader's own rule (`accident_facts.fallback_points`). Dry run by default; `--apply` writes through the repair framework, so each change is audited in `internal.accident_revisions` with its old value. It changes only `geocode_precision`. On production the 4 rows already hold no `tz` and no `mp_route_id`, and they are `non_climbing`, so `accidents_clean` does not change (2564 before and after on the rehearsal).

Same conventions as `2026-11-15-prod-rollout.md`: main checkout, from `backend/`, helpers only from `scripts/runbook_helpers.sh`, `TARGET_HOST` always explicit, STOP means STOP.

## Rehearsal result (2026-12-22, agent)

Branch `yosemite-relabel-rehearsal` (`br-late-mode-ajiz7swq`), created from production (`br-restless-bar-ajw5zy4b`) at 22:23 UTC, deleted after the run.

- Acceptance before: `VERIFY tests/verify/test_phase2a_repair.py tests/verify/test_mp_catalog.py -q`: 28 passed, 1 failed (the R3 fallback test).
- Dry run: `proposed_total` 4, `would_change` 4, `would_change_ids` `[5101, 5102, 5108, 5109]`, `tz_held_ids` `[]`, `route_held_ids` `[]`, `skipped` `{}`.
- Apply: `applied` 4, `unchanged` 0, `already_recorded` 0. 4 revision rows, `park_centroid` -> `region_fallback`.
- Dry rerun: `proposed_total` 0, `would_change_ids` `[]`. A second apply writes nothing (`applied` 0).
- Acceptance after: 29 passed, 0 failed. At the point: 89 rows `region_fallback` (4 `facts_csv`, 85 `fallback_state`), none with a zone or link.
- Restore SQL (below) rehearsed: the 4 rows went back to `park_centroid`.

## Production (OWNER-GO, owner present)

**STOP: wait for the owner's written go-ahead for prod in this session.** Prerequisite: the `fix/yosemite-fallback-rows` PR is merged and the main checkout is on `main` at that merge. Time: about 5 minutes.

**P1. Gate (read-only).** The dry run must name exactly the 4 rows, with no zone or link held and nothing skipped.

```bash
( cd <repo-root>/backend && . scripts/runbook_helpers.sh && export TARGET_HOST=production GATE_DIR=../data/review/gates_yosemite_prod || exit 1
  # PRODUCTION (read-only)
  for f in gate_pass gate_require save_once; do type "$f" >/dev/null 2>&1 || { echo "runbook helpers are stale: STOP" >&2; exit 1; }; done
  [ ! -e "$GATE_DIR" ] || { echo "$GATE_DIR exists: an earlier prod attempt; STOP, ask the owner" >&2; exit 1; }
  grep -q 'RULE_VERSION = "r11-fallback-v1"' app/data/repair/facts_fallback.py || { echo "checkout lacks r11-fallback: STOP" >&2; exit 1; }
  save_once ../data/review/yosemite_relabel_dry_prod.json ING r11-fallback || exit 1
  python3 -c '
import json, sys
d = json.load(open("../data/review/yosemite_relabel_dry_prod.json"))
got = (d["mode"], d["proposed_total"], d["would_change_ids"], d["tz_held_ids"], d["route_held_ids"], d["skipped"])
want = ("dry_run", 4, [5101, 5102, 5108, 5109], [], [], {})
sys.exit(0 if got == want else f"dry run differs from the rehearsal: {got}: STOP")' || exit 1
  gate_pass dry_ok )
```

**P2. Snapshot `pre-yosemite-relabel` immediately before the write.** Run once; if the branch exists, stop and ask the owner.

```bash
( cd <repo-root>/backend && . scripts/runbook_helpers.sh && export TARGET_HOST=production GATE_DIR=../data/review/gates_yosemite_prod || exit 1
  # PRODUCTION snapshot
  gate_require dry_ok || exit 1
  snap="$(neonctl branches create --project-id still-morning-74008008 --name pre-yosemite-relabel --parent production --no-secrets --output json \
    | python3 -c 'import json,sys; b=json.load(sys.stdin)["branch"]; print(b["id"], b["name"], b["parent_id"], b["created_at"])')" || exit 1
  printf '%s\n' "$snap"
  case "$snap" in *" pre-yosemite-relabel br-restless-bar-ajw5zy4b "*) gate_pass snapshot ;; *) echo "snapshot parent is not production: STOP" >&2; exit 1 ;; esac )
```

**P3. Apply.** One transaction. Expected `"applied": 4`, `"unchanged": 0`, `"already_recorded": 0`.

```bash
( cd <repo-root>/backend && . scripts/runbook_helpers.sh && export TARGET_HOST=production GATE_DIR=../data/review/gates_yosemite_prod || exit 1
  # PRODUCTION
  gate_require snapshot || exit 1
  save_once ../data/review/yosemite_relabel_apply_prod.json ING r11-fallback --apply || exit 1
  grep -Eq '"applied": 4[,}]' ../data/review/yosemite_relabel_apply_prod.json || { echo "applied is not 4: STOP" >&2; exit 1; }
  gate_pass applied )
```

**P4. Rerun and acceptance (read-only).** Expected: the dry rerun proposes nothing; `29 passed`, 0 failed; the 4 rows `region_fallback|facts_csv` with no zone or link; `accidents_clean` 2564 (unchanged).

```bash
( cd <repo-root>/backend && . scripts/runbook_helpers.sh && export TARGET_HOST=production GATE_DIR=../data/review/gates_yosemite_prod || exit 1
  # PRODUCTION (read-only)
  gate_require applied || exit 1
  ING r11-fallback | grep -Eq '"proposed_total": 0[,}]' || { echo "rerun still proposes changes: STOP" >&2; exit 1; }
  VERIFY tests/verify/test_phase2a_repair.py tests/verify/test_mp_catalog.py -q || { echo "acceptance failed: STOP" >&2; exit 1; }
  ANALYST_PSQL -At -c "select accident_id, geocode_precision, geocode_method, tz, mp_route_id from accidents where accident_id in (5101,5102,5108,5109) order by 1" \
    -c "select count(*) from accidents_clean"
  gate_pass verified_yosemite )
```

**Stop conditions.** P1: any difference from the rehearsal's dry run (more or fewer ids, a held zone or link, a skipped row): nothing was written; compare with the owner. P3: `applied` other than 4: the step's transaction has committed, so go to Rollback. P4: a rerun that proposes changes, any acceptance failure, or other numbers: STOP and compare with this page before anything else.

**P5. Clean up.** Keep `pre-yosemite-relabel` until the owner says otherwise. Keep the gate directory and the two JSON files.

## Rollback

Preferred: the owner restores `production` from `pre-yosemite-relabel` (taken right before P3), which also removes the 4 revision rows and the run log row.

Without a restore, as the owner (rehearsed on the branch; the revisions carry the old values):

```bash
( cd <repo-root>/backend && . scripts/runbook_helpers.sh && export TARGET_HOST=production || exit 1
  # PRODUCTION (owner)
  OWNER_PSQL -v ON_ERROR_STOP=1 -c "BEGIN; UPDATE accidents a SET geocode_precision = r.old_value, updated_at = now() FROM internal.accident_revisions r WHERE r.rule_version = 'r11-fallback-v1' AND r.field = 'geocode_precision' AND r.accident_id = a.accident_id AND a.geocode_precision = r.new_value; COMMIT;" )
```

Expected `UPDATE 4`. The revision rows stay, so a later `r11-fallback --apply` skips these rows (`already_recorded`); to re-apply after this kind of rollback, bump `RULE_VERSION`.
