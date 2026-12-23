# R2l / R2m: accident days from the reviewed date lookups, then the mid-month stand-in (2026-12-22)

Owner rulings, 2026-12-22 sheet: the days the lookups found are applied, "Count them, tagged 'likely' so the model can weight or drop them later"; after the lookups, a month-only AAC record still without a day is "auto-set to the 15th so its in the middle ... ONLY DO THAT AFTER" them. Code: `app/data/repair/date_lookups.py` (rules `r2-lookup-v1`, `r2-midmonth-v1`), steps `r2l --review-file <lookups> [--apply]`, `r2l-export --review-file <lookups> --out`, `r2m [--apply]`; migration `0019_accident_date_confidence` (`accidents.date_confidence`, appended to `accidents_clean` and `accidents_clean_daily`).

Same conventions as `2026-11-15-prod-rollout.md`: main checkout, from `backend/`, helpers only from `scripts/runbook_helpers.sh`, `TARGET_HOST` always explicit, STOP means STOP.

## Order

After the r5-v4 runbook (`2026-12-21-r5-v4-same-day-merge.md`, P3b included) and the D3 steps; before Stage C3's `localday register` and before any training run. `accidents_clean_daily` (what `localday register` and `accident_conditions` read) holds day rows only, so a row that gains its day after registration has no incident series at its new date.

**Deploy gate: 0019 must be on production before this code deploys.** `app/models/accident.py` maps `accidents.date_confidence`, so an API or worker image built from this code fails against a database without the column.

0019 first (owner session): `MIG alembic upgrade 0019_accident_date_confidence`, then `grants_phase2.sql` and `verify_roles_phase2.sql` (ingest gets `UPDATE (date_confidence)`), then `grants_phase3.sql` and `verify_roles_phase3.sql`. Re-chained 2026-12-23: 0019's down_revision is `0021_weather_archive` (0015 → 0016 → 0017 → 0020 → 0021 → 0019 → 0011; `docs/runbooks/2026-12-23-migration-rechain.md`). Its `CLEAN_SELECT` carries the `accidents_clean` columns 0020 leaves (0014/0015's `death_count`, `severity_level`, then `coord_source`), plus `date_confidence` (rebuilt 2026-12-23); the upgrade refuses any other view, and changes nothing. A downgrade of 0019 drops and rebuilds `accidents_clean`, `accidents_clean_daily` and `accident_conditions`, which loses their grants: after one, rerun `grants_phase2.sql` then `verify_roles_phase2.sql`, and `grants_phase3.sql` then `verify_roles_phase3.sql`.

## Inputs

`LOOKUPS=~/Developer/safeascent-private/manual/date_lookups_combined_v2_2026-12-22.csv` (private, never in the repo): 1,834 rows, 253 `exact`, 153 `likely`, 1,175 `none`, 253 `unsearched`. The lookups are paused with 253 rows unsearched; when more come in, rerun `r2l` on the new combined file (an applied row reads `already_day`; a row R2m tagged that a later lookup dates loses the tag).

## What r2l does

A found day is written (`date`, `date_precision = 'day'`, `date_confidence` `exact`/`likely`; `year`, `year_lo`/`year_hi` collapsed to one year and `year_source = 'date_lookup'` when R1 left a range) only when it agrees with the stored date: same month and year for a month row; for a year row, inside R1's `[year_lo, year_hi]` or else the stored year; for an unknown row, inside R1's range (R1's own `year_unverified` exclusion is then lifted). Never written, listed by `r2l-export`: notes flagged `year_check` or `shared_event`, `candidate_in_note` rows, contradictions, a source id that does not match, a stored date that moved since the lookup, and any row whose date an owner decision or a non-R1/R2 rule set. The URL is not stored (news URLs carry names); the audit method is `r2l-lookup:<source_type>`. R1/R2 reruns (`r2r1`, `r1v2`) skip every row R2l dated.

A row with a found day but a blank `stored_date` in the lookup CSV is refused (`no_stored_date`, listed for review): without it a date that moved since the lookup cannot be caught.

**A written day is final for r2l.** Once a row is a day row, a rerun only compares: the same day reads `already_day`, a different one `day_differs` (review). Changing a row's day or its `exact`/`likely` tag in the CSV and rerunning `r2l` changes nothing, because the revision keys under `r2-lookup-v1` are already written. Correcting an applied row needs an explicit owner correction path (an owner-decision step under its own rule version, or restoring the row's `old_value`s from `internal.accident_revisions` and rerunning); none is built yet.

## Expected counts

Read-only replay on `r5v4-rehearsal` (2026-12-22, as `analyst` in a READ ONLY transaction; branch holds r5-v4 but not P3b or D3; the repair step's own judge over the branch's live and snapshot dates, not an `ING` dry run, since that needs 0019):

