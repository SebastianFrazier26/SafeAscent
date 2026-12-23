# R5 r5-v4: same-day park-service records merge (2026-12-21)

Owner ruling 2026-12-21, reversing ruling (a) of 2026-11-18 for this case: "2 stortyless records on the same day in the same place with the same general tag merge automatically." Code: `dedupe.nps_same_day_key` (rule `r5-v4`). This runbook applies it to production, with the owner present. The rehearsal ran on 2026-12-21 (results below); production has not.

Same conventions as `2026-11-15-prod-rollout.md` ("How to use this runbook"): main checkout, from `backend/`, helpers only from `scripts/runbook_helpers.sh`, `TARGET_HOST` always explicit, STOP means STOP.

## Why there is an import step

The rule never overrides an owner decision. Every one of the 35 same-day pairs already holds an owner `distinct`, recorded under `r5-v3`: ruling (a)'s review default, approved wholesale on 2026-11-23. So `r5` with the new code changes nothing until those 35 decisions are replaced. `r5-same-day-export` (read-only) lists them, the owner's answers fill the `decision` column, and `r5-import --overwrite` records them as owner decisions under `r5-v4`. After that, `r5 --apply` merges the groups.

The Teewinot file (`data/review/teton_merge_2026-12-21.csv`, owner ruling 2026-12-21) is still needed. Its 1707–1708 row is also in the same-day export, with the same answer, so that row is redundant. Its two rows that join the AAC record 4495 are not covered by the rule (4495 has a story, and only month precision). Importing both files is safe: the second import of an identical answer is a no-op.

The story file (`data/review/story_merge_2026-12-21.csv`, gitignored; owner ruling 2026-12-21, "Have an agent review and merge them if they line up") joins three climbing-club / avalanche-centre records that tell the story of a same-day NPS group, reviewed by an agent from the records' own fields and text (date, park, peak, deaths, cause): 3763 to 1378/1379 (Grand Teton NP, April 2007, two deaths), 961 to 1601–1606 (Liberty Ridge, Mount Rainier, 2014-05-28, six deaths), 4486 to 1676/1677 (Mt. Moran, Grand Teton NP, May 2015, two deaths). Each row carries a one-line `reason`, which `r5-import` ignores. It must be imported after the same-day file: until the NPS pairs are `merge`, its merges contradict their old `distinct` and the import refuses. Left separate: 3972 and 1218 (Rainier, 2010-06-05: the club record counts one death, the NPS group three); 4009, 1102, 4358 and 4679 line up with an NPS group by the records but R5 never scores those pairs, and `r5-import` refuses a pair R5 does not score.

