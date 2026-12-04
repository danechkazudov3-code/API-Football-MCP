# Historical model validation report

**Status: EXPERIMENTAL — not validated for betting recommendations.**

## Production operational status — 4 December 2026

This section records the current deployed data and storage state. It does not change the historical holdout results below.

- Render production is live on commit `52352c5190fb2e4bb623ca549ca6edf94e559773` (includes Odds API integration, Open-Matchday fallback, automatic journal persistence and duplicate-write protection for batch scans).
- The Odds API key was verified by real production requests. The live smoke test returned 40 soccer competitions in the catalogue, 20 EPL events, 24 bookmakers, 410 complete h2h markets, 276 totals markets and 195 complete Over/Under 2.5 lines. The last observed free-tier quota was 489/500 credits remaining (11 used). This is a point-in-time observation, not a coverage guarantee.
- Open-Matchday loaded 10 upcoming EPL fixtures and 130 current-season historical results for the 7-day window. Three exact fixture matches were found against the Odds API event list.
- A full experimental forecast smoke test completed with seven candidates, a matched Odds API event and status `LEAN`. It was deliberately not written to the journal.
- API-Football Free rejected the 2026/27 season request and reported access only to seasons 2022–2024. The current-season fallback therefore uses Open-Matchday for five major leagues.
- Open-Matchday is a daily snapshot for informational, non-commercial use with attribution required. It does not provide xG, injuries, confirmed lineups or live data.
- PitchAPI xG is disabled because `PITCHAPI_API_KEY` is not configured.
- The real Neon round-trip test succeeded in the isolated `journal_test_records` table. The production forecast tables remain empty: `prediction_snapshots=0`, `prediction_candidates=0`, `prediction_odds_history=0`. Six TEST rows are isolated in `journal_test_records`.
- Automatic append-only persistence for user-requested, sufficiently supported forecasts is deployed. It has not yet been confirmed by a real user-requested forecast; the next actual prediction will provide that verification.
- One-shot startup diagnostics and the isolated storage-test flag are disabled in production.

**Operational conclusion:** the manual current-season forecast path is technically operational for the five Open-Matchday leagues when The Odds API has a matching event. This does not establish model accuracy, positive EV calibration, CLV or profitability. `VALUE_BET` remains disabled.

This report records the reproducible temporal holdout evaluation run on 4 December 2026. It is a probability-quality assessment, not evidence of profitable betting.

## Evaluation design

- Training/calibration seasons: 2023/24 and 2024/25.
- Untouched holdout season: 2025/26.
- Competitions: Premier League, La Liga, Serie A, Bundesliga and Ligue 1.
- Training predictions: 3,195.
- Holdout predictions: 1,709.
- Holdout odds coverage: 1,709/1,709.
- Data provider: Football-Data.co.uk.
- Historical market reference: same-source average closing 1X2 odds, converted to no-vig probabilities.
- These historical prices are **not PARI odds** and are not substituted for PARI in the live recommendation flow.

The backtest is chronological. Team identifiers are unified by league and normalized team name across seasons. Team form and opponent-strength inputs use only results available before each fixture. Venue-specific rates require at least three prior matches at each venue and are shrunk toward the prior league scoring rate.

Temperature parameters, Dixon-Coles rho and the model/market blend weight are fitted on 2023/24–2024/25 only. No 2025/26 result is used to fit them.

## Aggregate 2025/26 holdout results

Lower Brier Score, Log Loss and ECE are better.

| Method | 1X2 Brier | 1X2 Log Loss | 1X2 ECE | Over 2.5 Brier | Over 2.5 ECE |
|---|---:|---:|---:|---:|---:|
| Poisson, raw | 0.60788 | 1.01663 | 0.05360 | 0.24978 | 0.04510 |
| Poisson + temperature scaling | 0.60416 | 1.01076 | 0.03349 | 0.24611 | 0.01596 |
| Dixon-Coles, raw | 0.60730 | 1.01610 | 0.05176 | 0.24978 | 0.04510 |
| Dixon-Coles + temperature scaling | 0.60421 | 1.01091 | 0.03363 | 0.24611 | 0.01596 |
| No-vig closing market | **0.58128** | **0.97656** | — | Not available | — |

The raw and calibrated Poisson 1X2 accuracy was 50.1%. The market comparison is based on the same 1,709 holdout matches.

### Calibration parameters

- Poisson 1X2 temperature: 1.29.
- Over 2.5 temperature: 1.81.
- Dixon-Coles fitted rho: -0.051.

Calibration improves reliability metrics, but the calibrated model remains worse than the market by Brier Score and Log Loss. Dixon-Coles does not improve the calibrated Poisson result; its calibrated Brier and Log Loss are slightly worse.

## Incremental-signal test against the market

A convex blend weight was fitted on 2023/24–2024/25 log loss, combining temperature-calibrated Poisson probabilities with same-match no-vig closing-market probabilities:

- Training sample: 3,195 matches.
- Fitted model weight: **0.00**.
- Fitted market weight: **1.00**.
- The resulting 2025/26 holdout blend exactly matched the no-vig market benchmark.

This means the current model did not add measurable 1X2 information beyond the historical closing market in this test. The blend is not enabled in production.

## Per-league comparison: calibrated Poisson vs no-vig market

| League | Model Brier | Market Brier | Model Log Loss | Market Log Loss |
|---|---:|---:|---:|---:|
| Premier League | 0.62142 | 0.60734 | 1.03482 | 1.01140 |
| La Liga | 0.58335 | 0.57161 | 0.98183 | 0.96549 |
| Serie A | 0.61543 | 0.57882 | 1.02589 | 0.97253 |
| Bundesliga | 0.58901 | 0.56193 | 0.99102 | 0.95138 |
| Ligue 1 | 0.60959 | 0.58340 | 1.01761 | 0.97735 |

