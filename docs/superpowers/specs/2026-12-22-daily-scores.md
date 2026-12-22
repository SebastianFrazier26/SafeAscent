# Daily risk scores: weather factors fitted to our accidents, on the monthly model (design, rev 2, 2026-12-22)

Status: **design ruled; estimation waits for C3 data**. Rev 1 proposed hand-set rule multipliers. The owner
rejected that on 2026-12-22, and this revision replaces it. Storage, fetch, ranking and serving are built on
`feat/daily-scores` (PR #71) behind flags.

## Owner rulings this design follows (2026-12-22)

- Daily scores are "weather rules on top of the monthly model, fetched nightly". The relaunch waits until
  daily scores work, and (Q3) until C3, so no provisional rules ship.
- 7 days, the map's date picker limited to match, "with higher confidence on sooner days".
- **Governing ruling on the rules:** "Our goal isnt to see if weather is bad and then assign a score. ITS TO
  CORRELATE ACCIDNTS AND THE WEATHER AROUND WHEN THEY HAPPENED WITH CURRENT WEATHER PATTERNS. SO ADDING JUST
  RAIN = DANGEROUS DOESN"T HOLD" and "make it all evidence based ... absolutely none of this can come from
  guessed or made up numbers." So no multiplier, threshold-to-risk mapping or lead-day weight in this design
  is chosen by hand. Every multiplier is a relative risk estimated from our own accidents, or it is 1.
- Candidate factors (starting hypotheses only, owner's sheet): wet rock, wet sandstone (dormant), snow on rock,
  freeze-thaw, warm ice, weather-service alerts (dormant), avalanche danger (dormant). Thunderstorm, new snow,
  heat, cold and wind were dropped as hand rules but "you can use if they show up" in the evidence.
- Q1 a new `scorer` role, worker only, writing only daily tables and forecast rows. Q4 rules only raise risk.
  Q5 the range widens with lead day plus a confidence word; also spec an optional second confidence score.
  Q6 compress daily scores into one weekly score at week end and keep at least 5 years. Q7 avalanche.org
  after a terms check, never double-counted with snow factors. Q8 lapse rate 6.5 °C/km from cell to route.
  Q9 free tier with paid fallback. Q10 outside the 7 days: the monthly score, clearly labelled monthly.
  Q11 cap 3.0.
- Accident dates: lookups found 253 exact and 153 likely dates. The owner said to count the likely ones and
  tag them so the model can weight or drop them. That gives about 1,470–1,660 day-precise accidents.

## Where this sits in the Phase 3 design

The Phase 3 spec defines the display score as the percentile of **RR × CM** within a type group, for the
date (`2026-09-27-phase3-model-v2-design.md:63`), and plans the learned CM (case-crossover, conditional
logistic regression) for v2.3 behind an event-count gate (`:151`, `:530`). The owner's ruling brings that
learned CM forward and drops the hand-rule stage (v2.1) entirely. RR stays the active version's monthly
`model.route_scores` row.

## 1. The conditions multiplier: estimated, not set

### 1.1 Design: time-stratified case-crossover

- **Case:** one day-precise climbing accident (`accident_conditions`, day offset 0) linked to a catalog route
  with a known type group (`accident_route_links`). Its exposure is the weather on its local day in its
  0.1° cell (`cell_daily_conditions`, `record_kind = 'era5'`).
- **Referents (control days):** the same cell, the same calendar month and weekday, in up to 8 other years
  on either side (up to ~70 days). Days with another accident in that cell are dropped. The design holds
  constant everything about the place (popularity, rock, access) and the season, so a factor's estimate is
  how much more often accidents fall on days with that weather than on the same place's ordinary days of
  the same season. That is the owner's "correlate accidents and the weather around when they happened".
- **Model:** conditional logistic regression, with one stratum per case. It is fitted per family (rock: sport,
  trad, rock; mountain: alpine, ice, mixed), with group-restricted factors (warm ice only for ice and mixed).
  A group gets its own fit once it alone has enough cases (the gate below, per group).
- **Trend term:** a linear year offset between control and case years (per decade), as a nuisance covariate.
  It absorbs long-run growth in climbing and reporting across the referent years.
- **Monthly and seasonal pattern:** this is held by design. Each stratum sits inside one calendar month, so
  the month's baseline (the monthly model's job) is not re-learned here. Month-by-month accident trends
  stay in the monthly RR.
- **Precision weighting:** exact dates weight 1. Likely dates weight 0.5 (`LIKELY_WEIGHT`) and are tagged on
  the case. A sensitivity refit without them must agree in direction for a factor to be adopted. Variance
  is the robust sandwich, clustered by stratum, because the weights are precision weights, not counts.
- **Missing data:** a day with any missing input for a factor is dropped as a referent. A case whose own day is
  missing drops its stratum. Missing is never "not exposed".

Code: `app/ml/conditions_model.py` (pure: factor definitions, strata, the fit, gates, validation) and
`app/ml/conditions_store.py` (reads the dataset as `trainer`, writes versioned factors, `activate`).

### 1.2 Factors as anomalies against the cell's own climatology

There are no tuned thresholds. Each factor is an ETCCDI-style percentile index against the cell's own
day-of-year climatology (`cell_climatology`, from ERA5), or a physical state:

| Factor | Groups | Definition | Tier |
|---|---|---|---|
| `wet_rock` | rock | precip ≥ max(1 mm, cell doy p90) and tmax > 0 °C at the route | owner candidate |
| `wet_sandstone` | rock, sandstone | a wet day (≥ 1 mm, ETCCDI) on D−1 or D | owner candidate (dormant: lithology unfilled) |
| `snow_on_rock` | rock | measurable snowfall (≥ 1 cm) on D−1 or D | owner candidate |
| `freeze_thaw` | mountain | tmin < 0 < tmax at the route | owner candidate |
| `warm_ice` | ice, mixed | tmax ≥ cell doy p90 (TX90p) and > 0 °C at the route | owner candidate |
| `heat` | rock, alpine | tmax ≥ doy p90 (TX90p) | evidence only |
| `cold` | all | tmin ≤ doy p10 (TN10p) | evidence only |
| `wind` | all | max gust ≥ doy p90 | evidence only |
| `new_snow` | mountain | measurable snowfall on D−1 or D | evidence only |
| `thunderstorm`, `nws_alert`, `avalanche_danger` | — | — | not estimable yet: no history stored (lightning/weather-code history, NWS alert history, avalanche ratings) |

The 1 mm wet day and 1 cm measurable snow are the published ETCCDI and WMO definitions. The p90 and p10
cuts are the ETCCDI index levels. Sensitivity at p75 and p95 is reported in the model card and does not
pick the level.

**Lapse rate (Q8).** Before a 0 °C test, cell temperatures are moved to the route's elevation at
6.5 °C/km (`LAPSE_C_PER_M`), from `route_static_features.elevation_m` minus the cell elevation. Training
uses `cell_climate_normals.ref_elevation_m`, and the nightly run uses the forecast response's `elevation`,
stored in `forecast_cell_extras`. Percentile anomalies are unaffected, because both sides shift alike. With
either elevation unknown, the cell value is used. The Open-Meteo response already downscales to the
requested point's DEM elevation. That is from the API docs as remembered, **to verify** before C3.

### 1.3 Adoption gates

A factor's multiplier is its fitted relative risk exp(β), capped at 3.0 (Q11). It is adopted only if all of
these hold:

1. RR > 1 (Q4: rules only raise risk; a protective estimate is reported, never used).
2. Holm-adjusted p < 0.05 across every (factor, family) tested. Equivalently, the family-wise-adjusted
   interval excludes 1. The unadjusted 95% CI lower bound must also be > 1.
3. **N ≥ 100 exposed accident days** (`MIN_EXPOSED_CASES`). This is the Phase 3 spec's existing v2.3 gate. With
   ~1,500 cases and 1:~12 referents, SE(log RR) ≈ 0.10 at 100 exposed cases. Under Holm with ~18 tests,
   80% power needs log RR ≈ (2.99 + 0.84) × 0.10 ≈ 0.39, i.e. RR ≈ 1.5. Fewer exposed cases cannot separate
   a moderate effect from noise. This is an approximate power calculation, recomputed on the real data in the
   model card.
4. The direction holds when likely-dated cases are excluded.
5. The adopted set improves held-out conditional log-likelihood on the latest 20% of case years. That is
   refit on the earlier years, scored on the later ones. The held-out mean probability given to the true
   accident day is reported against the null 1/stratum-size, as the calibration check. If the set does not
   beat the null, nothing is adopted.

With nothing adopted, CM = 1 everywhere and the daily score equals the monthly percentile.

### 1.4 Stored and served

`fit` writes `model.condition_models` (version, data hash, case counts, likely weight, alpha, N, definitions,
validation) and one `model.condition_factors` row per (factor, family): β, SE, RR, CI, p, Holm p, the
exact-only β, n strata, n exposed cases, adopted, multiplier and the reason. A fit is a `candidate`. It is
used only after `activate` (owner-present step, one active version, partial unique index). The nightly job
reads only adopted factors of the active version. Database CHECKs refuse an adopted factor without RR > 1
and CI lower bound > 1, or with a multiplier outside (1, 3].

### 1.5 Avalanche danger (Q7): terms check, 2026-12-22

- `https://api.avalanche.org/` answers only "Please contact avalanche.org / American Avalanche Association
  for permission".
- avalanche.org's terms page returns a Cloudflare block to automated clients, so it could not be read.
- So there is **no permission to use the API**, and no client is built. The owner can email the American
  Avalanche Association (A3) for permission, ideally with historical danger ratings, without which the factor
  cannot be estimated either.
- When it lands, `EXCLUSIVE` in `conditions_model.py` already makes avalanche danger take precedence over
  `new_snow` and `snow_on_rock`, so one snowfall never counts twice.

### 1.6 What runs now vs after C3

- **Now:** all code and the synthetic-world tests. Those tests recover a known RR inside its CI, adopt nothing
  on null data, never adopt a protective factor, block at under 100 exposed cases, cap at 3, and check the
  likely-date sensitivity. Also the nightly fetch, ranking (CM = 1) and weekly compression.
- **After C3** (ERA5 rows for incident and route series, plus `cell_climatology`): `fit` on real data, then the
  model card (estimates, CIs, power, p75/p95 sensitivity, held-out check), owner review, and `activate`.
  Before C3, `fit` reports "no usable strata" and writes nothing.
- **Needs a column first:** the likely-date tag. Until the accidents table carries it, `fit --likely-ids FILE`
  takes the ids.

## 2. Confidence by lead time (Q5)

No guessed skill curve is used:

- **Day 0:** the forecast is taken as the day. CM and its range come from the fired factors' fitted
  multipliers and 95% CIs only.
- **Days 1–6:** an adopted factor the forecast does not show may still happen. Its CI upper bound joins
  `cm_hi`, so the score range widens on later days without inventing a number. That allowance drops for a
  factor once its **measured** miss rate at that lead day is under 1%. The miss rate is how often the forecast
  said "no" and ERA5 later said "yes".
- **Measuring forecast skill:** archive the nightly forecast's factor indicators per cell and lead day, and
  score them against ERA5 after C3's annual window. Alternatively, buy the Previous Model Runs API inside a
  Professional month. Until then, `miss_rate` returns unknown and the allowance stays.
- **Confidence word:** `forecast_confidence` is an ordinal label (D0–1 high, D2–3 medium, D4–6 low). It is not
  a number in the score; the range carries the numbers.
- **Proposal: second confidence score.** An optional 0–1 "data confidence" combining:
  - the monthly model's evidence (n_eff geo and similar),
  - the fired factors' evidence (exposed cases, CI width),
  - the lead day's measured skill.

  It is defined as a product of normalized terms and shown beside the existing confidence. Proposal only, not
  built: its weights would themselves need evidence (calibration against held-out accidents).

## 3. Ranking

For each score date D and type group g, over every route of g whose month(D) row is sufficient:
`risk = rr_mean × CM`, and `percentile` is the weighted mid-rank (`app.ml.posterior.percentile_in`,
weight 1 per route) of `risk` among those routes. `pct_q05`/`pct_q95` rank `rr_q05 × CM_lo` and
`rr_q95 × CM_hi` against the same reference. With CM ≡ 1 this reproduces the monthly percentiles (the
monthly rank is route-weighted the same way; a test pins it), so flipping the rules flag on changes
scores only where weather does.

Insufficient monthly rows get no daily row: they stay gray (no evidence) whatever the weather. A route
with no monthly row stays unavailable.

## 4. Storage

Migration `0018_route_daily_scores`. The main session fixed the numbering: 0014 (#53) → 0015 story death
tags → 0016 trigram indexes → 0017 map hidden routes → 0018 this. Its `down_revision` is 0013 until those
merge, then `0017_map_hidden_routes`. It is applied in an owner session with `MIGRATOR_DATABASE_URL`.

- `model.daily_runs`: one row per nightly run. Columns:
  - `run_id`, `run_date`, `model_version`
  - `rules_version` (the active conditions model's version, or `none`)
  - `cm_enabled`, `status` (`running | published | failed | superseded`)
  - `tier` (`free | paid`), `units_spent`, counts, `note`

  There is one `published` run per (model version, date).
- `model.route_daily_scores`: `PK(run_id, score_date, route_id)` plus:
  - `lead_day`, `cm`, `cm_lo`, `cm_hi`
  - `cm_source` (`rules | disabled | no_forecast | no_model`)
  - `rule_mask` (bit per fired factor)
  - `percentile`, `pct_q05`, `pct_q95`

  RR and confidence stay in `route_scores`.
- `model.route_weekly_scores` (Q6): `PK(week_start, route_id, model_version)`. Each row is a Monday
  `week_start`, `n_days`, and the week's mean percentile and range, mean and max CM, and OR'd factor mask,
  computed from the lead-0 (as-of) rows.
  - Each night compresses the two finished weeks before it. That is idempotent, and a failed Monday is
    covered on Tuesday.
  - Kept for years (no prune). The migration's downgrade refuses while rows exist.
  - ~168K routes × 52 weeks ≈ 8.7M rows/year at ~60 B + index ≈ 0.8 GB/year, so 5 years ≈ 4 GB. Rows are
    written only for sufficient routes, so this is an upper bound.
- `model.condition_models`, `model.condition_factors`: §1.4.
- `public.forecast_cell_extras`: rain, weather code, precipitation probability and the forecast grid elevation
  per cell-day. Rolling 14 days.

**Daily retention.** The two newest published runs are kept whole. Older runs keep lead-0 rows for
`DAILY_ARCHIVE_DAYS` (14, for debugging and for the weekly compression). After that only the weekly row
remains. Steady state ≈ 4.7M daily rows ≈ 0.5 GB.

## 5. The nightly job

Celery beat `daily-scores` at **10:30 UTC**. Every US zone is on the same date by then, and the 00Z runs are
out. It runs on the worker as `scorer` (`SCORER_DATABASE_URL`). The steps:

1. Skip unless `DAILY_SCORES_ENABLED` and the scorer URL are set.
2. Take an advisory lock, and mark stale `running` runs failed.
3. Read the active RR version (none → fail) and the active conditions model. None active → CM = 1 with
   `cm_source = 'no_model'`.
4. Find the cells of the scored routes.
5. **Choose the tier (Q9).** The free host while tonight's units fit its day and month caps:
   - Those caps are 9,000 and 270,000, which is 10% under the published 10,000/day and 300,000/month, because
     the API's live forecast calls share them.
   - Else the paid key while the paid monthly cap (900,000) fits. Else fail before any request.
   - `OPEN_METEO_FORECAST_TIER` = `free_then_paid` (default), `free` or `paid`.
6. Fetch yesterday plus 7 days per cell:
   - async, one timezone per request, 50 cells per request, ≤ 4 in flight;
   - a units-per-minute token bucket (400, under the free 600/min);
   - retries on 429/5xx; the key is never logged.
7. Write `cell_daily_conditions` through the existing validator and upsert, so ERA5 precedence holds, and
   write `forecast_cell_extras`.
8. Score each route-day. Compute the factor indicators against the cell's climatology with the lapse rate,
   then CM, `cm_lo` and `cm_hi` from the adopted factors (§1, §2). Then rank (§3).
9. Publish if at least 80% of cells were fetched, or if CM is 1 anyway (rules off, or nothing adopted).
   Supersede an earlier run of the same date.
10. Compress finished weeks (§4), prune, and ping healthchecks.

### Failure modes

| Failure | Behaviour |
|---|---|
| Some cells fail to fetch | Those routes get CM = 1, `cm_source = 'no_forecast'`; the API labels the day "seasonal baseline only". |
| Most cells fail (< 80 % ok) | Run `failed`, not published. The API keeps serving the last published run for the dates it covers (its D1 is today's D0), and the monthly score with `score_basis = 'monthly'` beyond that. Healthcheck `/fail`. |
| Free caps full and no paid key, or paid cap full | Run `failed` before any request; monthly fallback as above. |
| No active RR model | No run; `/fail`. |
| No active conditions model, or nothing adopted | CM = 1, `cm_source = 'no_model'` or rules with no factor; published. |
| Open-Meteo returns a bad body | The validator quarantines the row (existing `ValidationReport`); the cell counts as failed. |
| Beat fires twice / task redelivered | Advisory lock; the second exits. A rerun the same day publishes a new run that supersedes the first. |
| Worker dies mid-run | Run stays `running`; next night marks stale `running` runs `failed` and prunes their rows. |

## 6. API changes

- `model_scores.get_day_score(s)(db, route_id(s), date)`: one statement joins the newest `published`
  run of the active version, its `route_daily_scores` row for the date, and the `route_scores` row for the
  date's month. If the daily row exists, percentile and range come from it, `score_basis = 'daily'`, and
  `lead_day`, `forecast_confidence`, `cm` and the fired factor ids (`conditions`) are added. If not, the monthly row is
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
- Q10: every response carries `score_basis` (`daily | monthly`) and `score_basis_note`, a plain sentence ("Monthly average for this route type and month; no daily forecast score covers this date."). The compact map marker carries `score_basis` too.
- Cache key: `safety:v2:{model_version}:{run_id or m}:{route_id}:{date}`. A new published run or a
  promotion misses the cache by construction.
- The frontend date picker is limited to D0..D6 of the published run (frontend work, separate branch).

## 7. Cost (Open-Meteo)

Read 2026-12-21 from open-meteo.com/en/pricing and /en/terms:

- Free: non-commercial only, 600/min, 5,000/h, 10,000/day, 300,000/month. The terms list "private or
  non-profit websites or apps that do not have subscriptions or advertising" as non-commercial.
- Standard: 1M calls/month. Professional: 5M. The dollar figures sit in a Stripe widget the static page does
  not show; the repo read $29 and $99 on 2026-09-28. Re-check before buying.

This job costs 1 call per cell (9 variables, 8 days). That is ~4,100–4,600 cells, so ~4.6K/night and
~140K/month: inside the free caps (Q9: free first). At the spec's 15K-cell upper estimate the free day cap no
longer fits and the paid fallback takes over.

## 8. Built vs waiting

**Built on the branch:**
- migration 0018;
- the estimator, store and CLI;
- the nightly fetch with tier fallback;
- factor-based CM with the lapse rate;
- ranking, weekly compression and API labels;
- the `scorer` role (`create_role_scorer.sql`, `grants_daily_scores.sql`, `verify_roles_daily.sql`) and the
  `grants_phase3.sql`/verify updates for the new model tables and trainer's fit inputs;
- tests.

**Waiting:**
- C3 data, then `fit`, the model card, owner review and `activate`;
- the likely-date tag column;
- forecast-skill measurement;
- A3 permission for avalanche data;
- an NWS alerts client and history;
- the frontend: date-picker limit, monthly label, day labels;
- moving `/forecast`'s live weather onto stored rows.
