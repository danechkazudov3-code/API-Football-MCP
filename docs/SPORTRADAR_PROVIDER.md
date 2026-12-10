# Sportradar Soccer v4 provider

Status: adapter implemented; production credentials and live coverage are not yet verified.

## Configuration

Set these Render environment variables when a Sportradar account/key is available:

- `SPORTRADAR_API_KEY` — required; sent only in the `x-api-key` header.
- `SPORTRADAR_ACCESS_LEVEL` — `trial` or `production`; defaults to `trial`.
- `SPORTRADAR_LANGUAGE` — language code; defaults to `en`.

The current Render service has no `SPORTRADAR_API_KEY`, so requests fail closed with `NOT_CONFIGURED`. No credentials are fabricated and no API call is attempted without a key.

## MCP tools

- `get_sportradar_daily_schedule(match_date)`: reads the daily soccer schedule and returns exact Sportradar event IDs, teams, competition, kickoff and status.
- `get_sportradar_match_summary(sport_event_id)`: reads the official match summary, result and basic team/player statistics.

Both tools retain the provider identity and retrieval timestamp. They do not query or alter bookmaker odds and do not write to the prediction journal.

## Integration boundary

Sportradar IDs use the `sr:sport_event:<id>` namespace and are not interchangeable with API-Football numeric fixture IDs. A verified event-mapping layer is required before replacing existing fixture/analyzer workflows. This adapter does not silently map IDs or fall back to another provider.

## Official documentation

- Soccer API basics: https://developer.sportradar.com/soccer/docs/soccer-ig-api-basics
- Daily Schedules: https://developer.sportradar.com/soccer/reference/soccer-daily-schedules
- Sport Event Summary: https://developer.sportradar.com/soccer/reference/soccer-sport-event-summary


## Forecast scan integration

The Open-Matchday scan wrapper now delegates to Sportradar when `SPORTRADAR_API_KEY` is present. It loads daily schedules for the requested date range, then fetches each distinct participating team's Competitor Summaries once and builds the existing recent-form contract from completed results before kickoff.

If the Sportradar key is configured but a feed fails, the error is propagated; the application does not silently switch to Open-Matchday and mix providers. If the key is absent, Open-Matchday remains a temporary, explicitly labelled fallback with `fallback_reason=SPORTRADAR_API_KEY_NOT_CONFIGURED`.

The current Render service has no `SPORTRADAR_API_KEY`; therefore the new primary path will not become live until a valid key is added in Render. No key or value is created by code.
