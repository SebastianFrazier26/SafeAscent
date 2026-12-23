# Daily risk scores: weather factors fitted to our accidents, on the monthly model (design, rev 3, 2026-12-22)

Status: **design ruled; estimation waits for C3 data**. Rev 3 (same day) follows the independent review of #71:
the primary design is now the standard time-stratified case-crossover, selection is on training years only,
and training and serving share one climatology calendar and one elevation reference. Rev 1 proposed hand-set rule multipliers. The owner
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

### 1.1 Design: the standard time-stratified case-crossover

- **Case:** one day-precise climbing accident (`accident_conditions`, day offset 0) linked to a catalog route
  with a known type group (`accident_route_links`). Its exposure is the weather on its local day in its
  0.1° cell (`cell_daily_conditions`, `record_kind = 'era5'`).
  - Accidents without a route link have no type group and are not cases. That is a known loss of cases,
    recoverable later through area-level type groups.
- **Referents (primary):** the time-stratified design of Janes, Sheppard & Lumley (2005, *Epidemiology*
  16:717–726).
  - Every other day with the same weekday in the same calendar month **and year**, at the same cell, in fixed
    strata. That is 3 or 4 referents per case.
  - Other accident days stay as referents. The standard design keeps them, and excluding them biases the
    relative risk upward.
  - Fixed strata avoid the overlap bias of symmetric or bidirectional designs. Place, year and month are held
    constant, and so is weekday (climbing traffic is weekly).
- **Sensitivity only:** cross-year referents, the same weekday and month in up to 8 years either side, with a
  linear year-offset term. They are fitted and recorded per factor (`sensitivity` in the model card) and never
  gate adoption.
- **Model:** weighted conditional logistic regression (Newton–Raphson; robust sandwich variance clustered by
  stratum, because the weights are precision weights). It is fitted per family (rock: sport, trad, rock;
  mountain: alpine, ice, mixed). Group-restricted factors (warm ice: ice and mixed) are structurally zero
  elsewhere. A group gets its own fit once it alone has enough cases.
- **Monthly and seasonal pattern:** held by design. Each stratum sits inside one calendar month of one year,
  so neither the month's baseline (the monthly model's job) nor long-run trends are re-learned here.
- **Likely dates:** weighted `CM_LIKELY_WEIGHT` (owner decision, 1.0: counted in full, §1.6) and tagged on the case. A refit without
  them must agree in direction before a factor is adopted.
- **Missing data:** a referent with any missing input is dropped. A case whose own day is missing drops its
  stratum. Missing is never "not exposed".
- **Collinearity:** before the fit, factor columns are checked for within-stratum variation and linear
  independence (the design a conditional fit actually sees). A collinear or constant factor is flagged with
  its reason and left out; the rest of the family is still fitted.

Code: `app/ml/conditions_model.py` (pure) and `app/ml/conditions_store.py`. The store has the dataset reader,
the versioned writer, and the `fit`, `activate` and `calibration` CLIs, run as trainer.

### 1.2 Factors

Factors are percentile anomalies against the cell's own climatology, or physical states. None is a tuned
threshold.

