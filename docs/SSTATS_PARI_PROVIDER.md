# SStats.net Pari feed: live schema verification

Status: **live read-only transport verified; quote normalization experimental**.

The provider is a third-party SStats.net feed exposing Pari.ru-labelled prices. It is
not an official PARI API. No prices from this feed are used by the production
recommendation engine or written to the prediction journal.

## Live verification

On 2026-12-04, a GitHub Actions read-only smoke check successfully called these
endpoints without an API key:

- `GET /pari/countries` — HTTP 200; envelope `{status, count, data, traceId}`.
- `GET /pari/odds/market-types` — HTTP 200; 71 market rows.
- `GET /pari/leagues?countryId=12&limit=100&offset=0` — HTTP 200; 49 Spanish leagues.
- `GET /pari/matches?leagueId=11922&live=false&includeOdds=true&limit=50&offset=0` — HTTP 200.
- `GET /pari/match/70395471` — HTTP 200.
- `GET /pari/odds/history/70395471` — HTTP 200.

The observed sample event was Espanyol–Celta in Spain's Primera Division 2026/27,
scheduled for 2026-12-14. The feed returned only two current 1X2 outcome prices
for that sample. The draw price appeared in historical odds data but was not
present in that event's current-odds list. Therefore the current 1X2 market was
incomplete and must not be used to calculate no-vig probabilities.

## Observed response structures

### Market dictionary

`/pari/odds/market-types` returns:

- top-level object with `status`, `count`, and `data`;
- `data` is a list of market descriptors;
- each market row has `id`, `name`, `description`, `hasParameter`,
  and `outcomes`;
- each outcome has `id`, `name`, `period`, and `parameter`.

The exact `outcomes[].id` is the join key for quote rows' `id`.

Observed FullTime 1X2 identifiers:
- `8250` = home (1)
- `8253` = away (2)
- `8256` = draw (X)

Observed FullTime total identifiers:
- Over 2.5 = `217`
- Under 2.5 = `292`

Do not infer missing prices from the dictionary. It describes outcomes, not
whether a current quote is available.

### Match list and detail

`/pari/matches` and `/pari/match/{eventId}` return a match envelope containing
`matchInfo` and `currentOdds`.

- `matchInfo.eventId` identifies the event.
- `matchInfo.startDate`, `status`, `homeTeam`, `awayTeam`, and
  `tournament` describe the fixture.
- `matchInfo.lastUpdate` is event-level metadata; it is not a per-quote refresh timestamp.
- `currentOdds` is a list of quote rows. The list endpoint was observed to
  return `{id, value}`; the detail endpoint may additionally return `name`.

The normalizer joins `currentOdds[].id` to the exact
`market-types.data[].outcomes[].id` and retains unmatched IDs. It does not
infer a market from text or fill absent outcomes.

### Odds history

`/pari/odds/history/{eventId}` returns a list of snapshots. Each snapshot
contains `createdAt`, `isLive`, `isSuspended`, and `odds`, where each odds
row has `id`, `name`, and `value`.

Historical prices must remain separate from current quotes. A historical
outcome must never be used to complete an incomplete current market. The
history feed is a change log: `createdAt` records when an outcome price last
changed, not a heartbeat confirming that the current quote remains available.


## Safety gates before production use

1. Match the SStats event to API-Football fixture using reliable team identity,
   competition, and kickoff-time checks. No name-only fuzzy auto-join.
2. Require fresh `lastUpdate` / `createdAt` and expose its timestamp.
3. Require a complete market for no-vig calculations (all 3 outcomes for 1X2;
   both sides for totals at the same line and period).
4. Reject suspended, stale, malformed, non-finite, or <=1.0 prices.
5. Keep the provider label explicit as `SStats.net Pari.ru feed (third-party; experimental)`.
6. Do not mix historical and current odds.
7. Do not enable production recommendation integration or journal writes until
   independent fixture-matching and market-completeness tests pass.

The live smoke workflow is read-only and does not create forecasts, journal
records, Neon resources, or paid infrastructure.

## Quote-history audit

The snapshot collector now requests odds history for each upcoming event and
joins the latest recorded change to each current quote by exact outcome ID.
It exposes:
- the time the current quote was observed by the collector;
- the last recorded price-change time and age per outcome;
- whether the history value matches the current quote value;
- whether the latest change snapshot marked the outcome suspended or blocked;
- market-level change-quality status for FullTime 1X2 and totals.

A recent price change is not proof of quote availability. An old price-change
timestamp is not proof that the quote is invalid; it only means the price has
not changed recently. The feed does not provide a confirmed per-quote heartbeat,
so the collector never labels a quote "fresh" based only on `matchInfo.lastUpdate`.
Markets with mismatched values, blocked/suspended outcomes, incomplete prices,
or unavailable history are flagged for inspection and are not promoted to
production recommendations.

The fast PR smoke workflow uses `--skip-history` to validate endpoint coverage
without issuing one history request per event. The scheduled collector includes
history and rate-limits requests to remain below SStats' documented per-IP limit.

## Current detail hydration

The scheduled collector first reads the match lists for all five target leagues,
then selects up to **40 globally nearest upcoming fixtures within 48 hours** by
kickoff time. It requests `GET /pari/match/{eventId}` for those events and
prefers the detail endpoint's current odds when valid prices are returned.
This avoids giving England fixtures priority merely because that league is
queried first.

Every fixture still retains its match-list prices if it is outside the detail
window, falls beyond the per-run cap, or the detail endpoint returns no prices.
The snapshot records `detail_hydration_status`, `quote_source_endpoint`,
`quotes_observed_at`, and the selected event IDs. Historical prices are only
used to audit the current quote values by exact outcome ID; they never fill
missing current outcomes.
