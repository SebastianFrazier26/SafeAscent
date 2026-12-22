# Daily risk scores: weather rules on the monthly model (design, 2026-12-22)

Status: **proposal**. The storage, fetch, ranking and serving parts are built on `feat/daily-scores`
behind flags; every rule number below waits for owner sign-off (questions at the end).

## Owner rulings this design follows (2026-12-22)

- Daily scores are "weather rules on top of the monthly model, fetched nightly".
- The relaunch waits until daily scores work.
- Range: 7 days, the map's date picker limited to match, "with higher confidence on sooner days".

## Where this sits in the Phase 3 design

The Phase 3 spec defines the display score as the percentile of **RR × CM** within a type group, for
the date (`2026-09-27-phase3-model-v2-design.md:63`), with `rules.py` as the conditions layer of v2.1
(`:150`, `:523`) and a nightly `route_daily_scores` (`:161`). Plan DP2 (`2026-10-15-phase3-model-v2.md:4445`)
dropped the daily table for MVP-1 because CM = 1 made daily rows copies of monthly ones, and said "the
daily table arrives with v2.1 rules". This is that arrival. What stays as built:

- **RR** is the active version's `model.route_scores` row for the route and the date's month (the trainer
  writes it; nothing here retrains or re-fits).
- **CM** is a product of versioned rule multipliers computed per (weather cell, local day, route).
- The **display score** is the percentile of RR × CM per type group per day (below).

## 1. The conditions multiplier (CM) rules: proposal `rules-v1-proposal`

### General form

- One rule per factor. Each rule returns one multiplier ≥ 1.0 (its highest tier that fires) or 1.0.
- CM_raw = product over rules, capped at **CM_MAX = 3.0**.
- Rules only raise risk (no multiplier below 1). The monthly RR already averages the month's weather,
  so a fair day is the baseline, not "safer than usual". This keeps the UI rule that nothing reads as
  "safe" (Q4 asks whether to allow < 1).
- Missing is never zero: a rule whose inputs are NULL contributes 1.0 and is recorded as `missing`.
  A cell with no forecast row at all gets CM = 1 with `cm_source = 'no_forecast'`, shown as
  "seasonal baseline only (forecast unavailable)".
- Every threshold and multiplier is a **placeholder until C3** (see "Evidence" below) unless a cited
  guideline fixes the threshold itself; the multiplier sizes are never from a source yet.

### Inputs (Open-Meteo Forecast API, daily, local day of the cell's IANA zone)

| Variable | Use |
|---|---|
| `temperature_2m_max`, `temperature_2m_min` | heat, cold, freeze-thaw, warm ice |
| `precipitation_sum`, `rain_sum`, `snowfall_sum` | wet rock, new snow |
| `wind_speed_10m_max`, `wind_gusts_10m_max` (m/s) | wind, cold-with-wind |
| `weather_code` (WMO 4677: 95 thunderstorm, 96/99 with hail) | thunderstorm |
| `precipitation_probability_max` | weights precipitation and thunderstorm rules by likelihood |

Nine variables, so one request location-day block costs one Open-Meteo call (see cost). The first six
are the existing `cell_daily_conditions` columns (same units, same validator). `rain_sum`,
`weather_code` and `precipitation_probability_max` have no column there; they go to a small rolling
side table (`forecast_cell_extras`) rather than an `ALTER` of a table that will hold tens of millions
of ERA5 rows (0007's design note). `past_days=1` adds yesterday (stored as `stopgap`, the existing
precedence keeps any ERA5 day), which the wet-rock and new-snow rules need as a 48-hour lag.

Forecasts are for the 0.1° cell at the model grid's elevation, not the route's. Alpine summits run
colder and windier than the cell; the alpine thresholds below are set lower to allow for that, and an
elevation lapse correction is Q8.

### The rules

Group names are the six scorable type groups: `sport`, `trad`, `rock` (toprope/aid), `alpine`, `ice`, `mixed`.
"Rock groups" means sport, trad and rock.