| | rows |
|---|---|
| r2l dated, `exact` | 245 (month 231, year 14) |
| r2l dated, `likely` | 147 (month 126, year 20, unknown 1) |
| `year_unverified` lifted | 1 |
| owner review (`r2l-export`) | 24: `shared_event` 14, `candidate_in_note` 9, `year_check` 1 |
| no day found (`none`/`unsearched`) | 1,418 |
| of the 392 dated, in `accidents_clean` | 386 (242 exact, 144 likely) |
| r2m `assumed_mid_month` | about 1,030: the 1,204 month rows on the 15th, less the 175 still `unsearched`, plus 5047 |
| r2m `moved_to_15th` | 2: R11 rows 5047 and 5070, stored on the 1st (owner 2026-12-22: set to the 15th) |
| r2m `held_unsearched` | about 176: the 175 `unsearched` month rows plus 5070 (listed by source id, no internal id) |

No found day contradicted its stored month or R1's range on that branch. P3b and D3 do not touch dates, so the dated counts should hold on production; the `accidents_clean` counts can move by a few.

## Steps

**1. Dry run on a practice branch at 0019 (AGENT).** Expected as the table above (`"dated": {"exact": 245, "likely": 147}`, `"owner_review": 24`).

```bash
( cd <repo-root>/backend && . scripts/runbook_helpers.sh && export TARGET_HOST="$(branch_host <practice-branch>)" || exit 1
  [ "$TARGET_HOST" != "$(branch_host production)" ] || exit 1
  LOOKUPS="$HOME/Developer/safeascent-private/manual/date_lookups_combined_v2_2026-12-22.csv"
  save_once ../data/review/r2l_dry_branch.json ING r2l --review-file "$LOOKUPS" || exit 1
  ING r2l-export --review-file "$LOOKUPS" --out ../data/review/r2l_owner_review.csv )
```

The owner reads `r2l_owner_review.csv` (id, live date, found day, confidence, source, reason, note). A correction goes into the lookup CSV (found day, confidence; clear the flag once checked) and `r2l` is rerun; nothing is imported from the review file.

**2. Apply on the branch, then r2m (AGENT).** `r2m` refuses until an `r2l` apply is logged. It reads the same lookup CSV: a row still `unsearched` there stays untagged until the remaining lookups run (owner 2026-12-22), and a month row stored on another day moves to the 15th of its month (5047, 5070; audited `r2m-to-15th`), held or not. Rerun `r2m` with the newer CSV once more lookups land.

```bash
( cd <repo-root>/backend && . scripts/runbook_helpers.sh && export TARGET_HOST="$(branch_host <practice-branch>)" || exit 1
  [ "$TARGET_HOST" != "$(branch_host production)" ] || exit 1
  LOOKUPS="$HOME/Developer/safeascent-private/manual/date_lookups_combined_v2_2026-12-22.csv"
  ING r2l --review-file "$LOOKUPS" --apply && ING r2l --review-file "$LOOKUPS" && ING r2m --review-file "$LOOKUPS" --apply && ING r2m --review-file "$LOOKUPS" )
```

The second `r2l` proposes 0 (`"already_day": 392`); the second `r2m` proposes 0 (`"proposed_total": 0`).

**3. Production (OWNER-GO, owner present).** Snapshot `pre-r2l` from `production`; `ING r2l --review-file "$LOOKUPS"` and compare with `r2l_dry_branch.json` (differ: STOP); `ING r2l --review-file "$LOOKUPS" --apply`; `ING r2m --review-file "$LOOKUPS"` (compare with the branch), `ING r2m --review-file "$LOOKUPS" --apply`. Rerunning either is a no-op (revision keys). Rollback: restore from `pre-r2l`, or put back each `old_value` from `internal.accident_revisions WHERE rule_version IN ('r2-lookup-v1', 'r2-midmonth-v1')`.

## For the model

`app.ml.dataset.DatePolicy`: `likely_weight` (default 1.0, the owner's "count them"; 0.0 drops a likely day), `likely_evidence_weight` (default 0.8, owner 2026-12-23: the share of a likely day's mass that counts toward the confidence word's evidence counts, never the risk numbers) and `mid_month_daily` (default off). Placements carry the flags `likely_date` and `assumed_mid_month`, so a run can also drop either through `exclude_flags`. An `assumed_mid_month` row stays a month row: the monthly model places it in its month as before, and the daily view leaves it out. Reading it as a day for daily weather (`mid_month_daily`) needs its incident series registered first, which `localday register` does not do.

At the next retrain, `tuning.select_conf` reselects `t_high`/`t_medium` against the evidence-weighted gate, so some cells can move up a level compared with today's production scores as well as down; read the post-retrain level comparison (`conf_counts` by level) with that in mind rather than expecting only drops.
