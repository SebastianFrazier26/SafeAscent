# R3 rerun under r3-v9: the four owner state corrections (2026-12-23)

The 2026-12-22 session applied four `d3-state-fix-v1` corrections (2726, 4723 Pennsylvania -> New Jersey; 3569 Kentucky -> Tennessee; 3618 North Carolina -> Tennessee; step 5a of `2026-12-21-d3-owner-session.md`) and then ran r3-v8 (5b). r3-v8 read a D3 state only over a blank snapshot state, so it decided these four rows from their wrong recorded states. r3-v9 (`app/data/repair/geocode.py`, `R3_VERSION = "r3-v9"`) reads the latest `d3-state-fix` revision over the snapshot state, stated or blank; nothing else in the rule changed.

Run this before #73's r3o agent-point imports. Those imports place points for these same rows; once a non-R3 rule has moved a row's point or set its label, r3 keeps the row as that rule left it, so r3-v9 would no longer re-decide it.

Same conventions as `2026-11-15-prod-rollout.md` (except the checkout: see "Checkout" under Production): from `backend/`, helpers only from `scripts/runbook_helpers.sh`, `TARGET_HOST` always explicit, STOP means STOP.

## Rehearsal result (2026-12-23, agent)

Branch `r3v9-rehearsal-2026-12-23` (`br-wild-rain-ajbk230e`), created from production (`br-restless-bar-ajw5zy4b`), deleted after the run.

- r3-v8 logic vs r3-v9 on the same data: all four rows get their corrected state, and only 3618's decision changes. It goes from `area`/`source_geocode` to `unknown`/`fallback_state_contradiction`: Tennessee contradicts its point's state (North Carolina, no Tennessee summit within 25 km), so its coordinates are cleared, audited. 2726, 3569 and 4723 decide the same either way.
- Dry run: `would_change_ids` `[3618]`, `would_change` `{geocode_method: 1, geocode_precision: 1, latlon: 1}`; `links_cleared` `{fallback_state_contradiction: 197, foreign_place: 132, state_level_route: 129}`, as the r3-v8 prod run.
- Apply: `applied` 3, `unchanged` 15496, `already_recorded` 0. About 15 minutes (the prod r3-v8 apply took 1578 s), so it runs through `bg_start`/`bg_wait`.
- Dry rerun: `would_change_ids` `[]`. `accidents_clean` 2564 before and after (3618 stays in it, with no point).

## Production (OWNER-GO, owner present)

**STOP: wait for the owner's written go-ahead for prod in this session.** Prerequisite: the r3-v9 PR (#83) is merged, the r3-v9 worktree below exists, and #73's r3o imports have not run on production.

**Checkout (2026-12-31).** In P1-P4, `<repo-root>` is a worktree detached at the #83 merge, `e85181c`, not the main checkout. Main's head cannot run this step yet. Since #73, main's `run_r3` reads `accidents.coord_source`, which 0020 adds. Production is at 0015 until the re-chained migrations, and those come after this rerun in the owner's order. So main's r3 stops at P1's dry run with `column "coord_source" does not exist`, before any write. This happened on the 2026-12-31 rehearsal.

At 0015 the #83 tree is r3-v9 as rehearsed. Main's r3 adds two changes after it. Both are inert here:
- `coord_source_follow` does nothing while every `coord_source` is null, and 0020 leaves them all null.
- `snapshot_fixes` skips rows with an `r3o-` location revision (`open_point`). That is inert only because #73's r3o imports have not run on production (the prerequisite above). If they have run, STOP: this page no longer applies.

Set up the worktree once, from the main checkout:

```bash
MAIN=<main-checkout>; WT=<worktree-path>
git -C "$MAIN" worktree add --detach "$WT" e85181c || exit 1
# data/review is gitignored, so the worktree has none; save_once does not create directories.
# The symlink keeps GATE_DIR, the dry-run JSON and the apply log in the main checkout's data/review:
# P1's "GATE_DIR exists" guard sees earlier attempts from any checkout, and removing the worktree keeps P5's files.
[ ! -e "$WT/data/review" ] && ln -s "$MAIN/data/review" "$WT/data/review" || exit 1
install -m 600 "$MAIN/backend/.env.ingest" "$MAIN/backend/.env.analyst" "$WT/backend/" || exit 1
( cd "$WT/backend" && uv sync ) || exit 1
```

After P4, delete `$WT/backend/.env.ingest` and `$WT/backend/.env.analyst`, or remove the worktree (`git -C "$MAIN" worktree remove "$WT"`). That removes only the symlink, never the files in the main checkout's `data/review`. Run everything after P4 from the main checkout, updated to `origin/main` (`git -C "$MAIN" switch main && git -C "$MAIN" pull --ff-only`; on 2026-12-31 the local main was at `8be1e98`, behind `4cdd646`).

**P1. Gate (read-only).** The dry run must name exactly 3618 with exactly three fields.

