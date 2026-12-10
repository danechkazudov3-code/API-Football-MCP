"""Legacy API-Football fixture tools are disabled by the project source policy.

Use the Sportradar schedule and match-summary tools for approved results and
basic statistics. These wrappers remain registered to return a clear migration
message to clients that still call the old tool names.
"""
from __future__ import annotations

from typing import Any

from server import mcp


def _source_policy_error(tool_name: str, replacement_tools: list[str], detail: str | None = None) -> dict[str, Any]:
    return {
        "success": False,
        "status": "SOURCE_NOT_APPROVED",
        "source": "API-Football legacy fixture endpoint (disabled)",
        "tool": tool_name,
        "error": detail or (
            "API-Football is not an approved source for fixtures, results, or match statistics "
            "in MyAnalytics Football. No request was sent."
        ),
        "replacement_tools": replacement_tools,
    }


@mcp.tool()
async def get_fixtures(
    id: int | None = None, ids: str | None = None, live: str | None = None,
    date: str | None = None, league: int | None = None, season: int | None = None,
    team: int | None = None, last: int | None = None, next: int | None = None,
    from_date: str | None = None, to_date: str | None = None, round: str | None = None,
    status: str | None = None, venue: int | None = None, timezone: str | None = None,
) -> dict[str, Any]:
    """Deprecated. Use get_sportradar_daily_schedule or scan_best_bets."""
    return _source_policy_error("get_fixtures", ["get_sportradar_daily_schedule", "scan_best_bets"])


@mcp.tool()
async def get_rounds(
    league: int, season: int, current: str | None = None,
    dates: str | None = None, timezone: str | None = None,
) -> dict[str, Any]:
    """Deprecated. Competition rounds are not currently exposed by the approved feed."""
    return _source_policy_error(
        "get_rounds", ["get_sportradar_daily_schedule"],
        "API-Football rounds are disabled. The approved Sportradar integration does not currently expose an equivalent rounds tool.",
    )


@mcp.tool()
async def get_head_to_head(
    h2h: str, date: str | None = None, league: int | None = None,
    season: int | None = None, last: int | None = None, next: int | None = None,
    from_date: str | None = None, to_date: str | None = None,
    status: str | None = None, venue: int | None = None, timezone: str | None = None,
) -> dict[str, Any]:
    """Deprecated. H2H is unavailable from the currently configured approved workflow."""
    return _source_policy_error(
        "get_head_to_head", ["predict_match_by_names"],
        "API-Football H2H is disabled. No equivalent verified H2H feed is currently configured.",
    )


@mcp.tool()
async def get_fixture_statistics(
    fixture: int, team: int | None = None, type: str | None = None, half: str | None = None,
) -> dict[str, Any]:
    """Deprecated. Use get_sportradar_match_summary with a Sportradar event ID."""
    return _source_policy_error("get_fixture_statistics", ["get_sportradar_match_summary"])


@mcp.tool()
async def get_fixture_events(
    fixture: int, team: int | None = None, player: int | None = None, type: str | None = None,
) -> dict[str, Any]:
    """Deprecated. API-Football fixture events are not an approved project source."""
    return _source_policy_error(
        "get_fixture_events", ["get_sportradar_match_summary"],
        "API-Football fixture events are disabled. Sportradar event-level coverage must be checked separately.",
    )


@mcp.tool()
async def get_fixture_lineups(
    fixture: int, team: int | None = None, player: int | None = None, type: str | None = None,
) -> dict[str, Any]:
    """Deprecated. Confirmed lineups are not currently available through the approved workflow."""
    return _source_policy_error(
        "get_fixture_lineups", ["get_sportradar_match_summary"],
        "API-Football lineups are disabled. No verified replacement lineup feed is currently configured.",
    )


@mcp.tool()
async def get_fixture_player_stats(
    fixture: int, team: int | None = None,
) -> dict[str, Any]:
    """Deprecated. Player statistics are not currently available through the approved workflow."""
    return _source_policy_error(
        "get_fixture_player_stats", ["get_sportradar_match_summary"],
        "API-Football player statistics are disabled. Sportradar player-stat coverage is not yet validated.",
    )
