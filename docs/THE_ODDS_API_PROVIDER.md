# The Odds API provider

Status: live key verified; read-only odds integration exercised against the production provider on 2026-12-04.

## Provider and free-tier operation

The Odds API is the primary bookmaker-odds source. The Render service has
THE_ODDS_API_KEY configured. A production smoke test on 2026-12-04 succeeded
using the EU region and returned:

- 40 soccer competitions in the provider catalogue;
- 20 upcoming EPL events;
- 24 bookmakers;
- 410 complete 1X2 markets;
- 276 totals markets, including 195 complete Over/Under 2.5 lines.

The observed free-tier quota at that smoke test was 489 credits remaining after
11 credits used. These are historical test observations, not a guarantee of
current event coverage or remaining quota.

The sports catalogue endpoint does not consume monthly odds credits. A normal
request for h2h and totals in one region costs two credits. The free tier does
not include historical odds snapshots. The system must not enable paid billing
or create paid resources.

Official references:
- https://the-odds-api.com/
- https://the-odds-api.com/liveapi/guides/v4/

## Configuration

Render environment variable: THE_ODDS_API_KEY. The key is sent only in the
x-api-key header. It is not returned in tool output or logged by this adapter.

## MCP tools

- get_the_odds_api_soccer_sports(include_inactive=False): lists supported
  soccer competition keys. The catalogue request does not consume quota.
- get_the_odds_api_soccer_odds(sport_key, regions="eu", markets="h2h,totals"):
  fetches upcoming/live featured markets.
- get_the_odds_api_soccer_event_odds(sport_key, event_id, regions="eu", markets=...):
  fetches event-specific soccer markets such as BTTS, double chance, team totals,
  alternate totals and handicap lines after an exact fixture match. Use exact soccer_*
  keys from the catalogue. The response preserves event IDs, team names,
  kickoff, bookmaker keys, market outcomes, prices, and provider update times.
  Quota counters are returned when present.

## Recommendation integration

The pre-match workflow calls The Odds API first for mapped competitions
(API-Football league IDs 39, 140, 135, 78, 61, 2 and 3). It requests EU-region
h2h and totals markets, then accepts an event only when normalized home/away
team names match exactly and kickoff is within 15 minutes of the fixture.
Ambiguous or unmatched events are rejected.

The pricing layer extracts 1X2 and Over/Under 2.5. A no-vig probability is
calculated only from a complete market supplied by one bookmaker. The best
available price for each selection is retained with its bookmaker identity;
prices from different bookmakers are never combined to synthesize a no-vig
market.

If The Odds API is unavailable, the league is unsupported, no exact event
matches, or no usable market is returned, API-Football odds may be used as an
explicitly labelled fallback. Fallback prices are not presented as The Odds API prices.

A successful production smoke test on 2026-12-04 also matched three provider
events to the Open-Matchday daily EPL fixture snapshot. One experimental
forecast smoke test successfully attached The Odds API prices to a matched
fixture. That test did not create a prediction-journal entry.

## Safety and limitations

- The adapter is read-only and does not place bets.
- Live bookmaker availability, suspended markets, and timestamps must be
  checked on each request; historical smoke-test coverage is not a live quote.
- Open-Matchday is a daily fixture/form snapshot, not a live match-data feed.
- The Odds API free tier is constrained and is not a guarantee of continuous
  high-frequency polling.
- Do not silently substitute another bookmaker or mix bookmakers when
  computing no-vig probabilities.
- The model remains experimental. VALUE_BET stays disabled until
  chronological out-of-sample calibration and validation pass.

## Current-season fixture/form fallback

When API-Football cannot provide current-season fixtures, the recommendation
workflow can use the existing Open-Matchday daily snapshot for five major
European leagues. It uses exact normalized team names and a date filter to
resolve the fixture, then matches it to a The Odds API event by exact teams
and calendar date within one day. The Odds API event kickoff is then used for
strict 15-minute matching before market extraction.

Open-Matchday is informational/non-commercial, refreshed daily, and does not
supply xG, injuries, lineups, or live data. This fallback does not write
prediction-journal records unless explicitly requested by a caller, and it
remains experimental.


## Quota guard

Credit-consuming odds endpoints are blocked when the most recently observed
remaining balance is below the request cost (number of requested markets times
number of regions). The free `/sports` catalogue endpoint is still available
and refreshes the latest quota headers without spending monthly odds credits.
The service starts with `THE_ODDS_API_CREDITS_REMAINING=0` as a conservative fail-closed seed because the current balance is unknown. The last verified diagnostic (2026-12-04) reported 489 remaining / 11 used; that is historical, not a current balance. A fresh free catalogue response supersedes the seed for the running process.