```bash
( cd <repo-root>/backend && . scripts/runbook_helpers.sh && export TARGET_HOST=production GATE_DIR=../data/review/gates_r3v9_prod || exit 1
  # PRODUCTION (read-only)
  for f in gate_pass gate_require save_once bg_start bg_wait; do type "$f" >/dev/null 2>&1 || { echo "runbook helpers are stale: STOP" >&2; exit 1; }; done
  [ ! -e "$GATE_DIR" ] || { echo "$GATE_DIR exists: an earlier prod attempt; STOP, ask the owner" >&2; exit 1; }
  grep -q 'R3_VERSION = "r3-v9"' app/data/repair/geocode.py || { echo "checkout lacks r3-v9: STOP" >&2; exit 1; }
  ! grep -q '"coord_source"' app/data/repair/geocode.py || { echo "this r3 reads coord_source (0020), not on prod yet: run from e85181c: STOP" >&2; exit 1; }
  [ -L ../data/review ] && [ -d ../data/review/ ] || { echo "../data/review is not the symlink to the main checkout's data/review: STOP" >&2; exit 1; }
  save_once ../data/review/r3v9_dry_prod.json ING r3 || exit 1
  python3 -c '
import json, sys
d = json.load(open("../data/review/r3v9_dry_prod.json"))
got = (d["rule_version"], d["mode"], d["would_change_ids"], d["would_change"])
want = ("r3-v9", "dry_run", [3618], {"geocode_method": 1, "geocode_precision": 1, "latlon": 1})
sys.exit(0 if got == want else f"dry run differs from the rehearsal: {got}: STOP")' || exit 1
  gate_pass dry_ok )
```

**P2. Snapshot `pre-r3v9` immediately before the write.** Run once; if the branch exists, stop and ask the owner.

```bash
( cd <repo-root>/backend && . scripts/runbook_helpers.sh && export TARGET_HOST=production GATE_DIR=../data/review/gates_r3v9_prod || exit 1
  # PRODUCTION snapshot
  gate_require dry_ok || exit 1
  snap="$(neonctl branches create --project-id still-morning-74008008 --name pre-r3v9 --parent production --no-secrets --output json \
    | python3 -c 'import json,sys; b=json.load(sys.stdin)["branch"]; print(b["id"], b["name"], b["parent_id"], b["created_at"])')" || exit 1
  printf '%s\n' "$snap"
  case "$snap" in *" pre-r3v9 br-restless-bar-ajw5zy4b "*) gate_pass snapshot ;; *) echo "snapshot parent is not production: STOP" >&2; exit 1 ;; esac )
```

**P3. Apply in the background.** One transaction. Expected `"applied": 3`, `"already_recorded": 0`. `bg_wait` returns 2 while the apply is still live: call it again, never rerun `bg_start`.

```bash
( cd <repo-root>/backend && . scripts/runbook_helpers.sh && export TARGET_HOST=production GATE_DIR=../data/review/gates_r3v9_prod || exit 1
  # PRODUCTION
  gate_require snapshot || exit 1
  bg_start ../data/review/r3v9_apply_prod.log ING r3 --apply )
( cd <repo-root>/backend && . scripts/runbook_helpers.sh && export TARGET_HOST=production GATE_DIR=../data/review/gates_r3v9_prod || exit 1
  bg_wait ../data/review/r3v9_apply_prod.log || exit $?
  grep -Eq '"applied": 3[,}]' ../data/review/r3v9_apply_prod.log || { echo "applied is not 3: STOP" >&2; exit 1; }
  gate_pass applied )
```

**P4. Rerun and acceptance (read-only).** Expected: the dry rerun would change nothing; `accidents_clean` 2564; 3618 `unknown|fallback_state_contradiction` with no point, the other three unchanged.

```bash
( cd <repo-root>/backend && . scripts/runbook_helpers.sh && export TARGET_HOST=production GATE_DIR=../data/review/gates_r3v9_prod || exit 1
  # PRODUCTION (read-only)
  gate_require applied || exit 1
  ING r3 | grep -Eq '"would_change_ids": \[\]' || { echo "rerun would still change rows: STOP" >&2; exit 1; }
  ANALYST_PSQL -At -c "select accident_id, latitude is null, geocode_precision, geocode_method, country from accidents where accident_id in (2726,3569,3618,4723) order by 1" \
    -c "select count(*) from accidents_clean"
  gate_pass verified_r3v9 )
```

**Stop conditions.** P1: any difference from the rehearsal's dry run (other ids, other fields): nothing was written; compare with the owner. P3: `applied` other than 3: the transaction has committed, so go to Rollback. P4: a rerun that would change rows, `accidents_clean` other than 2564, or other row values: STOP and compare with this page before anything else.

**P5. Clean up.** Keep `pre-r3v9` until the owner says otherwise. Keep the gate directory, the dry-run JSON and the apply log; through the symlink they are in the main checkout's `data/review`. Delete the worktree's two `.env` files, or the worktree (see Checkout).

## Rollback

Preferred: the owner restores `production` from `pre-r3v9` (taken right before P3), which also removes the 3 revision rows and the run log row.

Without a restore, the three `r3-v9` revisions on 3618 hold the old values (`latlon`, `geocode_method`, `geocode_precision`); put them back as the owner, as in `2026-12-22-yosemite-fallback-relabel.md`'s rollback. The revision rows stay, so a later r3 run under r3-v9 skips these fields (`already_recorded`); to re-decide after that kind of rollback, bump `R3_VERSION`.
