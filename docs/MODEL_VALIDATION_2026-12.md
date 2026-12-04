# Historical model validation report

**Status: EXPERIMENTAL — not validated for betting recommendations.**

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

The market is better by both Brier Score and Log Loss in all five leagues. These are point estimates; the next evaluation run will additionally report paired match-level bootstrap confidence intervals for model-minus-market differences.

## Operational conclusions

1. The model remains experimental. It does not currently beat the historical no-vig market benchmark.
2. Temperature scaling is evaluation-only. Its fitted parameters are not enabled in production.
3. Dixon-Coles remains optional and experimental. The production default is still pure Poisson; non-zero rho is not enabled by the live scanner.
4. The model/market blend is not enabled: its training-fitted model weight was zero.
5. `VALUE_BET` remains disabled until independent, time-safe validation and uncertainty bounds are established. Positive point-estimate EV may only be shown as a tentative `LEAN`, not as proof of value.
6. ROI, closing-line value (CLV), staking performance and drawdown have not been evaluated. No profitability claim is made.
7. Current historical odds are Football-Data.co.uk average closing prices, not PARI. Live PARI snapshots must be collected separately before a PARI-specific strategy can be evaluated.

## Required next work

- Collect and persist timestamped PARI odds without mixing bookmakers.
- Configure and live-validate the optional PitchAPI xG provider using a free API key; the provider is currently disabled and research/on-demand only. Then test whether an xG-driven model improves a later untouched holdout.
- Repeat temporal validation over additional untouched seasons and competitions.
- Use paired match-level bootstrap intervals for market-comparison uncertainty, then assess calibration stability across leagues and time.
- Verify the production Neon write/read path using the isolated MCP storage-test tool. The ephemeral PostgreSQL CI integration passes, but the production Neon round-trip is still unconfirmed.
- Only consider enabling calibrated or Dixon-Coles probabilities after they improve multiple untouched holdouts and remain stable against the same-bookmaker market benchmark.
