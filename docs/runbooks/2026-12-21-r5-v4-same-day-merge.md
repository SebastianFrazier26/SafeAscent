# R5 r5-v4: same-day park-service records merge (2026-12-21)

Owner ruling 2026-12-21, reversing ruling (a) of 2026-11-18 for this case: "2 stortyless records on the same day in the same place with the same general tag merge automatically." Code: `dedupe.nps_same_day_key` (rule `r5-v4`). This runbook applies it to production, with the owner present. Nothing here has run yet.

Same conventions as `2026-11-15-prod-rollout.md` ("How to use this runbook"): main checkout, from `backend/`, helpers only from `scripts/runbook_helpers.sh`, `TARGET_HOST` always explicit, STOP means STOP.

## Why there is an import step

The rule never overrides an owner decision. Every one of the 35 same-day pairs already holds an owner `distinct`, recorded under `r5-v3`: ruling (a)'s review default, approved wholesale on 2026-11-23. So `r5` with the new code changes nothing until those 35 decisions are replaced. `r5-same-day-export` (read-only) lists them, the owner's answers fill the `decision` column, and `r5-import --overwrite` records them as owner decisions under `r5-v4`. After that, `r5 --apply` merges the groups.

The Teewinot file (`data/review/teton_merge_2026-12-21.csv`, owner ruling 2026-12-21) is still needed. Its 1707–1708 row is also in the same-day export, with the same answer, so that row is redundant. Its two rows that join the AAC record 4495 are not covered by the rule (4495 has a story, and only month precision). Importing both files is safe: the second import of an identical answer is a no-op.

Practice-copy dry run (2026-12-21, `mpc-2-rehearsal`, read-only as `analyst`): 29 same-day groups (26 pairs, two threes, one six), 64 rows, exactly the 35 pairs of the pairs page and nothing else. With the 35 answers all `merge` and the Teewinot file: 46 groups (17 today), 0 review pairs, and 12 more rows leave `accidents_clean` (11 from the rule, 1 from Teewinot).

Run this before Stage C3's register/plan: `localday register` reads `accidents_clean`, so a merge after the window was bought leaves series for rows that are no longer canonical.

## Prerequisites

- The r5-v4 PR is merged and the main checkout is on `main` at that merge.
- **OWNER-REVIEW:** the owner's answers to the open questions of the r5-v4 PR (activity-and-cause tag; the two medical pairs 2068/2069 and 2089/2090; storied records on the same day). The fill block below takes the pairs the owner keeps separate as `KEEP_SEPARATE`.
- `mpc-2-rehearsal` is due for deletion (owner ruling 2026-12-21), so the rehearsal uses a fresh branch.

## Rehearsal (AGENT, branch `r5v4-rehearsal`)

**R1. Branch from production.**

```bash
( cd <repo-root>/backend && . scripts/runbook_helpers.sh || exit 1
  neonctl branches create --project-id still-morning-74008008 --name r5v4-rehearsal --parent production --no-secrets --output json \
    | python3 -c 'import json,sys; b=json.load(sys.stdin)["branch"]; print(b["id"], b["name"], b["parent_id"])' )
```

**R2. Export the blocked pairs, read-only.** Expected: `"pairs": 35`, `"group_sizes": {"2": 26, "3": 2, "6": 1}`, `"model_reads": 11`.

```bash
( cd <repo-root>/backend && . scripts/runbook_helpers.sh && export TARGET_HOST="$(branch_host r5v4-rehearsal)" || exit 1
  save_once ../data/review/r5v4_r5_dry_before_branch.json ING r5 >/dev/null || exit 1
  ING r5-same-day-export --out ../data/review/r5v4_same_day.csv )
```

**R3. Fill the answers (OWNER-REVIEW first).** `KEEP_SEPARATE` lists the pairs the owner keeps apart, as `low-high`, space separated; empty means every pair merges (the literal rule).

