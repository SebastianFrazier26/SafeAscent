# Supplemental routes into the catalog (owner-present apply)

Owner ruling 2026-12-21 (links page v2, card add-howto): researched routes the MP copy lacks at a usable
place are merged into the main route list. This runbook adds them. It is a later, owner-present step:
nothing here has been run on any database yet. Rehearse on a Neon branch first, then production.

What it changes:

- Migration `0010s_supplemental_catalog`: tables `supplemental_areas` and `supplemental_routes` (names, aliases,
  grade, public source, researched date, status); `canonical_areas`/`canonical_routes` gain generated columns
  `mp_location_id`/`mp_route_id`, `supplemental_area_id`/`supplemental_route_id` and `catalog_source`, which
  split each catalog id by range (ids at or above 8,000,000,000 are supplemental) and carry the foreign keys the
  single MP foreign key carried; `canonical_routes.unscorable_reason` gains `withdrawn`.
- `app.pipelines.supplemental_catalog apply`: loads `data/manual/supplemental_routes.csv` (reviewed, committed,
  no Mountain Project data or ids, one public source per row). Each route gets its own area, a child of its
  state root, at the point its source gives. Rows marked `check=yes` load only with `--include-check`.
- `mp_catalog refresh` never touches these ids, and its scorable-drop guard counts MP rows only.

Not in this runbook: linking accidents to the added routes (`d3-links`; the whole owner session, in order, is
`docs/runbooks/2026-12-21-d3-owner-session.md`), and Canadian routes (owner 2026-12-21: recorded, left out).

## Blocks

Run from `backend/` with `source scripts/runbook_helpers.sh` and `TARGET_HOST` set to the branch host
(`production` only for the production run).

**S0. Snapshot (production only).** Create the snapshot branch in the Neon Console (as for every prod stage)
and note its id. It is the rollback point.

**S1. Migrate and grant.**

```
MIG upgrade 0010s_supplemental_catalog
```

Then, as the owner: `grants_phase2.sql`, `verify_roles_phase2.sql`, `grants_phase3.sql`,
`verify_roles_phase3.sql` (`OWNER_PSQL -f db/roles/<file>`). Gate: every verify check passes; `ingest` holds
SELECT/INSERT/UPDATE on the two new tables and nothing else new.

**S2. Plan (read-only).**

```
INGMOD app.pipelines.supplemental_catalog plan --file ../data/manual/supplemental_routes.csv
```

Gate: `status` absent (no rejection), `routes.new` equals the number of `check=no` rows in the file
(first run), `stored_not_in_file` is 0. Note `file_sha256`.

**S3. Apply.**

```
INGMOD app.pipelines.supplemental_catalog apply --file ../data/manual/supplemental_routes.csv
```

Gate: the printed `routes` counts equal S2's; `source_ingest_log` has one `ok` row with source
`supplemental_catalog` and the same `content_sha256`; and

```
ANALYST_PSQL -c "SELECT catalog_source, count(*), count(*) FILTER (WHERE scorable) FROM canonical_routes GROUP BY 1"
```

shows the supplemental count, all scorable. A second `plan` reports every row `unchanged` (idempotence).

**S4. Features.** `INGMOD app.pipelines.catalog_cycle run` (or `static_features points`, `elevation`,
`epqs-check`, `routes`): the new areas get feature points, elevation and route features like any other.
Gate: `scorable_routes_no_tz` is 0 and the cycle exits 0.

## Withdrawing a route

Set its `status` to `withdrawn` in the CSV (reviewed commit), then S2 and S3. The route stays, unscorable
(`withdrawn`), because accident links may name it. Rows are never deleted by the job.

## Rollback

Before S4: as `migrator`, delete the supplemental rows (`DELETE FROM canonical_routes WHERE route_id >=
8000000000; DELETE FROM canonical_areas WHERE area_id >= 8000000000; DELETE FROM supplemental_routes;
DELETE FROM supplemental_areas;`), then `MIG downgrade 0010_accident_route_links`, which refuses while any
supplemental row remains. After S4 (feature rows exist) or on production: restore from the S0 snapshot branch.
