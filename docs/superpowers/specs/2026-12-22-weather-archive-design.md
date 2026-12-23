# Weather archive and yearly top-up (2026-12-22)

## Rulings

- **Owner, 2026-12-22:** run the weather history now; the standing design is a full archive backfilled once, then a
  top-up of one year each year. Nothing bought is deleted.
- **Owner-decided 2026-12-22:** the normals window stays **10 years** ("10 is fine for our purposes"). It is one
  setting, `normals.YEARS`; `min_years()` follows it at 80% (8 of 10). Changing it moves `period_start_year`, so every
  bucket becomes due and only the years added to the window are bought (tested with 12).
- **Owner, 2026-12-22 (#71):** the nightly job must not write weather history; the training account may read weather
  tables.

## Before

`normals.run` bought, per due bucket, the trailing 10 complete years not stored whole as ERA5 rows in
`cell_daily_conditions`, computed percentiles in memory and discarded the bought days. Every January the window
moved, every bucket was due again and up to ~1.07M units were bought again (runbook C3-10), and the prune deleted
non-incident ERA5 rows older than 3 years.

## Design

- **`internal.weather_archive` (migration `0021_weather_archive`).** One row per (grid_bucket, series tz, year);
  six `REAL[]` columns (`tmax`, `tmin`, `precip_mm`, `snowfall_cm`, `wind_max_ms`, `gust_max_ms`), element 1 is
  1 January, NULL where a day has no value; `ref_elevation_m`, `origin` (`bought` | `derived`), `model`,
  `archived_at`, `run_id`. A CHECK holds every array one-dimensional with 365/366 elements. Schema `internal`: never
  served, `app` has no access. Downgrade refuses while any row exists.
  - All six bought variables, not only the five the normals read: the owner ruling is that nothing bought is
    deleted, and wind is about 15% of a row.
  - REAL, as `cell_daily_conditions` and the normals tables store: a bought year read back is the same number a
    derived year is.
  - Default (pglz) TOAST compression. lz4 measured 7% smaller (6,284 vs 6,740 bytes/row); not worth a per-column
    setting Neon must support.
- **Normals (`normals.run`).** Plan per bucket: years stored whole as era5 rows are free; years already archived are
  free; only the rest are bought, one request per run of consecutive missing years (`weather_archive.year_ranges`).
  Paid batches validate as before and write their years to the archive (`origin = 'bought'`), with their own log
  row and spend. Then every due bucket whose whole period is stored or archived is computed in a free batch: stored
  years are copied into the archive (`origin = 'derived'`; values updated only when they changed, e.g. ERA5T ->
  ERA5), and the normals and climatology are computed from the archive alone with the unchanged
  `monthly_normals`/`doy_climatology`. A failed or rejected paid batch archives nothing; its buckets stay due. The
  source label is unchanged in meaning: `derived_cell_daily_conditions` when every year is stored as conditions
  rows, else `open_meteo_era5_seamless`.
- **Top-up (`era5_window topup`).** `run` under its yearly name: register, prune, fill, normals, so a rerun buys
  nothing. `--dry-run` (read-only, no key, any day) prints `fill_units`, `normals_units` and `total_units` with the
  years the planned fill completes counted as free (`normals_after_fill`); `fits_max_units` compares spend so far
  plus that total with `--max-units`. `plan` also reports `normals_units_expected` and `normals_years_to_buy` next
  to the old upper bound `normals_units`.
- **Prune (owner-approved 2026-12-22: move into the archive).** `era5_fill.prune` deletes stopgap and forecast rows
  older than the 3-year window (through `internal.prune_stale_conditions`). `era5_fill.move_old_years_to_archive`,
  run by the window right after it, takes each non-incident series' ERA5 years before the window: a year the
  series holds whole is copied into the archive and, in the same transaction, `internal.prune_archived_year`
  deletes its rows only if the archive row holds every day with identical values (`IS NOT DISTINCT FROM` on all
  six arrays); otherwise it raises, the transaction rolls back and the year stays (quarantined
  `archive_not_verified`, run `rejected`, window exit status 1). A partial year is never deleted. A series that
  lost its head starts at its first kept year; one with nothing left in the window is reset and the fill buys its
  3 years again; the span change commits with the delete. `prune_archived_year` locks the year's rows (and the
  archive row) FOR UPDATE before it compares, so nothing changes between the check and the delete;
  `prune_stale_conditions` clamps its cutoff to 1 January three years back, so no cutoff reaches the readers'
  window. An unexpected error marks the `era5_archive_prune` run `failed` (years already moved stay committed) and
  re-raises. `plan`/`topup --dry-run` apply the same span changes (`coverage_after_move`), so a stale route span
  is priced as the fresh 3 years the fill will buy. Incident series are never moved. Rerun: nothing left to move,
  nothing rewritten.