```bash
( cd <repo-root>/backend || exit 1
  KEEP_SEPARATE=""  # e.g. "2068-2069 2089-2090" if the owner keeps the medical pairs separate
  KEEP_SEPARATE="$KEEP_SEPARATE" python3 -c '
import csv, os
keep = set(os.environ["KEEP_SEPARATE"].split())
src, dst = "../data/review/r5v4_same_day.csv", "../data/review/r5v4_same_day-FILLED.csv"
if os.path.exists(dst):
    raise SystemExit(dst + " exists: STOP, ask the owner")
with open(src, newline="", encoding="utf-8-sig") as fh:
    rows = list(csv.DictReader(fh))
key = lambda r: r["low_id"] + "-" + r["high_id"]
seen = {key(r) for r in rows}
if keep - seen:
    raise SystemExit("KEEP_SEPARATE names pairs not in the export: " + " ".join(sorted(keep - seen)))
for r in rows:
    r["decision"] = "distinct" if key(r) in keep else "merge"
with open(dst, "w", newline="", encoding="utf-8") as fh:
    w = csv.DictWriter(fh, fieldnames=list(rows[0])); w.writeheader(); w.writerows(rows)
print(len(rows), "rows,", sum(r["decision"] == "merge" for r in rows), "merge")' )
```

**R4. Import both files, then R5.** The import dry runs print the overwritten pairs (35, and 3 for Teewinot); the applies write owner decisions under `r5-v4`.

```bash
( cd <repo-root>/backend && . scripts/runbook_helpers.sh && export TARGET_HOST="$(branch_host r5v4-rehearsal)" || exit 1
  R=../data/review
  ING r5-import --review-file $R/r5v4_same_day-FILLED.csv --overwrite || exit 1
  ING r5-import --review-file $R/teton_merge_2026-12-21.csv --overwrite || exit 1
  ING r5-import --review-file $R/r5v4_same_day-FILLED.csv --overwrite --apply || exit 1
  ING r5-import --review-file $R/teton_merge_2026-12-21.csv --overwrite --apply || exit 1
  save_once $R/r5v4_r5_dry_branch.json ING r5 )
```

Expected with every pair `merge`: `"groups": 46`, `"review_pairs": 0`. Then apply (longer than 10 minutes on Neon before; use `bg_start`):

```bash
( cd <repo-root>/backend && . scripts/runbook_helpers.sh && export TARGET_HOST="$(branch_host r5v4-rehearsal)" || exit 1
  bg_start ../data/review/logs/r5v4_apply_branch.log ING r5 --apply --out ../data/review/r5v4_duplicates_branch.csv )
```

```bash
( cd <repo-root>/backend && . scripts/runbook_helpers.sh || exit 1
  bg_wait ../data/review/logs/r5v4_apply_branch.log )
```

**R5. Acceptance (read-only).** All `test_r5_` cells pass; `r5-same-day-export` now lists 0 pairs.

```bash
( cd <repo-root>/backend && . scripts/runbook_helpers.sh && export TARGET_HOST="$(branch_host r5v4-rehearsal)" || exit 1
  VERIFY tests/verify/test_phase2a_repair.py -q -s -k test_r5_ || exit 1
  ING r5-same-day-export --out ../data/review/r5v4_same_day_after_branch.csv )
```

**OWNER-REVIEW:** sign off the branch numbers (groups, rows leaving `accidents_clean`, the acceptance log).

## Production (OWNER-GO, owner present)

**STOP: wait for the owner's written go-ahead for prod in this session.** The sign-off is not that go-ahead.

**P1. Gate.**

```bash
( cd <repo-root>/backend && . scripts/runbook_helpers.sh && export TARGET_HOST=production GATE_DIR=../data/review/gates_r5v4_prod || exit 1
  # PRODUCTION
  for f in same_ids gate_pass gate_require bg_start bg_wait save_once; do type "$f" >/dev/null 2>&1 || { echo "runbook helpers are stale: STOP" >&2; exit 1; }; done
  [ ! -e "$GATE_DIR" ] || { echo "$GATE_DIR exists: an earlier prod attempt; STOP, ask the owner" >&2; exit 1; }
  grep -q 'R5_BASE = "r5-v4"' app/data/repair/dedupe.py || { echo "checkout is not on r5-v4 code: STOP" >&2; exit 1; }
  R=../data/review
  [ -f $R/r5v4_same_day-FILLED.csv ] && [ -f $R/teton_merge_2026-12-21.csv ] || { echo "answer files missing: STOP" >&2; exit 1; }
  save_once $R/r5v4_same_day_prod.json ING r5-same-day-export --out $R/r5v4_same_day_prod.csv >/dev/null || exit 1
  same_ids $R/r5v4_same_day.csv $R/r5v4_same_day_prod.csv low_id high_id || exit 1
  gate_pass prod_ready )
```