The unscored file (`data/review/r5_unscored_owner_merge_2026-12-22.csv`, gitignored; owner ruling 2026-12-22, "Let the import take my merge for these four, and merge them") joins those four through the new step `r5-owner-merge`, which takes owner merges only for pairs R5 does not score, between rows R5 owns, each with a reason, recorded as owner decisions under `r5-v4-unscored`. Twelve rows: 4009 to 1435/1436 (Yellowstone NP, May 2010 / 2010-05-25, two deaths), 1102 to 1508/1509 (Ranger Peak, Grand Teton NP, 2012-03-07, two deaths), 4358 to 1601–1606 (Liberty Ridge, May 2014 / 2014-05-28, six deaths; the group 961 already joins), 4679 to 1874/1875 (El Capitan, Yosemite, June 2018 / 2018-06-02, two deaths). It runs after the three `r5-import` files and their dry-run gate (P3b below), so that gate still compares production with the rehearsed branch. Read-only dry run on `r5v4-rehearsal` (2026-12-22, as `analyst`, the branch already holding the three files' merges): 12 pairs imported, groups 46 -> 46 (each record joins an existing group), 4 more rows non-canonical (4009, 4358, 4679 and 1508), 3 leave `accidents_clean` (4009, 4358, 4679), 0 review pairs. The Grand Teton 2012 group's head moves from NPS 1508 to the avalanche.org record 1102 (day date, exact point); neither is a row `accidents_clean` keeps. The multi-fatal count (0014) does not change: the three climbing groups are already counted from their park-service rows.

The same-accident file (`data/review/r5_same_accident_2026-12-22.csv`, gitignored; owner, death-tags sheet 2026-12-22: "1097 and 4159: they're the same accident", "4892, 4893 and 4894: they're the same accident") replaces four owner `distinct` answers (r5-v3) with `merge`. R5 scores these pairs, so they go through `r5-import --overwrite`, in P3b after the unscored file. Read-only dry run on `r5v4-rehearsal`: `"imported": 4`, overwritten `1097-4159`, `4892-4893`, `4892-4894`, `4893-4894` (`distinct->merge`), no contradiction (the owner's other `distinct` answers on these ids, against 4114, 4835 and 4836, stay apart). Simulated with the unscored file: groups 46 -> 48, canonical 4854 -> 4847, `accidents_clean` 3007 -> 3001 (4009, 4358, 4679, 4159, 4893, 4894 leave), 0 review pairs.

Order after this runbook (owner, 2026-12-22): P3b runs before migration 0014 and before the story-record death tags (0015, `mf-tags-import`): until 4009 and 4358 join their park-service groups, their tags would count those accidents twice (simulated: 55 multi-fatal accidents instead of 52).

Practice-copy dry run (2026-12-21, `mpc-2-rehearsal`, read-only as `analyst`): 29 same-day groups (26 pairs, two threes, one six), 64 rows, exactly the 35 pairs of the pairs page and nothing else. With the 35 answers all `merge` and the Teewinot file: 46 groups (17 today), 0 review pairs, and 12 more rows leave `accidents_clean` (11 from the rule, 1 from Teewinot).

Run this before Stage C3's register/plan: `localday register` reads `accidents_clean`, so a merge after the window was bought leaves series for rows that are no longer canonical.

## Prerequisites

- The r5-v4 PR is merged and the main checkout is on `main` at that merge.
- Owner answers (2026-12-21): the tag is activity and cause, as built; all 35 pairs merge, the medical pairs 2068-2069 and 2089-2090 included (pairs page, replacing the sheet's "keep separate"); story records merge where they line up (the story file). So `KEEP_SEPARATE` is empty.
- Answer files in the main checkout's `data/review/` (gitignored), all written by the rehearsal: `r5v4_same_day.csv`, `r5v4_same_day-FILLED.csv`, `teton_merge_2026-12-21.csv`, `story_merge_2026-12-21.csv`, and the branch evidence `r5v4_r5_dry_branch.json`.
- `mpc-2-rehearsal` is kept until the link and state work is settled (owner, 2026-12-21); the rehearsal used its own branch.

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
  KEEP_SEPARATE=""  # owner, pairs page 2026-12-21 (replaces sheet round two): all 35 merge, the medical pairs 2068-2069 and 2089-2090 included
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

**R4. Import the three files in order, then R5.** Each file is dry-run, then applied, before the next: the story file's dry run refuses until the same-day merges are in. Overwritten pairs: 35 (same-day), 2 (Teewinot; 1707-1708 is unchanged by then), 10 (story).

```bash
( cd <repo-root>/backend && . scripts/runbook_helpers.sh && export TARGET_HOST="$(branch_host r5v4-rehearsal)" || exit 1
  [ "$TARGET_HOST" != "$(branch_host production)" ] && echo "TARGET is practice branch: $TARGET_HOST" || exit 1
  R=../data/review
  for f in r5v4_same_day-FILLED.csv teton_merge_2026-12-21.csv story_merge_2026-12-21.csv; do
    ING r5-import --review-file $R/$f --overwrite || exit 1
    ING r5-import --review-file $R/$f --overwrite --apply || exit 1
  done
  save_once $R/r5v4_r5_dry_branch.json ING r5 )
```

Expected: `"groups": 46`, `"review_pairs": 0`, `"review_pending": 0`, `"is_canonical=false": 56` (53 without the story file). Then apply (about 15 minutes on Neon; use `bg_start`):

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

**Rehearsal result (2026-12-21, agent, branch `r5v4-rehearsal` `br-patient-base-aje9da1a`, created from production at 17:52 UTC).** Every write was checked against the branch's own host first. Before: R5 dry run 17 groups, 35 pairs exported (26/2/1 group sizes, 11 model reads). After: 46 groups, 0 review pairs, 0 pending; canonical rows 4,893 -> 4,854 (39 more rows marked non-canonical, 17 -> 56); `accidents_clean` 3,021 -> 3,007 (14 rows leave: 11 from the rule, 1 Teewinot, 2 story); owner decisions 1,706 (replaced, not added). Apply 883 s. `test_r5_` cells 3 passed; `r5-same-day-export` 0 pairs. Group rows are kept (only `incident_group_id`/`is_canonical` change): one group of 7 (Liberty Ridge 2014), five of 3, forty of 2. Group size is not the death count once story records join: Liberty Ridge is 7 rows for 6 deaths, and Grand Teton 2007, Mt. Moran and Teewinot are 3 rows for 2 deaths each. Deaths per accident are counted from the group's park-service records only (as the multi-fatal severity PR does), never from the group size. R12 needs no re-apply: its dry run after the merges proposes 0 changes (R12 reads every row, not only canonical ones). The full `tests/verify/test_phase2a_repair.py` has 2 failures (`test_r3_no_trusted_rows_at_raw_fallback_points…`, `test_cm_training_set_has_no_aac_placeholder_dates`) that fail the same way on the untouched `mpc-2-rehearsal`: older than r5-v4, outside this runbook's `-k test_r5_`.

**OWNER-REVIEW:** sign off the branch numbers (groups, rows leaving `accidents_clean`, the acceptance log).

## Production (OWNER-GO, owner present)

**STOP: wait for the owner's written go-ahead for prod in this session.** The sign-off is not that go-ahead.

Time with the owner: about 30 minutes (P1–P3b a few minutes, the P4 apply about 15, P5 under a minute). R12 is not re-run: the rehearsal showed the merges change nothing it decides.

**P1. Gate.**

```bash
( cd <repo-root>/backend && . scripts/runbook_helpers.sh && export TARGET_HOST=production GATE_DIR=../data/review/gates_r5v4_prod || exit 1
  # PRODUCTION
  for f in same_ids gate_pass gate_require bg_start bg_wait save_once; do type "$f" >/dev/null 2>&1 || { echo "runbook helpers are stale: STOP" >&2; exit 1; }; done
  [ ! -e "$GATE_DIR" ] || { echo "$GATE_DIR exists: an earlier prod attempt; STOP, ask the owner" >&2; exit 1; }
  grep -q 'R5_BASE = "r5-v4"' app/data/repair/dedupe.py || { echo "checkout is not on r5-v4 code: STOP" >&2; exit 1; }
  R=../data/review
  for f in r5v4_same_day.csv r5v4_same_day-FILLED.csv teton_merge_2026-12-21.csv story_merge_2026-12-21.csv r5_unscored_owner_merge_2026-12-22.csv r5_same_accident_2026-12-22.csv r5v4_r5_dry_branch.json; do
    [ -f $R/$f ] || { echo "$R/$f missing: STOP" >&2; exit 1; }; done
  [ "$(tr -d '\r' < $R/r5v4_same_day-FILLED.csv | grep -c ',merge$')" = 35 ] || { echo "FILLED file does not hold 35 merges: STOP" >&2; exit 1; }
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

**P3. Import the owner's answers (same order as the branch), then gate: the R5 dry run equals the branch's.** Imports take seconds each; on the branch they overwrote 35, 2 and 10 pairs.

```bash
( cd <repo-root>/backend && . scripts/runbook_helpers.sh && export TARGET_HOST=production GATE_DIR=../data/review/gates_r5v4_prod || exit 1
  # PRODUCTION
  gate_require snapshot || exit 1
  R=../data/review
  for f in r5v4_same_day-FILLED.csv teton_merge_2026-12-21.csv story_merge_2026-12-21.csv; do
    ING r5-import --review-file $R/$f --overwrite --apply || exit 1
  done
  save_once $R/r5v4_r5_dry_prod.json ING r5 >/dev/null || exit 1
  cmp $R/r5v4_r5_dry_branch.json $R/r5v4_r5_dry_prod.json || { echo "r5 dry run differs from the branch: STOP" >&2; exit 1; }
  gate_pass r5_dry )
```

If `cmp` fails, prod changed since the branch was cut (2026-12-21 17:52 UTC): STOP. The imports are owner decisions only and nothing is merged yet; diff the two JSON files with the owner before anything else.

**P3b. Import the unscored owner merges, then the same-accident answers** (owner rulings 2026-12-22), after the `r5_dry` gate. Each dry run, then apply. Expected: `r5-owner-merge` `"imported": 12`, `"overwritten": []`; `r5-import` `"imported": 4` with the four `distinct->merge` pairs above; the R5 dry run after both `"review_pending": 0` and `"groups": 48`. A refusal (a pair now scored, a row R5 does not own, a contradiction): STOP, nothing was written.

```bash
( cd <repo-root>/backend && . scripts/runbook_helpers.sh && export TARGET_HOST=production GATE_DIR=../data/review/gates_r5v4_prod || exit 1
  # PRODUCTION
  gate_require r5_dry || exit 1
  R=../data/review
  ING r5-owner-merge --review-file $R/r5_unscored_owner_merge_2026-12-22.csv || exit 1
  ING r5-owner-merge --review-file $R/r5_unscored_owner_merge_2026-12-22.csv --apply || exit 1
  ING r5-import --review-file $R/r5_same_accident_2026-12-22.csv --overwrite || exit 1
  ING r5-import --review-file $R/r5_same_accident_2026-12-22.csv --overwrite --apply || exit 1
  save_once $R/r5v4_r5_dry_prod_unscored.json ING r5 || exit 1
  grep -Eq '"review_pending": 0[,}]' $R/r5v4_r5_dry_prod_unscored.json || { echo "review_pending is not 0: STOP" >&2; exit 1; }
  grep -Eq '"groups": 48[,}]' $R/r5v4_r5_dry_prod_unscored.json || { echo "groups is not 48: STOP" >&2; exit 1; }
  gate_pass unscored )
```

**P4. Apply.** About 15 minutes (883 s on the branch); `bg_wait` returns 2 while it runs, so call it again until it returns 0.

```bash
( cd <repo-root>/backend && . scripts/runbook_helpers.sh && export TARGET_HOST=production GATE_DIR=../data/review/gates_r5v4_prod || exit 1
  # PRODUCTION
  gate_require unscored || exit 1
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
  ING r5-same-day-export --out ../data/review/r5v4_same_day_after_prod.csv | grep -q '"pairs": 0,' || { echo "same-day pairs remain: STOP" >&2; exit 1; }
  ANALYST_PSQL -At -c "select count(*) filter (where is_canonical), count(distinct incident_group_id) from accidents" -c "select count(*) from accidents_clean"
  gate_pass verified_r5v4 )
```

Expected: `4847|48` and `3001`: the branch's `4854|46` and `3007` less P3b's seven rows (the four unscored records, 4159, 4893 and 4894), of which six leave `accidents_clean`; two new groups (Denali 2012, Mt. Baldy 2016). Different numbers: STOP and compare with the branch and the P3b dry run before going on.

**P6. Clean up.** Delete `r5v4-rehearsal` (`br-patient-base-aje9da1a`) with the owner's OK. Keep `pre-r5v4` until the owner says otherwise. Keep the gates, logs and answer files.

**Rollback.** Each import and the R5 apply is one transaction. Wrong groups after P4: STOP. Preferred: the owner restores `production` from `pre-r5v4` (the P2 snapshot, taken right before the first import), which undoes the imports and the apply together.

Without a restore, undo in reverse import order. Re-importing only the 35 same-day pairs as `distinct` fails: the story merges (e.g. 961-1601, 961-1602) still join those rows through the story record, and `resolve_merges` refuses with "owner decisions contradict". So write `distinct` copies of the same-accident file first, then of the unscored file (`r5-import --overwrite` takes them: once recorded they are owner pairs; give the copy a `score` column, e.g. `0.5`), then of the story file, then of the Teewinot file (its 4495 rows), then of the same-day file, `r5-import --overwrite --apply` each in that order, and re-run `r5 --apply`, which restores the rows that leave a group. Dry-run each import before applying it; any refusal: STOP, restore from `pre-r5v4` instead.