- **Readers of old ERA5 years (checked 2026-12-22): kept the 3-year window, no reader reads the archive.**
  `accident_conditions` and the conditions model (`conditions_store` CASES/DAYS, on `feat/daily-scores`) read
  incident series, which are never moved. The exposure seasons (`exposure_components.season_window`) read
  `SEASON_YEARS` (3) whole years ending last 31 December, inside the window the prune keeps, and the moved series'
  span starts exactly at the window. The nightly scorer reads recent forecast/stopgap days. Training reads the
  normals and climatology, which come from the archive.
- **Grants.** `ingest`: SELECT, INSERT, UPDATE on the archive (no DELETE, no TRUNCATE; block `0021` in
  `grants_phase2.sql`/`verify_roles_phase2.sql`). From `0021`, no DELETE on `cell_daily_conditions` either: EXECUTE
  on the two SECURITY DEFINER functions (owned by migrator, PUBLIC revoked) is its only delete path, and
  `prune_archived_year` also refuses any year inside the 3-year window of the database's own date. `trainer`: SELECT (`grants_phase3.sql`, once the table exists).
  `analyst`: SELECT through the schema-wide grant. `app`: nothing in `internal`. `scorer` (daily scores, not on
  `main` yet): no USAGE on `internal` (`verify_roles_daily.sql`), and `grants_phase3.sql` revokes anything on the
  archive where the role exists; `verify_roles_phase3.sql` fails if it holds any privilege there.

## Migration chain

`0021` is numbered after the highest revision claimed on any branch (`0020`, #73) and chained before `0011` (main
session, 2026-12-22; re-chained 2026-12-23): `0010 -> 0010s -> 0014 -> 0015 -> 0016 -> 0017 -> 0020 -> 0021 -> 0019 ->
0011 -> 0012 -> 0013`. It needs only `0004`'s
schema `internal` and `0007`'s tables, so the weather run does not wait for Stages E2-G. The branch is stacked on #70
(which holds #53 and #54). `grants_phase2.sql`/`verify_roles_phase2.sql` rank block `0021` at 10.7, after `0020`
(10.6) and before `0011`, in both the block-order and the alembic_version presence checks.

## Storage (Neon project on the Launch plan; branch logical size limit 16 TB)

- Archive: 6,740 bytes/row (table, TOAST and primary key), measured on PG16 with realistic synthetic values
  (temperatures to 0.1 C, 70% dry days, 85% snow-free days). Full run: 4,100 due buckets x 10 years = 41,000 rows,
  about **276 MB**; each yearly top-up adds about 4,114 rows, **~28 MB/year**.
- `cell_daily_conditions` (189 bytes/row) keeps about 3 years per route series plus the incident series' history;
  older route years move to the archive at about 1/10 of the size.
- Production's logical size today: 3.9 GB.

## Unit cost (read on Neon branch `archive-rehearsal`, reset from production 2026-12-22, free reads)

- `plan --window-start 2026-12-22 --initial-window`: fill 659,605 (170 chunks), normals upper bound 1,070,100,
  `normals_units_expected` **701,073** (26,817 years over 3,831 buckets), 9 unregistered route buckets ~3,285.
- `topup --dry-run` (same window): `total_units` **1,360,678** (fill 659,605 + normals 701,073) vs 1,732,990 before.
- January top-up (estimate, not read): fill about 4,114 series x 9 units (the 90-day re-fetch plus ~35 new days)
  ~37,000 units; normals 0 when the fill completes the previous year for every series. The practice slice's own
  projection for its 4 buckets (with nothing stored, as its fill was refused) was 1,211 + 549.

## Open (owner)

- A bought year's last months may be ERA5T (preliminary) when bought in January; the archive keeps them unless the
  stored series later holds the year whole, in which case the derived copy replaces them. Unchanged from before.
