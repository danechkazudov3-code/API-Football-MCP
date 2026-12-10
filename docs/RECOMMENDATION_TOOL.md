# Automatic match recommendation tool

The MCP tool `predict_match_bet(fixture_id)` provides a first end-to-end pre-match candidate-selection path.

## Current behavior

1. Calls `analyze_match` to load the fixture, recent form and experimental Poisson market probabilities.
2. Makes one pre-match `/odds` request for that fixture.
3. Requests The Odds API first for mapped competitions. If no usable matching event or market is available, API-Football odds may be used as an explicitly labelled fallback.
4. Finds the preferred bookmaker's decimal price where available for supported selections:
   - Match Winner: Home / Draw / Away
   - Goals Over/Under: Over 2.5 / Under 2.5
   - Both Teams Score: Yes / No
5. Prices each model candidate, calculates fair odds and point-estimate expected value, assigns a status, and selects a primary candidate.
6. Returns all candidates. A candidate is not hidden because it is not VALUE_BET.

## Status safety

The current Poisson baseline is experimental, uses only a small recent-form sample, and is not calibrated or backtested. Consequently, `model_validated=False` is always passed to the pricing layer. Positive point-estimate EV is not enough: a complete same-bookmaker market and strictly positive no-vig edge are required even for LEAN. Missing odds, an incomplete bookmaker market, or missing edge produces INSUFFICIENT_DATA. Non-positive edge produces NO_BET. This is intentional.

## Limitations / next work

- This is the pre-match workflow. The separate MCP tool `predict_live_match_bet(fixture_id)` uses current score, elapsed time, live shots, red cards and live market prices to estimate probabilities for the final result.
- Supported price extraction currently covers 1X2, Over/Under 2.5 and BTTS only.
- API-Football may return no odds for a fixture or plan/league combination. In that case candidates remain visible without fabricated prices.
- Best price means the highest price among bookmakers returned by the API for that request, not a guarantee that the user can access or place that price.
- The Poisson rates now use league goal baselines and home/away scoring and conceding splits when available. This is still an experimental approximation: opponent quality is represented through season attack/defence rates, home advantage is a starting factor rather than a calibrated league parameter, and out-of-sample calibration is still required.
- The tool currently spends one additional API request for odds per match analysis, subject to the API's cache and daily quota.

## Example invocation

Call `predict_match_bet(fixture_id=123456)` from the MCP client. The tool returns `primary_pick`, the complete `candidates` list, the best returned bookmaker price where available, and explicit model limitations.


## Candidate ranking

Odds profile bands (below 1.50, 1.50–2.50, above 2.50) are descriptive metadata only. They do not affect candidate ranking. The primary betting candidate is ranked by evidence status, EV and model probability. The separate `most_likely_outcome` field identifies the highest model probability, irrespective of odds or EV.


## Bookmaker-consistent pricing and timestamps

The pre-match pricing layer calculates no-vig probabilities only from a complete
market quoted by one bookmaker. It does not combine a home price from one book,
a draw price from another and an away price from a third to estimate market
probabilities.

For each complete supported market:
- raw implied probability is 1 / decimal odds;
- overround is the sum of the bookmaker's raw implied probabilities minus 1;
- no-vig probability is that selection's raw implied probability divided by
  the sum for all outcomes from the same bookmaker;
- edge is model probability minus that no-vig market probability;
- point-estimate EV remains model probability multiplied by the selected
  decimal price, minus 1 (for the supported markets without push settlement).

For each selection, the best eligible price is retained with its bookmaker identity. No-vig probabilities, overround and edge are calculated only from a complete market supplied by that same bookmaker. Incomplete markets do not receive a synthesized no-vig probability, and prices from different bookmakers are never combined.

Each quoted price retains:
- provider_updated_at: API-Football's fixture update timestamp for the odds feed;
- odds_observed_at: UTC time the upstream API response was received;
- odds_source and bookmaker.

The API response retrieval timestamp is retained with cached responses, so a
cache read does not masquerade as a fresh upstream observation. Neither
timestamp proves the bookmaker accepted a wager at that price.

The experimental model remains unvalidated. These pricing metrics do not
promote a candidate to VALUE_BET.


## Model v3 inputs

The forecast layer now uses the model's time-decayed, opponent-adjusted recent
form when available. Home-only and away-only recent samples are used when at
least three matches are present; otherwise the full recent sample is used.
For live prematch analysis, opponent strength is proxied by current season
standings. For historical walk-forward evaluation, opponent indices are
reconstructed exclusively from prior results and shrunk toward neutral.

These adjustments improve feature construction but do not constitute model
calibration or proof of betting profitability. The independent-Poisson
probabilities remain experimental and VALUE_BET remains disabled.


## Current bookmaker policy

