# The Odds API provider

Status: **read-only adapter implemented; live account and coverage not yet verified**.

## Why this provider

The Odds API publishes a free tier with 500 credits per month, soccer competition
coverage, EU/UK bookmaker regions, and the featured markets h2h (1X2), spreads,
and totals. Its sports catalogue endpoint does not consume quota. A normal odds
request costs one credit per market per region; therefore the default h2h +
totals request in one region costs two credits. The free tier does not include
historical odds snapshots.

Official references:
- https://the-odds-api.com/
- https://the-odds-api.com/liveapi/guides/v4/

## Configuration

Set the Render environment variable `THE_ODDS_API_KEY` after obtaining a free
provider key. The key is sent only in the `x-api-key` header; it is not returned
in tool output or logged by this adapter. No paid plan or resource is required.

## MCP tools

- `get_the_odds_api_soccer_sports(include_inactive=False)`: lists supported
  soccer competition keys. The catalogue request does not consume monthly
  odds credits.
- `get_the_odds_api_soccer_odds(sport_key, regions="eu", markets="h2h,totals")`:
  fetches upcoming/live events and bookmaker markets. Use exact `soccer_*`
  keys from the catalogue. The response preserves event IDs, team names,
  kickoff, bookmaker keys, market outcomes, prices, and provider update times.
  Quota counters are returned when present.

## Safety and integration boundary

This adapter is read-only. It does not place bets, modify the prediction journal,
or feed the production recommendation engine. The model integration remains
disabled until all of the following are checked against a real free-tier key:

1. Soccer competitions needed by the project are actually available.
2. EU/UK regions return useful bookmaker coverage on the free tier.
3. Full 1X2 markets and the required totals lines are returned for target events.
4. Event matching to the project's fixture IDs is deterministic using teams,
   competition, and kickoff; ambiguous matches fail closed.
5. Quote timestamps and suspended/closed market behaviour are handled.
6. Free-tier usage is sufficient for the selected polling schedule.

The provider's free tier is a constrained source for a hobby workflow, not a
guarantee of continuous high-frequency live odds. Do not silently substitute
another bookmaker or mix bookmakers when computing no-vig market probabilities.
Do not enable paid billing.
