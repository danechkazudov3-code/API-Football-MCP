# Daily automatic prediction collection

The repository includes a free-tier daily collector at
`scripts/daily_prediction_collector.py`. It reads the daily Open-Matchday
fixture/form files, requests The Odds API once per domestic league that has
upcoming fixtures, builds experimental pre-match forecasts, and appends valid
model candidates to the Neon prediction journal.

## Collection limits

- Runs once per day at 06:15 UTC through GitHub Actions.
- Scans the five mapped domestic leagues: Premier League, La Liga, Serie A,
  Bundesliga, and Ligue 1.
- Looks two calendar days ahead and analyzes at most five fixtures per league.
- Makes no Odds API request for a league with no upcoming fixtures.
- Makes at most one Odds API request per active league, requesting
  `h2h,totals` in the EU region. At the documented two-credit request cost,
  the hard upper bound is 10 credits per run / about 300 credits in a 30-day
  month if all five leagues have fixtures every day. Actual use should be
  lower. The provider's current quota headers are reported after each run.
- A run is idempotent for its date window. Re-running the same daily window
  does not create duplicate snapshots.
- The collector writes only successful forecasts with at least one valid model
  probability. It does not create placeholder forecasts when model inputs are
  insufficient. NO_BET candidates remain in the journal.
- No paid Render services, cron jobs, or additional databases are created.

The quota estimate uses the provider request cost observed in the integration
documentation and is a ceiling, not a guarantee of current provider pricing or
free-tier limits. Stop the workflow if provider quota counters show unexpected
consumption.

## GitHub Actions configuration

The scheduled workflow is stored on the repository default branch. The
workflow checks out the deployed application branch
`feature/prediction-engine` before running the collector.

Add these repository Actions secrets under
**Settings → Secrets and variables → Actions**:

- `THE_ODDS_API_KEY`: copy the existing key from the Render service
  environment. Do not paste it into source code, workflow YAML, or logs.
- `PREDICTION_JOURNAL_DATABASE_URL`: copy the existing Neon connection URL
  from the Render service environment. Do not expose it in logs or commits.

The GitHub Actions integration used here cannot create repository secrets.
The values must be added once by a repository administrator. The collector
fails before making external requests if either secret is missing.

This repository is a fork. GitHub disables scheduled workflows on forks by
default; enable Actions for this repository in GitHub settings if the schedule
does not start. The workflow also supports manual `workflow_dispatch` runs.

## Data quality and limitations

Open-Matchday is a daily informational fixture/form snapshot, not a live feed.
It does not provide xG, injuries, confirmed lineups, or live match data. The
Odds API supplies bookmaker prices and provider timestamps; an event is matched
using exact normalized home/away team names and the documented date/kickoff
matching checks. No-vig probabilities are calculated only within complete
markets from one bookmaker.

All generated forecasts remain experimental and unvalidated. The collector
does not enable `VALUE_BET`, place bets, or imply profitability. Historical
snapshots are append-only; the daily idempotency marker prevents duplicate
writes for the same scan window.
