# Daily prediction collection

The default branch is `master`; the active prediction engine and collector
code are maintained on `feature/prediction-engine`. The scheduled workflow
runs from `master` and explicitly checks out the engine branch.

## Required GitHub Actions repository secrets

Configure these under **Settings → Secrets and variables → Actions**:

- `THE_ODDS_API_KEY`: The Odds API credential.
- `PREDICTION_JOURNAL_DATABASE_URL`: Neon PostgreSQL connection string used
  by the prediction journal.

These are GitHub Actions secrets, not Render environment variables. Copy the
corresponding values from the existing trusted configuration; never commit
credentials or paste them into workflow files. The workflow checks presence
only and never prints values. If either is missing, the scheduled job fails
before external requests or database writes.

## Execution

- Daily at 06:15 UTC.
- Manual run is available from the Actions tab on `master`.
- Four-day fixture horizon, at most five fixtures per league.
- The collector makes at most one The Odds API request per supported league
  in each run and records quota information in its output.
- Only successful forecasts with a finite model probability strictly between
  zero and one are persisted.
- Insufficient-data and failed forecasts are not written.
- The collector uses an idempotency key tied to the GitHub workflow run, so a
  rerun of the same workflow run does not duplicate its snapshot batch.

## Source and validation boundary

The scheduled collector currently uses Open-Matchday for fixtures and The Odds
API for bookmaker prices. It does **not** substitute those prices for PARI and
must preserve the provider/source label. A missing odds feed is not a PARI
quote.

Forecasts remain experimental and unvalidated. This automation does not
claim profitability or enable validated VALUE_BET status. No paid services or
resources are provisioned.
