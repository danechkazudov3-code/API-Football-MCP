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
- `matchInfo.lastUpdate` is the source's update timestamp.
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
outcome must never be used to complete an incomplete current market.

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

## Quote quality gates (added after live verification)

The normalizer now returns:
- `quote_freshness.status`: `FRESH`, `STALE`, or `UNKNOWN`, based on
  `matchInfo.lastUpdate`;
- `quote_freshness.age_seconds` and the 900-second (15-minute) threshold;
- `market_completeness.one_x_two_full_time`, requiring all three exact
  FullTime outcome IDs;
- `market_completeness.totals_full_time`, requiring Over and Under at the
  same exact line and period.

A stale or unknown timestamp is not recommendation-eligible. An incomplete
market is not eligible for no-vig calculations. The live sample's 2026-11-30
update timestamp was stale relative to the 2026-12-04 verification date, and
its current 1X2 quote list contained only two of three outcomes. This is a
real observed limitation, not a missing value to fill from odds history.


The top-five-league snapshot collector accepts both observed current-odds row
shapes. When `name` is absent, it uses only the exact market dictionary
descriptor joined by outcome ID; it does not infer a label from the price row.