The Odds API is the primary pre-match price source for mapped competitions. API-Football odds are used only as an explicitly labelled fallback when The Odds API cannot supply a matching usable event and market. No bookmaker receives a special priority. Each candidate retains its bookmaker identity and source. No-vig probabilities are calculated only from a complete market supplied by one bookmaker; prices from different bookmakers are never combined.

A candidate can be `LEAN` only when both point-estimate EV is non-negative and no-vig edge is strictly positive. `VALUE_BET` additionally requires validated model status, an uncertainty lower bound, positive conservative edge, and the configured conservative EV threshold.


## The Odds API as the primary pre-match price source

For mapped competitions, `predict_match_bet` now requests The Odds API first
using the EU region and the featured `h2h` (1X2) and `totals` markets. The
current mapping covers API-Football league IDs 39, 140, 135, 78, 61, 2 and 3.
The provider request normally costs two credits per analyzed match.

A provider event is accepted only when normalized home and away names match
exactly and kickoff is within 15 minutes of the API-Football fixture. Ambiguous,
unmatched or time-mismatched events are rejected. No fuzzy team-name matching
or reversed home/away matching is used.

For each bookmaker, no-vig probabilities are calculated only from that
bookmaker's complete market. The system uses the best available complete
market quote per selection; totals are limited to the model's supported 2.5
line. The Odds API does not currently provide the BTTS market through this
adapter, so BTTS prices remain unavailable from that source.

If the provider key, league coverage, event match or usable odds are missing,
the workflow falls back to API-Football odds and labels that fallback. Prices
from the two providers are never mixed in one recommendation. Provider event
ID, bookmaker identity, source, observation time and bookmaker update time are
retained.

The adapter and this integration do not validate the Poisson model. The model
remains experimental, and `VALUE_BET` remains disabled until chronological
out-of-sample calibration and validation are completed.


## Current-season fallback when API-Football is restricted

When API-Football cannot resolve a current-season fixture, `predict_match_by_names`
tries the Open-Matchday daily CSV snapshot for the Premier League, La Liga,
Serie A, Bundesliga and Ligue 1. It searches the requested date, or the next
seven days when no date is supplied, using exact normalized home/away names.
Ambiguous fixtures are returned as candidates and are never selected
automatically.

The forecast uses the Open-Matchday recent goals form and opponent-strength
adjustment. It does not claim xG, injuries, lineups, H2H or live data. The
Open-Matchday source is informational and non-commercial; attribution is
required. It is not a real-time feed.

The selected fixture is paired with The Odds API by exact normalized team
names and a calendar-date tolerance of one day. The Odds API event's kickoff
is then used for strict market extraction. The provider request is limited to
one EU h2h + totals request (normally two credits). No odds from API-Football
are mixed into this Open-Matchday recommendation.

If no provider event or usable market is available, model probabilities and
fair odds may still be shown, but the result is `INSUFFICIENT_DATA` for betting.
The user-facing `predict_match_by_names` fallback invokes this function with
`record_to_journal=True`, so its report (including quote-only candidates when
model data is insufficient) is appended to the prediction journal when the
journal backend is enabled. Direct/internal calls do not write unless they
explicitly pass `record_to_journal=True`.


## Automatic prediction journal

Successful manual pre-match forecasts with sufficient model data are appended
to the Neon-backed journal through `record_scan_reports`. Each call creates an
immutable snapshot and candidate rows; bookmaker observations are appended to
`prediction_odds_history`. Open-Matchday fallback forecasts are saved only
when invoked through the user-facing match-resolution tool. Internal startup
smoke tests do not write forecast records. Model validation remains false in
the stored snapshots until chronological out-of-sample validation is complete.


## Journal persistence state

The production Neon write/read self-test has passed in the isolated `journal_test_records`
table. User-requested, sufficiently supported pre-match forecasts are now
automatically appended to `prediction_snapshots`, `prediction_candidates`
and `prediction_odds_history`. Internal startup diagnostics do not write
forecast records. The first real user-requested forecast is still needed to
confirm this automatic write path end to end.

## Open-Matchday scanner odds coverage

When API-Football fixture discovery is unavailable, `scan_best_bets` builds
fallback fixture reports through the Open-Matchday + The Odds API pricing path.
It fetches one EU h2h + totals response per mapped competition and reuses that
response across fixtures in the competition, rather than spending two credits
per fixture. Unmatched or unpriced candidates remain visible as
`INSUFFICIENT_DATA`; `best_opportunity` is populated only when bookmaker odds
are available. Full fallback reports are saved to the prediction journal when
PostgreSQL is configured.


## Batch scan source hierarchy

The scan_best_bets batch tool uses the same fixture-source policy as the name-based forecast path: Sportradar Soccer API v4 when SPORTRADAR_API_KEY is configured, and the explicitly labelled Open-Matchday fallback only when the key is absent. A configured Sportradar failure is returned directly; API-Football is not used for current-season fixture discovery. The Odds API remains the primary bookmaker-odds source, with one request per mapped competition reused across its fixtures.
