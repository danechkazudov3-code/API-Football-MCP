# Historical model validation report

**Status: EXPERIMENTAL — not validated for betting recommendations.**

This report records the reproducible temporal holdout evaluation run on 4 December 2026. It is a probability-quality assessment, not evidence of profitable betting.

## Evaluation design

- Training/calibration period: 2024/25 season.
- Untouched holdout period: 2025/26 season.
- Competitions: Premier League, La Liga, Serie A, Bundesliga and Ligue 1.
- Training predictions: 1,512.
- Holdout predictions: 1,687.
- Holdout odds coverage: 1,687/1,687.
- Data provider: Football-Data.co.uk.
- Historical market reference: same-source average closing 1X2 odds, converted to no-vig probabilities.
- These historical prices are **not PARI odds** and are not substituted for PARI in the live recommendation flow.

The backtest is chronological. Team identifiers are unified by league and normalized team name across seasons. Team form and opponent-strength inputs use only results available before each fixture. Venue-specific rates require at least three prior matches at each venue and are shrunk toward the prior league scoring rate.

Temperature parameters and Dixon-Coles rho are fitted on 2024/25 only. No 2025/26 result is used to fit them.

## Aggregate 2025/26 holdout results

Lower Brier Score, Log Loss and ECE are better.

| Method | 1X2 Brier | 1X2 Log Loss | 1X2 ECE | Over 2.5 Brier | Over 2.5 ECE |
|---|---:|---:|---:|---:|---:|
| Poisson, raw | 0.61090 | 1.02079 | 0.04697 | 0.25133 | 0.06754 |
| Poisson + temperature scaling | 0.60797 | 1.01612 | 0.03161 | 0.24658 | 0.01869 |
| Dixon-Coles, raw | 0.61080 | 1.02067 | 0.04568 | 0.25133 | 0.06754 |
| Dixon-Coles + temperature scaling | 0.60797 | 1.01611 | 0.03086 | 0.24658 | 0.01869 |
| No-vig closing market | **0.58266** | **0.97847** | — | Not available | — |

The raw and calibrated model 1X2 accuracy was 50.8%. The market comparison is based on the same 1,687 holdout matches.

### Calibration parameters

- Poisson 1X2 temperature: 1.20.
- Over 2.5 temperature: 2.09.
- Dixon-Coles fitted rho: -0.009.

Calibration improves reliability metrics, especially Over 2.5, but does not close the gap to the market. Dixon-Coles produces only a negligible improvement over pure Poisson on this holdout; its rho estimate is close to zero.

## Per-league comparison: calibrated Poisson vs no-vig market

| League | Model Brier | Market Brier | Model Log Loss | Market Log Loss |
|---|---:|---:|---:|---:|
| Premier League | 0.62786 | 0.61049 | 1.04376 | 1.01576 |
| La Liga | 0.58208 | 0.57161 | 0.97850 | 0.96549 |
| Serie A | 0.61571 | 0.58016 | 1.02684 | 0.97433 |
| Bundesliga | 0.59224 | 0.56035 | 0.99650 | 0.94924 |
| Ligue 1 | 0.62184 | 0.58739 | 1.03523 | 0.98287 |

The market is better by both Brier Score and Log Loss in all five leagues.

## Incremental-signal test against the market

A separate convex blend experiment fitted the model weight on 2024/25 log loss and evaluated it on the untouched 2025/26 holdout:

- Training sample: 1,512 matches.
- Fitted model weight: **0.00**.
- Fitted market weight: **1.00**.
- The resulting holdout blend exactly matched the no-vig market benchmark.

This means the current model did not add measurable 1X2 information beyond the historical closing market in this test. The blend is not enabled in production.

## Operational conclusions

1. The model remains experimental. It does not currently beat the historical no-vig market benchmark.
2. Temperature scaling is evaluation-only. Its fitted parameters are not enabled in production.
3. Dixon-Coles remains optional and experimental. The production default is still pure Poisson; non-zero rho is not enabled by the live scanner.
4. `VALUE_BET` remains disabled until independent, time-safe validation and uncertainty bounds are established. Positive point-estimate EV may only be shown as a tentative `LEAN`, not as proof of value.
5. ROI, closing-line value (CLV), staking performance and drawdown have not been evaluated. No profitability claim is made.
6. Current historical odds are Football-Data.co.uk average closing prices, not PARI. Live PARI snapshots must be collected separately before a PARI-specific strategy can be evaluated.

## Required next work

- Collect and persist timestamped PARI odds without mixing bookmakers.
- Add a verifiable xG/xGA source and test whether it improves holdout performance.
- Repeat temporal validation over additional seasons and competitions.
- Add uncertainty intervals and assess calibration stability across leagues and time.
- Verify the production Neon write/read path using the isolated MCP storage-test tool. The ephemeral PostgreSQL CI integration passes, but the production Neon round-trip is still unconfirmed.
- Only consider enabling calibrated or Dixon-Coles probabilities after they improve multiple untouched holdouts and remain stable against the same-bookmaker market benchmark.
