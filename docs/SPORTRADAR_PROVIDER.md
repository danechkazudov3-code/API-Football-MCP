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

The Open-Matchday scan wrapper delegates to Sportradar whenever `SPORTRADAR_API_KEY` is configured. It loads daily schedules for the requested date range, then fetches each distinct participating team's Competitor Summaries once and builds the recent-form contract from completed results before kickoff.

When the key is absent, Open-Matchday remains a temporary, explicitly labelled fallback with `fallback_reason=SPORTRADAR_API_KEY_NOT_CONFIGURED`. If a Sportradar key is configured but a feed fails, that failure is returned; the system does not silently mix providers.

The current Render service has no `SPORTRADAR_API_KEY`. The new primary scan path is therefore implemented but not yet live-verified in production.