| # | Rule id | Groups | Fires when (local day D) | Multiplier | Threshold source |
|---|---|---|---|---|---|
| R1 | `thunderstorm` | all | `weather_code` ∈ {95, 96, 99} | rock 1.5, alpine/ice/mixed 1.8 | WMO 4677 codes (Open-Meteo docs); NWS lightning safety guidance (no safe place outdoors in a thunderstorm). |
| R2 | `wet_rock` | rock groups | `rain_sum` D ≥ 2 mm → tier 1; ≥ 10 mm → tier 2 | 1.2 / 1.4 | Friction loss on wet rock; widely published climbing-area guidance. Thresholds are placeholders. |
| R2b | `wet_sandstone` | rock groups on sandstone | `rain_sum` over D−1..D ≥ 5 mm and lithology = sandstone | 1.3 (multiplies R2) | Desert sandstone areas ask climbers to wait 24–48 h after rain (land-manager guidance; exact source to verify). **Dormant**: `lithology` is not filled yet (Macrostrat step not built). |
| R3 | `new_snow` | alpine, ice, mixed | `snowfall_sum` over D−1..D ≥ 15 cm → tier 1; ≥ 30 cm → tier 2 | 1.3 / 1.6 | ~30 cm of new snow in 24 h is the classic avalanche-danger indicator in avalanche-education material (e.g. McClung & Schaerer, *The Avalanche Handbook*; to verify the edition and page). |
| R3b | `snow_on_rock` | rock groups | `snowfall_sum` D ≥ 2 cm | 1.2 | Placeholder. |
| R4 | `freeze_thaw` | alpine, ice, mixed | `tmin` < 0 °C < `tmax` | 1.15 | Freeze-thaw cycling and rock/ice fall (frost-weathering literature); placeholder size. |
| R5 | `warm_ice` | ice, mixed | `tmax` ≥ 5 °C | 1.4 | Ice softens and detaches above freezing; placeholder threshold. |
| R6 | `heat` | rock groups: `tmax` ≥ 32 °C; alpine: `tmax` ≥ 25 °C at the cell | 1.1 / 1.2 | NWS heat guidance (≥ 90 °F "extreme caution" band) for rock; heatwave-driven rockfall on permafrost faces (Ravanel, Magnin & Deline 2017, *Sci. Total Environ.*, Mont Blanc 2003/2015; to verify) for alpine. |
| R7 | `cold` | all | `tmax` ≤ −15 °C, or `tmin` ≤ −20 °C with gusts ≥ 10 m/s | 1.2 | NWS wind-chill chart: frostbite in ≤ 30 min around −15 °F (−26 °C) wind chill. Placeholder thresholds at cell level. |
| R8 | `wind` | all | gust ≥ 15 m/s → tier 1; ≥ 20 m/s → tier 2 | rock 1.1/1.25, alpine/ice/mixed 1.15/1.5 | Beaufort scale (gale, force 8, from 17.2 m/s sustained). Placeholder tiers. |
| R9 | `nws_alert` | all (by alert type) | Active NWS alert in `nws_alert_codes` for the cell-day: Winter Storm/Blizzard Warning, Red Flag Warning, Extreme Heat Warning, Flash Flood Warning, Avalanche Warning | 1.3–1.8 by type | NWS alerts (api.weather.gov, public domain). **Dormant**: no NWS client yet; the column exists (0007). |
| R10 | `avalanche_danger` | alpine, ice, mixed | avalanche.org forecast-zone danger ≥ 3 (Considerable) → 1.3; ≥ 4 (High) → 1.8 | 1.3 / 1.8 | North American Public Avalanche Danger Scale. **Dormant**: needs an avalanche.org client and a terms check (Q7). |

Precipitation and thunderstorm likelihood: when `precipitation_probability_max` (p) is present, R1,
R2, R2b, R3 and R3b use the expected multiplier `1 + p·(m − 1)` instead of `m`. A 30 % chance of
thunderstorms then moves a rock route by ×1.15, not ×1.5. When p is NULL the full `m` applies.

### Evidence: what replaces the placeholders, and when

- **C3 (paid ERA5 window)** fills incident-day weather for day-precise accidents from 1990. Then each
  rule's factor gets a case-crossover estimate on our own data (the v2.3 design in the Phase 3 spec:
  controls at the same location and weekday, same month, other years): an odds ratio per rule and
  type group, with a rule's multiplier set to its estimate where it has ≥ 100 exposed cases (the spec's
  v2.3 gate), and kept at the placeholder (or dropped, Q2) where it has fewer.
- Until then the multipliers are **judgement placeholders**, stated as such in the model card and the
  "how scores work" page. `RULES_VERSION` changes whenever any number changes, and is stored on every run.

## 2. Confidence by lead time ("higher confidence on sooner days")

