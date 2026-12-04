# Independent historical xG evaluation

**Purpose:** offline research and model comparison only. This pipeline does not feed live predictions, create journal records, or enable betting statuses.

## Data source

The pipeline uses the public [openplay data-v0.1.0 release](https://github.com/nlbair/openplay/releases/tag/data-v0.1.0):

- Data licence: CC-BY 4.0; attribution: **openplay (Noah Bair)**.
- The release contains match-level team statistics including xG and xGA, with coverage for the big five European leagues from 2014/15 through 2025/26.
- The package is pinned to `openplay==0.1.0`; its downloader verifies release-file SHA-256 checksums.
- Only the small `matches.parquet`, `team_match_stats.parquet`, and `data_issues.csv` assets are downloaded by the evaluation job. The 41.6-million-event dataset is not downloaded.
- This is a snapshot, not a live feed. The release is marked preview. Matches with known issues are excluded.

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
- Historical Football-Data.co.uk closing prices are joined only on exact competition, date, home/away team alias and final-score agreement. These prices are market references, not PARI odds.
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

This is an independent research benchmark, not a production feature. Even if xG improves the goals baseline, that alone does not establish a betting edge, positive ROI, closing-line value, or PARI-specific performance. Production forecasts remain unchanged until the source, calibration and multiple later holdouts are validated.