| Factor | Groups | Definition | Tier |
|---|---|---|---|
| `wet_rock` | rock | precip ≥ max(1 mm, the cell's 90th percentile of all-day precipitation for that calendar day) and tmax > 0 °C at the route | owner candidate |
| `wet_sandstone` | rock, sandstone | a wet day (≥ 1 mm) on D−1 or D | owner candidate (dormant: lithology unfilled) |
| `snow_on_rock` | rock | measurable snowfall (≥ 1 cm) on D−1 or D | owner candidate |
| `freeze_thaw` | mountain | tmin < 0 < tmax at the route | owner candidate |
| `warm_ice` | ice, mixed | tmax ≥ the calendar day's p90 (as ETCCDI TX90p) and > 0 °C at the route | owner candidate |
| `heat` | rock, alpine | tmax ≥ the calendar day's p90 (as TX90p) | evidence only |
| `cold` | all | tmin ≤ the calendar day's p10 (as TN10p) | evidence only |
| `wind` | all | max gust ≥ the calendar day's p90 | evidence only |
| `new_snow` | mountain | measurable snowfall on D−1 or D | evidence only |
| `thunderstorm`, `nws_alert`, `avalanche_danger` | — | — | not estimable: no history stored |

The precipitation cut is the 90th percentile of **all days**, wet and dry, pooled. It is not ETCCDI R95p,
which is the 95th percentile of wet days only. In dry cells that p90 can fall below 1 mm, which is why the
1 mm wet-day floor applies.

The 1 mm wet day (ETCCDI) and 1 cm measurable snow (WMO) are published definitions. The p90/p10 levels follow
the TX90p/TN10p convention. Sensitivity at p75 and p95 is reported, not used to choose.

**Climatology, stated honestly.** `cell_climatology` is computed by `app.pipelines.normals` from the
**trailing 10 complete ERA5 years** at each January window (each calendar day pooled ±7 days across those
years, linear-interpolated percentiles, ≥ 8 usable years). Two consequences:
- **The base period is recent.** Anomalies for case days back to 1990 are measured against a recent
  climate. That does not bias the within-stratum comparison: a case and its referents share the base, and
  within one month and year the climate is the same. It does shift how often a factor fires in older years.
- **It is looked up by calendar day.** The lookup is by `calendar_doy` (a leap-year calendar, so 1 March is 61
  in every year), the same function the normals job uses, in both training and serving. `tm_yday` is never
  used; a test pins this on a non-leap year.

**Lapse rate (Q8).** Before a 0 °C test, temperatures move from the cell to the route's elevation at
6.5 °C/km.
- The cell elevation is `cell_climate_normals.ref_elevation_m` in **both** training and serving, so the
  correction is identical. The forecast response's own elevation is stored only for comparison.
- Percentile anomalies are unaffected.
- With either elevation unknown, the cell value is used.

**Training vs serving data.** Factors are fitted on ERA5 (the archive's reanalysis, ~0.25° native, downscaled
by Open-Meteo to the cell point) and applied to Open-Meteo forecasts (best-match models, finer grids). Their
distributions differ:
- forecasts are typically sharper for convective precipitation and gusts;
- ERA5 drizzles more (many small precipitation days);
- ERA5 is smoother in complex terrain.

Two things limit the damage:
- Serving computes anomalies against the **same** `cell_climatology` percentiles.
- `conditions_store calibration --since D` compares each factor's frequency on Forecast-API days with its
  ERA5 frequency for the same cells and calendar months.

This check runs once forecast data has accumulated (after relaunch), and is reviewed before `activate`
and quarterly. A large gap is a reason not to activate, or to refit on matched forecast history.

**Exposure misclassification.** The cell is 0.1° and ERA5's native grid is coarser. Crag microclimate and
date errors (especially likely dates) misclassify exposure. Non-differential misclassification of a binary
exposure biases a relative risk **toward 1**, so fitted multipliers are conservative and real effects may
be missed, not invented.

**Rare factors.** Some factors may never reach the case threshold below, whatever their true effect. Warm ice
needs warm days among ice and mixed accidents, which are few. Such a factor stays at multiplier 1 and the
model card says why.

### 1.3 Adoption gates

Selection is on the **training years only**: the earliest 80% of case years, per family. A factor is
selected if all of these hold:

1. RR > 1. Q4: rules only raise risk; a protective estimate is reported, never used.
2. Holm-adjusted p < 0.05 across every (factor, family) tested in that run (both families pooled, never per family; the all-years refit is Holm-adjusted the same way). Up to 12 tests: 6 per family,
   fewer when a factor has no variation; wet sandstone is dormant. The unadjusted 95% CI lower bound must
   also be > 1.
3. **≥ `CM_MIN_EXPOSED_CASES` exposed accident days** (owner decision, 100; the Phase 3 spec's v2.3 gate).
   Approximate power for the primary design, with 3–4 referents per case:
   - Var(log RR) ≈ (M+1)/(M·n·p(1−p)), with M ≈ 3.4 referents, n ≈ 1,500 cases, and p the exposure share.
   - At p ≈ 0.067, i.e. 100 exposed cases: SE ≈ 0.12.
   - With Holm over 11 tests (first threshold α/11, z ≈ 2.84), 80% power needs log RR ≈ (2.84 + 0.84) × 0.12
     ≈ 0.43, i.e. RR ≈ 1.5.

   This is an approximation, recomputed on the real data in the model card.
4. The direction holds without the likely-dated cases.

Then, **per family**, the selected set is refitted on the training years and scored on the **held-out**
latest 20% of case years (`CM_HOLDOUT_SHARE`, an owner decision). It is scored by conditional
log-likelihood against the null, and by the mean probability given to the true accident day against
1/stratum size (the calibration check).
- A family whose held-out gain is not positive adopts nothing.
- The adopted multiplier is the all-years refit of a selected factor, which must pass gates 1–4 on all years
  too. The multiplier is the fitted RR. The combined CM is capped by the data cap (§1.6), never above 3.0.
- With nothing adopted, CM = 1.

### 1.4 Stored and served

`fit` writes `model.condition_models` (version, data hash, case counts, likely weight, alpha, N, definitions
including the config and every sensitivity estimate, per-family validation) and one `model.condition_factors`
row per (factor, family). A fit is a `candidate`.
- `activate` is an owner-present step. It retires the live version and activates the named candidate in one
  transaction.
- An unknown or non-candidate version raises, so the transaction rolls back and the live model stays.
- The nightly job reads only adopted factors of the one active version.
- Database CHECKs refuse an adopted factor without RR > 1 and CI lower bound > 1, or with a multiplier outside
  (1, 3].

### 1.5 Avalanche danger (Q7): terms check, 2026-12-22

- `https://api.avalanche.org/` answers only "Please contact avalanche.org / American Avalanche Association
  for permission". avalanche.org's terms page returns a Cloudflare block to automated clients.
- So there is no permission and no client is built. The owner can ask the American Avalanche Association
  (A3), ideally for historical danger ratings too, without which the factor cannot be estimated.
- `EXCLUSIVE` in `conditions_model.py` already makes avalanche danger take precedence over `new_snow` and
  `snow_on_rock`, so one snowfall never counts twice.

### 1.6 OWNER DECISIONS (ruled 2026-12-22)

Each is a setting in `app.config` (or a fixed rule where marked), bounds-checked at startup: holdout share in
(0, 1), likely weight in [0, 1], minimum cases ≥ 1, miss rate in [0, 1), cut-points ordered. Each is
recorded in every fitted version's `definitions.config`. Changing one is an owner decision.

| Decision | Value | Status |
|---|---|---|
| `CM_LIKELY_WEIGHT` | **1.0** | owner-decided 2026-12-23 ("count as 1 in both", same as the base model's `DatePolicy.likely_weight`); was 0.75 (2026-12-22) |
| `CM_REFERENT_SCHEME` | `same_month` (Janes et al. 2005); `cross_year` is a sensitivity analysis | owner-decided 2026-12-22 ("keep all four") |
| `CM_CROSS_YEAR_YEARS` | 8 (the sensitivity design's window) | owner-decided 2026-12-22 |
| `CM_MIN_EXPOSED_CASES` | 100 (power in §1.3) | owner-decided 2026-12-22 |
| `CM_HOLDOUT_SHARE` | 0.2 | owner-decided 2026-12-22 |
| `CM_MISS_RATE_MAX` | 0.01 (below this measured miss rate, an unforecast factor stops widening later days' range, §2) | owner-decided 2026-12-22 |
| `FORECAST_CONFIDENCE_HIGH_MAX_LEAD` / `_MEDIUM_MAX_LEAD` | 1 / 3 | owner-decided 2026-12-22 |
| Lapse rate | 6.5 °C/km (fixed rule) | owner-decided 2026-12-22 |
| Multiplier cap | **from the data, never above 3.0** (fixed rule, below) | owner-decided 2026-12-22 |
| Trainer read access to the fit's inputs | allowed (`grants_phase3.sql`) | owner-decided 2026-12-22 |
| Block the nightly job from writing ERA5 history | yes: column-level grants plus the 0018 trigger (§4) | owner-decided 2026-12-22 |
| Avalanche danger factor | not built; usable only with written permission, non-commercially | owner-decided 2026-12-22 |
| Second confidence score | design it before relaunch (§2 proposal) | owner-decided 2026-12-22 |

**The data cap.** Per family, the cap on the combined multiplier is the largest product of adopted
multipliers over a combination of adopted factors that actually held together on at least one accident day
(`data_caps`). 3.0 is only the hard upper bound.
- A combination never seen on an accident day is cut to that cap, not extrapolated. This holds even if the
  combination appears on referent days.
- With nothing adopted the cap is 1.
- It is stored per version (`cm_cap_rock_family`, `cm_cap_mountain`, CHECK 1–3) and applied to CM nightly.
- The range's upper end is bounded only by 3.0, because it carries uncertainty rather than the point estimate.

### 1.7 What runs now vs after C3

- **Now:** all code and tests.
  - The estimator tests: recover a known RR inside its CI, adopt nothing on null data, never adopt a
    protective factor, block below the case threshold, cap at 3, likely-date sensitivity, training-only
    selection, per-family holdout, collinear columns flagged without failing the family, and sensitivity
    designs recorded without gating.
  - The DB tests: the reader, strata, writer, activation and calibration.
  - The nightly fetch, ranking (CM = 1) and weekly compression.
- **After C3** (ERA5 rows for incident and route series, `cell_climatology`, `cell_climate_normals`):
  `fit`, then the model card, owner review and `activate`. Before C3, `fit` prints "no usable strata" and
  writes nothing.
- **After relaunch:** `calibration` once forecast data has accumulated.
- **Needs a column first:** the likely-date tag. Until then, `fit --likely-ids FILE`.

## 2. Confidence by lead time (Q5)

No guessed skill curve is used:

- **Day 0:** the forecast is taken as the day. CM and its range come from the fired factors' fitted
  multipliers and 95% CIs only.
- **Days 1–6:** an adopted factor the forecast does not show may still happen. Its CI upper bound joins
  `cm_hi`, so the score range widens on later days without inventing a number. That allowance drops for a
  factor once its **measured** miss rate at that lead day is under `CM_MISS_RATE_MAX` (owner decision, 1%). The miss rate is how often the forecast
  said "no" and ERA5 later said "yes".
- **Measuring forecast skill:** archive the nightly forecast's factor indicators per cell and lead day, and
  score them against ERA5 after C3's annual window. Alternatively, buy the Previous Model Runs API inside a
  Professional month. Until then, `miss_rate` returns unknown and the allowance stays.
- **Confidence word:** `forecast_confidence` is an ordinal label (D0–1 high, D2–3 medium, D4–6 low; cut-points
  are owner decisions, §1.6). It is not
  a number in the score; the range carries the numbers.
- **Second confidence score: superseded** by §2.1 (owner ruling 2026-12-22: one word, with the parts in the
  breakdown). The proposal below is kept for history.
- **Proposal (superseded): second confidence score.** An optional 0–1 "data confidence" combining:
  - the monthly model's evidence (n_eff geo and similar),
  - the fired factors' evidence (exposed cases, CI width),
  - the lead day's measured skill.

  It is defined as a product of normalized terms and shown beside the existing confidence. Proposal only, not
  built: its weights would themselves need evidence (calibration against held-out accidents).

### 2.1 One confidence word (owner ruling 2026-12-22)

"Keep one confidence word, factoring both nearby accidents and weather similarity into the score; the breakdown
shows what contributes." The served `confidence` is the **lowest** of up to three components
(`daily.combined_confidence`):

1. **Accident evidence:** the version's `route_scores.conf_level` from `posterior.confidence_level`. That is the
   width of the RR range plus the evidence gate on "high". The gate's `n_high`, `n_geo` and `n_own` are no
   longer hand-set: `tuning.select_conf` picks them jointly with the width cut-points from search grids.
   - **The gate can never be tuned off** (review of #71): `N_HIGH_GRID` and `N_OWN_GRID` exclude 0. `n_geo`
     may be 0, which only lets the own-incident arm decide.
   - A candidate passes only if every counted level's held-out coverage is in `LEVEL_COVERAGE`, **both pooled
     and on the borrowed-evidence-only cells** (no own incident mass), where a loose gate would show "high"
     on prior strength alone.
   - It also needs errors that do not fall as confidence drops, and a calibrated "low".
   - Among passing candidates it takes the largest share rated High or Medium, then the smaller `t_high`,
     then the stricter gate.
   - **Nested CV** (review of #71): choosing among ~1,600 candidates on the same folds overstates the coverage
     reported. `tuning.nested_conf_coverage` selects on all but one fold and measures per-level coverage on
     the left-out fold, pooled over folds. This outer coverage is recorded in the training report and model
     card (`tuning.conf_nested_cv`). The version's thresholds are still selected on all folds.
   - **It gates promotion.** A counted level (≥ `MIN_LEVEL_EXPECTED` expected incidents) whose outer-fold
     coverage is outside `LEVEL_COVERAGE` fails `g4_nested_confidence` in `promote.evaluate_gate`, so the
     version is rejected. The reason ("high: outer-fold coverage 0.720 outside 0.85-0.97 …") is listed in full
     under "Blocked because" in the training report and issue. Thinner levels are skipped and listed as
     `skipped_levels`.
   - **Diagnostic:** `tuning.conf_borrowed_coverage` reports per-level coverage on borrowed-evidence-only cells
     in every training report.
   - **Root cause and fix (2026-12-22, `fix/unseen-area-calibration`):** the defect was in how held-out cells
     were scored, not in the hierarchy.
     - `Fitted.predict` passed every cell's full exposure `mu0` into the posterior. In a spatial fold the
       held-out states have `y_own = 0` because they were held out, not because nothing happened. Their
       exposure entered the posterior as "observed, no incidents", which pulled the rate toward zero and
       narrowed the range.
     - An unobserved cell's exposure no longer enters (`observed`, defaulting to the training mask), so its
       posterior is its prior. The area level's between-area variance was already estimated (marginal
       likelihood `kappa_area`), and the prior carries it.
     - Results on the synthetic training world:

       | | Before | After |
       |---|---|---|
       | Spatial held-out coverage | 0.61 | 0.876 |
       | phi | 4.0 | 1.0 |
       | Borrowed-evidence medium coverage | 0.73 | 0.88 |
       | Nested coverage (high / medium / low) | — | 0.90 / 0.88 / 0.92 |
       | Stability churn | — | 0.082 |

       The end-to-end promotion test passes again.
     - Production scoring is unchanged: every cell is observed there, and a zero is a real zero.
     - An extra "between-area spread around the archetype" term was tried and rejected on evidence. It
       over-covered "low" (0.970), made `g2_zero_history` fail, and lowered the held-out log score (−2.95 vs
       −2.88).
   - The old values (10, 5, 1) survive only as `fixtures.FIXTURE_GATES` for synthetic tests. A version trained
     before this keeps the gates stored in its thresholds.
2. **Weather evidence** (daily scores whose CM came from fitted factors): `cm_hi / cm_lo`, judged against the
   weather word's **own** cut-points, `condition_models.weather_conf_high` / `_medium`.
   - They are calibrated on this quantity with the same held-out coverage method: on held-out strata, the
     per-level coverage of the case day's predicted-probability interval from the factor CIs, across
     `RATIO_GRID` pairs, nested as above. That needs C3's ERA5 history and a season of archived forecasts,
     so it is not built yet.
   - **Until then the columns are NULL and the weather component is "not yet calibrated"**: shown in the
     breakdown, left out of the word. The RR width cut-points are never borrowed (review of #71).
   - It is also not applied (None) when the weather does not enter the score. The breakdown names the actual
     reason: switched off (`disabled`), no factor with enough evidence (`no_model`), or no forecast.
3. **Days ahead:** `forecast_confidence(lead)` with the owner-set cut-points (§1.6).

A monthly score (outside the 7 days) has only component 1.

**Shown.** Only the one word appears with a score (chips, map, detail). `GET /risk-breakdown` adds
`confidence_components`:
- `data` (level, and the "≈ N local, M from similar routes elsewhere" evidence);
- `weather` (level, source, multiplier, range, fired factors);
- `days_ahead` (lead day, level).

The frontend's Risk Breakdown tab renders them as "How sure is this score?" above "What drives this score".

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

Migration `0018_route_daily_scores`. Re-chained 2026-12-23 (id unchanged): 0015 → 0016 → 0017 → 0020 → 0021
→ 0019 → 0011 → 0012 → 0013 → 0018 this, so its `down_revision` stays `0013_drop_legacy_weather`. It is applied in an owner session with `MIGRATOR_DATABASE_URL`.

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

**Spend ledger.** `model.daily_runs` rows are never pruned (a few hundred a year). The monthly and daily
Open-Meteo caps sum `units_spent` from them; a test holds the caps across the 14-day daily prune.

**ERA5 guard (least privilege; owner ruling 2026-12-22).** At grant level, `scorer` has SELECT on
`cell_daily_conditions`, and column-level INSERT and UPDATE on exactly the columns the upsert writes:
- no UPDATE of the key columns;
- none of the alert, AQI, SWE or snow-depth columns other jobs own;
- no DELETE or TRUNCATE.

Grants cannot distinguish an ERA5 row from a forecast row, so the row-level part is the trigger below. A `BEFORE INSERT OR UPDATE` trigger from 0018 refuses, for `current_user = 'scorer'` only:
- any row that is not `forecast` or `stopgap` with source `open_meteo_forecast`;
- any update of an ERA5 row.

That makes "never touch paid ERA5 data" a database rule, not just the upsert's WHERE. A trigger rather than
row-level security: RLS would need a policy for every role reading the table, and a wrong policy fails
silently as an empty read. The trigger only ever refuses scorer. `verify_roles_daily.sql` checks it exists
and is enabled.

**Connections.** `scorer` has `CONNECTION LIMIT 4`. A run holds 2: its advisory-lock connection and one
writer. `fetch_all` serializes writes while fetches overlap, and a test pins at most one concurrent write.
That leaves room for a redelivered task (which exits on the lock) and a manual run.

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