Two parts, both computed in the nightly run, so the API only reads them.

1. **Shrink the weather signal with lead time.** The effective multiplier is
   `CM_eff = CM_raw ^ w(lead)`, with skill weights

   | lead day | 0 | 1 | 2 | 3 | 4 | 5 | 6 |
   |---|---|---|---|---|---|---|---|
   | w | 1.00 | 0.95 | 0.90 | 0.80 | 0.70 | 0.60 | 0.50 |

   Far days lean toward the monthly baseline because the forecast knows less about them. The weights
   are placeholders; they get replaced by measured forecast skill (forecast-vs-ERA5 hit rate per rule by
   lead day, from the Previous Model Runs API in a Professional window, or by archiving our own nightly
   forecasts for a season and scoring them against ERA5).
2. **Widen the range with lead time.** The band on log CM is `±s(lead)`, `s = 0.05 + 0.05·lead`
   (D0 ±5 %, D6 ±35 %), giving `CM_lo = CM_eff·e^(−s)` floored at 1.0 and `CM_hi = CM_eff·e^(s)` capped at
   CM_MAX. The day's score range is then `[rank(rr_q05 × CM_lo), rank(rr_q95 × CM_hi)]` against the same
   reference as the score, so it always brackets the score and widens with lead day.
3. **A per-day label**, `forecast_confidence`: D0–D1 `high`, D2–D3 `medium`, D4–D6 `low`. The served
   `confidence` is the lower of this and the monthly model's `conf_level` (Q5 offers showing both).

The ensemble API (true forecast spread) needs Professional, so a spread-based band is not used outside a
Professional month.

## 3. Ranking

For each score date D and type group g, over every route of g whose month(D) row is sufficient:
`risk = rr_mean × CM_eff`, and `percentile` is the weighted mid-rank (`app.ml.posterior.percentile_in`,
weight 1 per route) of `risk` among those routes. `pct_q05`/`pct_q95` rank `rr_q05 × CM_lo` and
`rr_q95 × CM_hi` against the same reference. With CM ≡ 1 this reproduces the monthly percentiles (the
monthly rank is route-weighted the same way; a test pins it), so flipping the rules flag on changes
scores only where weather does.

Insufficient monthly rows get no daily row: they stay gray (no evidence) whatever the weather. A route
with no monthly row stays unavailable.

## 4. Storage

Schema `model`, migration `0018_route_daily_scores` (after 0014-0017 in the main session's
numbering, expected `down_revision` `0017_map_hidden_routes`; applied in an owner session with
`MIGRATOR_DATABASE_URL`, like every migration).

- `model.daily_runs`: one row per nightly run. `run_id` (identity), `run_date` (score day 0),
  `model_version` (FK registry), `rules_version`, `cm_enabled`, `status` (`running | published | failed | superseded`),
  `started_at`, `finished_at`, `cells_total`, `cells_ok`, `cells_failed`, `rows_written`, `units_spent`, `note`.
  A partial unique index allows one `published` run per `(model_version, run_date)`.
- `model.route_daily_scores`: `PK(run_id, score_date, route_id)`, `lead_day`, `cm`, `cm_lo`, `cm_hi`,
  `cm_source` (`rules | disabled | no_forecast`), `rule_mask` (bit per fired rule, smallint), `percentile`,
  `pct_q05`, `pct_q95` (real; display rounds to 0.1). RR, type group and `conf_level` are not copied: they
  are read from the run's `model_version` row in `route_scores` at serve time.
- `public.forecast_cell_extras`: `PK(grid_bucket, tz, date)`, `rain_mm`, `weather_code`, `precip_prob_max`,
  `run_id`, `fetched_at`. Rolling: rows older than 14 days are deleted by the nightly job.

**Sizing.** Scorable routes are bounded by the catalog (~168K MP routes, spec:161; fewer are scorable).
One run writes ≤ 7 × 168K ≈ 1.2M rows at ~70 B plus ~35 B of PK index ≈ 125 MB. Retention: the two
newest published runs whole (current and fallback) plus the lead-0 rows of older runs for
`DAILY_ARCHIVE_DAYS` (default 14; Q6) as the as-of record the spec asks for (`:47`). Steady state ≈
2 × 1.2M + 14 × 168K ≈ 4.7M rows ≈ 0.5 GB on Neon. `forecast_cell_extras` is ~4.6K cells × 22 days ≈ 100K rows.

