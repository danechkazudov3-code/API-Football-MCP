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

Sportradar IDs use the `sr:sport_event:<id>` namespace and are not interchangeable with API-Football numeric fixture IDs. The forecast scan integration resolves fixtures from Sportradar Daily Schedules and builds recent form from each competitor's 30 most recent completed summaries. It preserves Sportradar event IDs and does not mix API-Football results/statistics into this path. When the key is absent, Open-Matchday is used as a temporary, explicitly labelled fallback. When the key is present but a Sportradar feed fails, the error is propagated; no fallback is attempted.

## Official documentation

- Soccer API basics: https://developer.sportradar.com/soccer/docs/soccer-ig-api-basics
- Daily Schedules: https://developer.sportradar.com/soccer/reference/soccer-daily-schedules
- Sport Event Summary: https://developer.sportradar.com/soccer/reference/soccer-sport-event-summary

## Forecast scan integration

The scan wrapper uses Sportradar when SPORTRADAR_API_KEY is configured. It loads Daily Schedules for the requested date range, then fetches each distinct participating team's Competitor Summaries once and builds the recent-form contract from completed results strictly before kickoff. Duplicate schedule rows are de-duplicated by exact Sportradar event ID, and each fixture applies its own kickoff cutoff. The Competitor Summaries feed documents the 30 most recent completed matches.

If the key is absent, Open-Matchday remains a temporary fallback and every affected forecast is labelled with fallback_reason=SPORTRADAR_API_KEY_NOT_CONFIGURED. If the key is configured but a Sportradar feed fails, the failure is propagated; the application does not silently switch to another provider.