The market is better by both Brier Score and Log Loss in all five leagues. The paired match-level percentile bootstrap (2,000 resamples, fixed seeds) estimates the following model-minus-market differences on the same holdout fixtures:

| Metric | Mean difference | Paired bootstrap 95% CI |
|---|---:|---:|
| Log Loss | +0.03421 | +0.02334 to +0.04507 |
| Brier Score | +0.02288 | +0.01523 to +0.03041 |

Positive differences favour the market. Both aggregate intervals are strictly above zero, so the model's worse point estimates are not plausibly explained by sampling noise alone under this bootstrap procedure. This is evidence against the current model adding 1X2 signal on this holdout; it is not an ROI or profitability test.

Per-league paired intervals are less conclusive in the Premier League and La Liga, but favour the market in the other three leagues:

| League | Matches | Log Loss difference (95% CI) | Brier difference (95% CI) |
|---|---:|---:|---:|
| Premier League | 370 | +0.02343 (-0.00079, +0.04638) | +0.01409 (-0.00291, +0.03128) |
| La Liga | 367 | +0.01634 (-0.00586, +0.03825) | +0.01174 (-0.00399, +0.02762) |
| Serie A | 370 | +0.05336 (+0.03028, +0.07634) | +0.03660 (+0.01984, +0.05248) |
| Bundesliga | 301 | +0.03964 (+0.01618, +0.06187) | +0.02708 (+0.01083, +0.04309) |
| Ligue 1 | 301 | +0.04026 (+0.00963, +0.06818) | +0.02619 (+0.00543, +0.04703) |

Intervals are paired percentile bootstrap intervals for match-level model-minus-market differences, with deterministic seeds. They quantify sampling uncertainty only and do not account for every source of model, market, or data-provider uncertainty.

## Operational conclusions

1. The model remains experimental. It does not currently beat the historical no-vig market benchmark.
2. Temperature scaling is evaluation-only. Its fitted parameters are not enabled in production.
3. Dixon-Coles remains optional and experimental. The production default is still pure Poisson; non-zero rho is not enabled by the live scanner.
4. The model/market blend is not enabled: its training-fitted model weight was zero.
5. `VALUE_BET` remains disabled until independent, time-safe validation and uncertainty bounds are established. Positive point-estimate EV may only be shown as a tentative `LEAN`, not as proof of value.
6. ROI, closing-line value (CLV), staking performance and drawdown have not been evaluated. No profitability claim is made.
7. Current historical odds are Football-Data.co.uk average closing prices, not PARI. Live PARI snapshots must be collected separately before a PARI-specific strategy can be evaluated.

## Required next work

- Collect and persist timestamped The Odds API odds without mixing bookmakers; keep bookmaker identity and provider update times. PARI is no longer a required source.
- If a free PitchAPI key becomes available, evaluate its xG/xGA data as a research-only input. Do not enable it in production unless it improves later untouched holdouts.
- Build chronological backtests from timestamped odds actually observed by The Odds API; the free tier does not include historical odds snapshots. Do not automatically ingest Football-Data.co.uk because its terms restrict automated bots/scrapers/AI.
- Use paired match-level bootstrap intervals for market-comparison uncertainty, then assess calibration stability across leagues and time.
- Verify automatic forecast persistence on the first real user-requested prediction. The isolated production Neon round-trip has already passed; keep test rows separate from forecast history.
- Only consider enabling calibrated or Dixon-Coles probabilities after they improve multiple untouched holdouts and remain stable against the same-bookmaker market benchmark.


## Independent xG benchmark

An additional offline evaluation used the openplay CC-BY 4.0 dataset across the same five leagues. The xG-driven Poisson variant replaced prior goals with prior xG/xGA, while actual goals remained the target. It used the same clean fixtures and the same 2023/24–2024/25 calibration and 2025/26 holdout split as the goals baseline.

On 1,708 holdout matches, the xG variant underperformed the goals baseline:
- Log Loss difference (xG minus goals): +0.00852; paired bootstrap 95% CI +0.00214 to +0.01488.
- Brier difference: +0.00623; paired bootstrap 95% CI +0.00166 to +0.01054.

On the 1,324 holdout matches with complete Football-Data.co.uk average closing 1X2 prices, both models also underperformed the no-vig market. The xG variant did not improve the baseline and is not promoted into production. These odds are not PARI prices; no ROI or CLV was evaluated.

Full methodology and results: [OPENPLAY_XG_BACKTEST.md](OPENPLAY_XG_BACKTEST.md).


### Totals market validation

The historical backtest now compares Over/Under 2.5 against a complete same-source, same-timing no-vig market. On the 1,324 holdout matches with Football-Data.co.uk average closing total-goals odds:
- Goals baseline Log Loss 0.68788 vs market 0.67528; model-minus-market +0.01261 (95% CI +0.00532 to +0.02042).
- xG-driven Log Loss 0.68408 vs market 0.67528; model-minus-market +0.00881 (95% CI +0.00125 to +0.01653).
- Goals baseline Brier 0.24742 vs market 0.24128; difference +0.00614 (95% CI +0.00251 to +0.01005).
- xG-driven Brier 0.24553 vs market 0.24128; difference +0.00425 (95% CI +0.00077 to +0.00787).

The xG variant's paired improvement over the goals baseline on totals is inconclusive: Log Loss difference -0.00150 (95% CI -0.00635 to +0.00337), Brier difference -0.00075 (95% CI -0.00305 to +0.00151). Both intervals include zero. The closing market remains better than either model on this holdout. These are historical market averages, not PARI prices; no ROI or CLV was evaluated.