## 5. The nightly job

Celery beat `daily-scores` at **10:30 UTC** (every US zone, Hawaii included, is already on the same
calendar date, so D0 is one date for all cells; GFS/ECMWF 00Z runs are out by then). It runs on the
existing worker. Steps, each idempotent:

1. Skip (WARNING, no ping) unless `DAILY_SCORES_ENABLED` and `SCORER_DATABASE_URL` are set.
2. Postgres advisory lock (a second beat or a redelivered task exits at once).
3. Read the active version; none → fail ping, no run.
4. Insert `daily_runs` row `running`.
5. Cells: distinct `(grid_bucket, tz)` of `route_static_features` × `feature_points` for scorable routes.
6. **Budget guard**: projected units (`locations × ceil(vars/10) × ceil(days/14)`, the archive client's
   ceiling formula) + this calendar month's `units_spent` must stay under `DAILY_FORECAST_MONTHLY_UNIT_CAP`
   (default 900,000, under Standard's 1M), and the night under `DAILY_FORECAST_NIGHT_UNIT_CAP`
   (default 30,000). Over → fail, nothing fetched.
7. Fetch: async `httpx`, one timezone per request, `FORECAST_BATCH = 50` locations per request,
   ≤ 4 requests in flight, a token bucket of `DAILY_FORECAST_UNITS_PER_MINUTE` (default 400, under the free
   tier's 600/min), 429/5xx retried with back-off. Never logs the API key (same redaction as the archive client).
8. Write `cell_daily_conditions` (forecast/stopgap rows through the existing validated `day_rows` +
   `upsert_rows`, so ERA5 precedence holds) and `forecast_cell_extras`, one transaction per batch.
9. Score: read routes with their cell, month rows and lithology; compute CM per (route, day) with the
   rules module (or CM = 1 if `DAILY_CM_RULES_ENABLED` is off); rank; insert under the run id.
10. Publish: if ≥ 80 % of cells fetched (`MIN_CELL_SHARE`; with rules off the share does not matter, CM is 1
    anyway), mark the run `published` and an earlier published run of the same date `superseded` in one
    transaction; else `failed`.
11. Prune (retention above) and ping `HEALTHCHECKS_DAILY_URL` (`/fail` on failure).

### Failure modes

| Failure | Behaviour |
|---|---|
| Some cells fail to fetch | Those routes get CM = 1, `cm_source = 'no_forecast'`; the API labels the day "seasonal baseline only". |
| Most cells fail (< 80 % ok) | Run `failed`, not published. The API keeps serving the last published run for the dates it covers (its D1 is today's D0), and the monthly score with `score_basis = 'monthly'` beyond that. Healthcheck `/fail`. |
| Budget would be exceeded | Run `failed` before any request; monthly fallback as above. |
| No active model | No run; `/fail`. |
| Open-Meteo returns a bad body | The validator quarantines the row (existing `ValidationReport`); the cell counts as failed. |
| Beat fires twice / task redelivered | Advisory lock; the second exits. A rerun the same day publishes a new run that supersedes the first. |
| Worker dies mid-run | Run stays `running`; next night marks stale `running` runs `failed` and prunes their rows. |

## 6. API changes

- `model_scores.get_day_score(s)(db, route_id(s), date)`: one statement joins the newest `published`
  run of the active version, its `route_daily_scores` row for the date, and the `route_scores` row for the
  date's month. If the daily row exists, percentile and range come from it, `score_basis = 'daily'`, and
  `lead_day`, `forecast_confidence`, `cm` and the fired rule ids are added. If not, the monthly row is
  served with `score_basis = 'monthly'` (the explicit fallback, never a guess). Insufficient and
  unavailable are unchanged.
- `/mp-routes/map-with-safety`, `/map-with-safety/compact` (#62), `/mp-routes/{id}/safety`, `/risk-breakdown`:
  the date selects the day row. The branch stacks on #62: its single date resolver now resolves through
  `get_day_score(s)`, with `stored_row_month` as the month-row fallback, and #62's per-process map cache
  key gains the serving run id (`MapKey.daily_run_id`).
- `/mp-routes/{id}/forecast`: each of the 7 days reads its own day row (it was the month's row repeated).
  The weather part of that endpoint still calls Open-Meteo live (`weather_service`); moving it onto
  `cell_daily_conditions` is a follow-up kept out of this branch because the perf branches edit that
  endpoint.
- Cache key: `safety:v2:{model_version}:{run_id or m}:{route_id}:{date}`. A new published run or a
  promotion misses the cache by construction.
- The frontend date picker is limited to D0..D6 of the published run (frontend work, separate branch).

## 7. Cost (Open-Meteo)

Read 2026-12-21 from open-meteo.com/en/pricing and /en/terms (the price figures themselves sit in a
Stripe widget the static page does not show; the dollar amounts below were read by the repo on
2026-09-28, `docs/superpowers/plans/2026-09-28-phase2a-conditions-refresh.md:19`. Re-check before buying):

- Free: non-commercial only, 600/min, 5,000/h, 10,000/day, 300,000/month. The terms list "private or
  non-profit websites or apps that do not have subscriptions or advertising" as non-commercial.
- Standard: 1M calls/month, commercial licence, forecast APIs, no archive/ensemble ($29/month, 2026-09-28).
- Professional: 5M calls/month, adds archive/ensemble/previous runs ($99/month, 2026-09-28).
- One call = one location for ≤ 10 variables and ≤ 14 days; more is counted fractionally.

This job: 9 variables, 8 days (7 ahead + yesterday) → 1 call per cell. Route series today: ~4,100–4,600
cells (normals buckets 4,107, runbook C3-9) → **~4.6K calls/night, ~140K/month**. At the spec's upper
estimate of 15K cells: 15K/night, 450K/month. Either fits Standard; the low end also fits the free tier's
daily and monthly caps, the high end does not (10K/day). During the January Professional window the same
key carries both; the window's 4.5M stop leaves 500K, enough for one month of this job.

## 8. What is built on the branch vs. waiting

Built (flags off by default): migration 0018, the async forecast fetch with budget guard and rate limit,
the rules module holding the proposal above (CM = 1 unless `DAILY_CM_RULES_ENABLED`), the ranking and
writer, the Celery task and beat entry, the API reading day rows with monthly fallback, tests.
Waiting: owner sign-off on rules and questions below; the scorer role SQL (draft in
`backend/db/roles/grants_daily_scores.sql`, not wired into the verify scripts until Q1 is ruled);
NWS-alert and avalanche clients; the frontend date-picker limit and day labels; moving the forecast
endpoint's weather onto stored rows.

## Owner questions (for the decision sheet)

1. **Who writes nightly rows?** The worker runs as `app` (read-only by design, DP2 rejected granting it writes).
   a) New `scorer` role, credential only on the worker, write on the three daily tables and forecast
   rows of `cell_daily_conditions` (**rec**); b) grant `app` writes; c) run the job as a Railway cron
   with the `ingest` credential like `catalog-cycle`.
2. **Rules with fewer than 100 exposed cases after C3:** a) keep the placeholder, labelled (**rec**);
   b) drop the rule until evidence exists.