**P2. Snapshot `pre-r5v4` immediately before the first prod write.** Run once; if the branch exists, stop and ask the owner.

```bash
( cd <repo-root>/backend && . scripts/runbook_helpers.sh && export TARGET_HOST=production GATE_DIR=../data/review/gates_r5v4_prod || exit 1
  # PRODUCTION snapshot
  gate_require prod_ready || exit 1
  snap="$(neonctl branches create --project-id still-morning-74008008 --name pre-r5v4 --parent production --no-secrets --output json \
    | python3 -c 'import json,sys; b=json.load(sys.stdin)["branch"]; print(b["id"], b["name"], b["parent_id"], b["created_at"])')" || exit 1
  printf '%s\n' "$snap"
  case "$snap" in *" pre-r5v4 br-restless-bar-ajw5zy4b "*) gate_pass snapshot ;; *) echo "snapshot parent is not production: STOP" >&2; exit 1 ;; esac )
```

**P3. Import the owner's answers, then gate: the R5 dry run equals the branch's.**

```bash
( cd <repo-root>/backend && . scripts/runbook_helpers.sh && export TARGET_HOST=production GATE_DIR=../data/review/gates_r5v4_prod || exit 1
  # PRODUCTION
  gate_require snapshot || exit 1
  R=../data/review
  ING r5-import --review-file $R/r5v4_same_day-FILLED.csv --overwrite --apply || exit 1
  ING r5-import --review-file $R/teton_merge_2026-12-21.csv --overwrite --apply || exit 1
  save_once $R/r5v4_r5_dry_prod.json ING r5 >/dev/null || exit 1
  cmp $R/r5v4_r5_dry_branch.json $R/r5v4_r5_dry_prod.json || { echo "r5 dry run differs from the branch: STOP" >&2; exit 1; }
  gate_pass r5_dry )
```

**P4. Apply.**

```bash
( cd <repo-root>/backend && . scripts/runbook_helpers.sh && export TARGET_HOST=production GATE_DIR=../data/review/gates_r5v4_prod || exit 1
  # PRODUCTION
  gate_require r5_dry || exit 1
  bg_start ../data/review/logs/r5v4_apply_prod.log ING r5 --apply --out ../data/review/r5v4_duplicates_prod.csv )
```

```bash
( cd <repo-root>/backend && . scripts/runbook_helpers.sh || exit 1
  bg_wait ../data/review/logs/r5v4_apply_prod.log )
```

**P5. Acceptance (read-only).**

```bash
( cd <repo-root>/backend && . scripts/runbook_helpers.sh && export TARGET_HOST=production GATE_DIR=../data/review/gates_r5v4_prod || exit 1
  # PRODUCTION (read-only)
  bg_wait ../data/review/logs/r5v4_apply_prod.log 0 >/dev/null || { echo "R5 apply has not finished ok: STOP" >&2; exit 1; }
  grep -Eq '"review_pending": 0[,}]' ../data/review/logs/r5v4_apply_prod.log || { echo "review_pending is not 0: STOP" >&2; exit 1; }
  VERIFY tests/verify/test_phase2a_repair.py -q -s -k test_r5_ || exit 1
  gate_pass verified_r5v4 )
```

**P6. Clean up.** Delete `r5v4-rehearsal` with the owner's OK. Keep `pre-r5v4` until the owner says otherwise. Keep the gates, logs and answer files.

**Rollback.** Each import and the R5 apply is one transaction. Wrong groups after P4: STOP. A merge is reversible without a restore: re-import the pairs as `distinct` (`r5-import --overwrite --apply`) and re-run `r5 --apply`, which restores the rows that leave a group. Otherwise the owner decides on restoring `production` from `pre-r5v4`.
