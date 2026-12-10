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

## Current-season fixture/form source hierarchy

The automatic name-based and batch forecast paths use Sportradar Soccer API v4
for current-season fixtures, results and recent form whenever
SPORTRADAR_API_KEY is configured. Open-Matchday is a temporary, explicitly
labelled fallback only when the Sportradar key is absent. If Sportradar is
configured but its feed fails, the error is propagated; the application does
not silently switch to another results provider.

The Odds API event is matched to the selected results-provider fixture using
exact normalized home/away names and kickoff date. Open-Matchday is an
informational/non-commercial daily snapshot and does not supply xG, injuries,
lineups or live data. Full scan reports are appended to the prediction journal
with the normalized source identity.


## Quota guard

Before the first credit-consuming odds request in each process, the adapter
refreshes quota headers through the free `/sports` catalogue endpoint. The
official provider documentation confirms that this endpoint does not consume
monthly usage credits. If the current balance cannot be verified, or is below
the estimated request cost, the odds request is blocked and returned as
unavailable rather than sent. The adapter tracks `x-requests-remaining`,
`x-requests-used` and `x-requests-last` from provider responses.

No static quota seed is shipped in configuration. The last Render diagnostic
available in logs (2026-12-04 19:11 UTC) was a historical observation of 489
remaining / 11 used; the live balance must be refreshed from the free catalogue
before the next odds request.


## API-Football odds-only fallback

The automatic scanner may use API-Football only after The Odds API has no
usable quotes for a fixture. It resolves the API-Football numeric fixture ID
using exact normalized home/away names and kickoff time (maximum 30-minute
difference); ambiguous or missing mappings fail closed. Fixture metadata is
used only to resolve the odds endpoint ID, never as model results/statistics.

The fallback is disabled unless both `API_FOOTBALL_KEY` and an explicit
`API_FOOTBALL_ALLOWED_BOOKMAKERS` comma-separated allowlist are configured.
Each returned quote retains bookmaker, source, observed time, provider update
time, and original decimal price. The scanner does not combine fallback quotes
with The Odds API quotes: API-Football is used only when the primary provider
returns no usable prices for that fixture.