3. **Turn rules on before C3?** a) Ship with rules on and "provisional" labels (**rec**, the relaunch waits on daily scores);
   b) ship daily rows with CM = 1 until C3 estimates exist; c) hold the relaunch for C3.
4. **Benign days below 1?** a) No, rules only raise (**rec**); b) allow a small discount (e.g. 0.9) on calm, dry, mild days.
5. **How to show sooner-is-surer:** a) score range widens by day plus a "forecast confidence" word
   (**rec**); b) range only; c) fade the colour on far days too.
6. **Archive of past daily scores:** a) 14 days (**rec**); b) 30 days; c) 400 days as the spec planned (~5 GB).
7. **Avalanche danger (R10):** a) add an avalanche.org client after a terms check (**rec**); b) skip;
   rely on new-snow (R3).
8. **Elevation correction for alpine temperatures:** a) not now, lower alpine thresholds instead (**rec**);
   b) apply a 6.5 °C/km lapse rate from cell to route elevation.
9. **Open-Meteo plan for the nightly:** a) Standard, ~$29/month (**rec** if the site's use is treated as
   commercial or the cell count may exceed 10K); b) the free tier under its non-commercial terms (fits
   today's ~4.6K cells/night, no uptime promise).
10. **Dates outside the 7 days via the API:** a) serve the monthly score labelled `monthly` (**rec**; the
    seasonal views need it); b) refuse with 422.
11. **Multiplier cap:** a) CM_MAX = 3.0 (**rec**); b) 2.0; c) none.
