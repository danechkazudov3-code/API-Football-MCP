# Independent historical xG evaluation

**Purpose:** offline research and model comparison only. This pipeline does not feed live predictions, create journal records, or enable betting statuses.

## Data source

The pipeline uses the public [openplay data-v0.1.0 release](https://github.com/nlbair/openplay/releases/tag/data-v0.1.0):

- Data licence: CC-BY 4.0; attribution: **openplay (Noah Bair)**.
- The release contains match-level team statistics including xG and xGA, with coverage for the big five European leagues from 2014/15 through 2025/26.
- The package is pinned to `openplay==0.1.0`; its downloader verifies release-file SHA-256 checksums.
- Only the small `matches.parquet`, `team_match_stats.parquet`, and `data_issues.csv` assets are downloaded by the evaluation job. The 41.6-million-event dataset is not downloaded.
- This is a snapshot, not a live feed. The release is marked preview. Matches with known issues are excluded.
- Availability limitation (checked 2026-12-08): the package downloader's configured public data repository/release endpoint returns HTTP 404. The historical results below are preserved from the successful 2026-12-04 run, but the xG evaluation is not currently reproducible until the upstream data release is restored or its maintainer publishes a replacement. CI checks the release first and marks the xG job as skipped when the dataset is unavailable; a skip is not a successful xG validation.

The openplay data licence is CC-BY 4.0. Its README says the underlying event data was collected from public match pages and provides a rights-holder removal contact. This project uses the dataset for internal, non-commercial research and preserves attribution; it is not represented as a first-party or official league data feed.

## Evaluation design

- Competitions: Premier League, La Liga, Serie A, Bundesliga and Ligue 1.
- Training/calibration: 2023/24 and 2024/25.
- Untouched temporal holdout: 2025/26.
- Actual match goals remain the target. xG is used only as historical input for estimating future goal rates.
- The goals-based baseline and xG-driven model are evaluated on the exact same clean fixture set.
- For each fixture, only earlier completed matches contribute to team xG/xGA history. Same-calendar-day results are added only after every fixture that day has been forecast.
- Team attack/defence strength and league baseline are estimated from prior xG/xGA in the xG model.
- Each model receives its own temperature calibration fitted only on the two training seasons.
- Historical Football-Data.co.uk closing prices are joined only on exact competition, date, home/away team alias and final-score agreement. These prices are historical market references only.
- Paired bootstrap confidence intervals compare xG vs goals and each model vs the same-match no-vig market.

## Data-quality rules

- Exclude every match listed in openplay `data_issues.csv`.
- Require both home and away team-match-stat rows.
- Require finite, non-negative xG and xGA values.
- Require home xGA to agree with away xG, and vice versa, within 0.02.
- Require team-stat goals to agree with the official 90-minute score.
- Do not impute missing xG with goals or zero.
- Ambiguous market keys are excluded from odds joins. Market joins must also match the score.

## Interpretation

This is an independent research benchmark, not a production feature. Even if xG improves the goals baseline, that alone does not establish a betting edge, positive ROI, closing-line value, or live-market performance. Production forecasts remain unchanged until the source, calibration and multiple later holdouts are validated.


## Results: 2025/26 holdout (run 2026-12-04)

**Research result**

The successful GitHub Actions run evaluated 5,251 clean xG fixtures across the five leagues, producing 4,898 time-safe forecasts. Separate calibration used 3,190 forecasts from 2023/24–2024/25; the 2025/26 holdout contained 1,708 forecasts. Complete historical closing 1X2 odds were available for 1,324 holdout matches. No dataset download failures occurred; 4 known data-issue matches in the target scope were excluded.

### xG model versus goals baseline

Both models were evaluated on the exact same 1,708 holdout matches and calibrated separately on the training seasons.

| Metric | xG model minus goals model | Paired bootstrap 95% CI |
|---|---:|---:|
| 1X2 Log Loss | +0.00852 | +0.00214 to +0.01488 |
| 1X2 Brier Score | +0.00623 | +0.00166 to +0.01054 |

Positive differences mean the xG-driven variant is worse. Both intervals are above zero. In this implementation, replacing historical goals with this provider's xG/xGA did not improve the existing baseline.

### Comparison with historical closing market

The market comparison uses 1,324 holdout matches with complete Football-Data.co.uk average closing 1X2 prices. These are historical market references.

| Model | Log Loss | Model minus market (95% CI) | Brier | Model minus market (95% CI) |
|---|---:|---:|---:|---:|
| Goals baseline | 1.01119 | +0.03954 (+0.02689, +0.05260) | 0.60463 | +0.02655 (+0.01755, +0.03530) |
| xG-driven | 1.01803 | +0.04638 (+0.03216, +0.06141) | 0.60981 | +0.03173 (+0.02140, +0.04174) |
| No-vig closing market | 0.97165 | — | 0.57808 | — |

The market outperformed both models on both metrics, with paired bootstrap intervals strictly above zero.

### Decision

**Do not switch the production model to this xG feature.** The independent xG source was useful for testing but did not improve predictive quality in this simple Poisson implementation. Keep it as an offline research benchmark only. No live forecasts, model weights, VALUE_BET rules or journal behavior were changed. No ROI or CLV was calculated.


### Over/Under 2.5 market comparison

The same 1,324 holdout matches also have complete two-way average closing over/under 2.5 odds. The parser selects a complete pair from one source and one timing; this run used only `Football-Data.co.uk avg_closing total-goals odds`. No opening/closing or bookmaker/market-average prices were mixed.

| Model | Log Loss | Model minus market (95% CI) | Brier | Model minus market (95% CI) |
|---|---:|---:|---:|---:|
| Goals baseline | 0.68788 | +0.01261 (+0.00532, +0.02042) | 0.24742 | +0.00614 (+0.00251, +0.01005) |
| xG-driven | 0.68408 | +0.00881 (+0.00125, +0.01653) | 0.24553 | +0.00425 (+0.00077, +0.00787) |
| No-vig closing market | 0.67528 | — | 0.24128 | — |

The market outperformed both models on Over/Under 2.5 as well. The xG variant's paired difference versus the goals baseline was small and inconclusive:
- Log Loss difference (xG minus goals): -0.00150; paired 95% CI -0.00635 to +0.00337.
- Brier difference: -0.00075; paired 95% CI -0.00305 to +0.00151.

The intervals include zero. The apparent xG improvement in totals is not statistically clear on this holdout and does not overcome the market.
