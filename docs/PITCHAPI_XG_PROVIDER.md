# Optional PitchAPI xG provider

**Status: implemented behind an environment variable; not yet live-validated and not used by production forecasts.**

## Why this provider exists

The Statz MCP tools currently documented for football do not expose a team xG/xGA history endpoint. Statz publishes xG tables on its website, but its terms prohibit scraping and exporting data. The project therefore must not scrape those pages.

PitchAPI documents a REST API for shot-level expected goals. Its free plan currently advertises 15,000 requests per day, access to all listed competitions, and the current plus previous season. The plan is positioned for side projects, research and evaluation; PitchAPI positions Pro for products, daily pipelines and commercial use. This integration is therefore manual/research-only: no scheduled polling or automated daily production pipeline is enabled. An API key is required. The provider terms permit broad API use but leave third-party underlying data rights with their respective owners; use remains subject to those rights.

Official references:

- [PitchAPI plans and limits](https://pitchapi.dev/docs/plans)
- [PitchAPI leagues and fixtures](https://pitchapi.dev/docs/leagues)
- [PitchAPI shots and xG](https://pitchapi.dev/docs/shots)
- [PitchAPI terms](https://pitchapi.dev/terms)
- [Statz terms](https://statz.ai/terms)

## Integration

The optional provider uses these documented endpoints:

1. `GET /v1/leagues` to resolve the exact competition and country code.
2. `GET /v1/leagues/{id}` to resolve the current season.
3. `GET /v1/leagues/{id}/matches?season=...&status=played` to obtain completed matches.
4. `GET /v1/matches/{id}/shots` to obtain shot-level expected goals.

Aggregation rules:

- Team xG is the sum of that team's shot-level `expected_goals`.
- Team xGA is the opponent's xG in those matches.
- npxG/npxGA exclude shots with `situation=Penalty`.
- Own goals are excluded from shot xG.
- Missing shot data is never replaced with zero or actual goals.
- A team form is marked `INSUFFICIENT_DATA` unless at least 80% of the requested sample is available, with a minimum of five matches.

Tools:

- `get_pitchapi_xg_provider_status` checks the API key and competition catalogue.
- `get_team_xg_form` returns recent xG/xGA, npxG/npxGA, sample sizes and data-quality metadata.

## Activation

Set `PITCHAPI_API_KEY` as a secret environment variable on the existing Render service. Do not put the key in GitHub, source files, logs or chat.

No new Render service, paid plan or database resource is created. The provider returns `DISABLED` until the key is present. By default it combines the current and previous season (both covered by the free tier) to build recent form; passing an explicit `season` restricts the query to that season. The tool is read-only, on-demand, and does not write prediction journal records or run as a daily pipeline.

## Validation gate

Before using this source in a forecast:

1. Configure a free API key.
2. Call `get_pitchapi_xg_provider_status` and confirm the expected competitions.
3. Call `get_team_xg_form` for known teams and inspect coverage, match IDs, xG and npxG.
4. Compare a sample against an independently verified source.
5. Backtest an xG-driven model on a later untouched season and compare it with the same-bookmaker no-vig market.

Until those checks pass, PitchAPI xG is an optional data retrieval tool only. The live model remains the existing uncalibrated Poisson baseline.
