"""Read-only inspection of live bookmaker prices and quote-quality flags."""

from __future__ import annotations

from typing import Any

from api_client import api_request
from server import mcp
from tools.recommendation import (
    _THE_ODDS_API_SPORTS_BY_LEAGUE_ID,
    extract_the_odds_api_prices,
)
from tools.the_odds_api_provider import get_the_odds_api_soccer_odds


@mcp.tool()
async def inspect_fixture_odds_quality(fixture_id: int) -> dict[str, Any]:
    """Inspect live The Odds API prices for one API-Football fixture without journal writes.

    The request uses The Odds API EU region and h2h + totals markets. It normally
    costs two Odds API credits. The tool exposes every supported best quote,
    bookmaker comparison count, median, outlier flag, timestamps and quota.
    It never creates or updates prediction journal records.
    """
    if not isinstance(fixture_id, int) or isinstance(fixture_id, bool) or fixture_id <= 0:
        return {"success": False, "stage": "input", "error": "fixture_id must be a positive integer."}

    fixture_response = await api_request("/fixtures", {"id": fixture_id})
    if not fixture_response.get("success"):
        return {
            "success": False,
            "stage": "fixture_lookup",
            "error": fixture_response.get("error", "Could not retrieve fixture details."),
            "journal_recorded": False,
            "journal_write_performed": False,
        }

    rows = fixture_response.get("data") or []
    if not rows or not isinstance(rows[0], dict):
        return {
            "success": False,
            "stage": "fixture_lookup",
            "error": "Fixture was not found.",
            "fixture_id": fixture_id,
            "journal_recorded": False,
            "journal_write_performed": False,
        }

    fixture = rows[0]
    league = fixture.get("league") or {}
    try:
        league_id = int(league.get("id"))
    except (TypeError, ValueError):
        league_id = None
    sport_key = _THE_ODDS_API_SPORTS_BY_LEAGUE_ID.get(league_id)
    if not sport_key:
        return {
            "success": False,
            "stage": "league_mapping",
            "error": "This league has no configured The Odds API sport mapping.",
            "fixture": fixture,
            "journal_recorded": False,
            "journal_write_performed": False,
        }

    odds_response = await get_the_odds_api_soccer_odds(
        sport_key, regions="eu", markets="h2h,totals"
    )
    if not odds_response.get("success"):
        return {
            "success": False,
            "stage": "odds_provider",
            "error": odds_response.get("error", "The Odds API request failed."),
            "source": odds_response.get("source", "The Odds API"),
            "retrieved_at": odds_response.get("retrieved_at"),
            "quota": odds_response.get("quota"),
            "fixture": fixture,
            "journal_recorded": False,
            "journal_write_performed": False,
        }

    prices, provider_match = extract_the_odds_api_prices(odds_response, fixture)
    available_odds = [
        {"selection_key": key, **quote}
        for key, quote in sorted(prices.items())
    ]
    quality_counts: dict[str, int] = {}
    for quote in available_odds:
        quality = str(quote.get("quote_quality") or "UNCLASSIFIED")
        quality_counts[quality] = quality_counts.get(quality, 0) + 1

    teams = fixture.get("teams") or {}
    home = teams.get("home") or {}
    away = teams.get("away") or {}
    return {
        "success": True,
        "status": "ODDS_FOUND" if available_odds else provider_match.get("status", "NO_ODDS"),
        "fixture": {
            "id": fixture.get("id"),
            "date": fixture.get("date"),
            "league": league.get("name"),
            "league_id": league_id,
            "home_team": home.get("name"),
            "away_team": away.get("name"),
        },
        "source": odds_response.get("source", "The Odds API"),
        "sport_key": sport_key,
        "odds_retrieved_at": odds_response.get("retrieved_at"),
        "provider_match": provider_match,
        "odds_available": bool(available_odds),
        "available_odds": available_odds,
        "quote_quality_counts": quality_counts,
        "quota": odds_response.get("quota"),
        "journal_recorded": False,
        "journal_write_performed": False,
        "journal_write_status": {
            "skipped": True,
            "reason": "Read-only odds inspection; prediction journal is never called.",
        },
        "warning": (
            "Bookmaker prices are observations, not proof of value or profitability. "
            "POTENTIAL_OUTLIER is a review flag and does not hide the quote or change its odds."
        ),
    }
