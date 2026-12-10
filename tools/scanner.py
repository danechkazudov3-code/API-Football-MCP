"""Automatic discovery and ranking of upcoming football betting opportunities."""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from typing import Any

from server import mcp
from tools.recommendation import (
    _THE_ODDS_API_SPORTS_BY_LEAGUE_ID,
    predict_open_matchday_entry,
)
from tools.the_odds_api_provider import get_the_odds_api_soccer_odds
from tools.open_matchday_provider import fetch_open_matchday_scan
from tools.prediction_journal import record_scan_reports


def _rank_key(entry: dict[str, Any]) -> tuple[int, float, float]:
    """Rank by recommendation status, then EV and probability—not odds bands."""
    pick = entry.get("primary_pick") or {}
    status = {
        "VALUE_BET": 0,
        "LEAN": 1,
        "WATCHLIST": 2,
        "NO_BET": 3,
        "INSUFFICIENT_DATA": 4,
    }.get(pick.get("status"), 5)
    try:
        ev = float(pick.get("conservative_expected_value", pick.get("expected_value")))
    except (TypeError, ValueError):
        ev = float("-inf")
    try:
        probability = float(pick.get("model_probability"))
    except (TypeError, ValueError):
        probability = float("-inf")
    return status, -ev, -probability


async def _format_provider_scan_result(
    scan: dict[str, Any],
    start: date,
    end: date,
    timezone_name: str,
) -> dict[str, Any]:
    """Build reports from Sportradar or its explicitly labelled Open-Matchday fallback."""
    entries = scan.get("fixtures") or []
    source = str(scan.get("source") or "open-matchday")
    is_sportradar = "sportradar" in source.casefold()
    journal_source = "sportradar" if is_sportradar else "open-matchday"
    odds_by_sport_key: dict[str, dict[str, Any]] = {}

    # One The Odds API request per mapped competition; reuse it for every fixture
    # in that competition to avoid wasting the free monthly credit allowance.
    for entry in entries:
        league = (entry.get("fixture") or {}).get("league") or {}
        try:
            league_id = int(league.get("id"))
        except (TypeError, ValueError):
            continue
        sport_key = _THE_ODDS_API_SPORTS_BY_LEAGUE_ID.get(league_id)
        if sport_key and sport_key not in odds_by_sport_key:
            odds_by_sport_key[sport_key] = await get_the_odds_api_soccer_odds(
                sport_key, regions="eu", markets="h2h,totals"
            )

    reports: list[dict[str, Any]] = []
    for entry in entries:
        fixture = entry.get("fixture") or {}
        league = fixture.get("league") or {}
        try:
            league_id = int(league.get("id"))
        except (TypeError, ValueError):
            league_id = None
        sport_key = _THE_ODDS_API_SPORTS_BY_LEAGUE_ID.get(league_id)
        odds_response = odds_by_sport_key.get(sport_key) if sport_key else None

        prediction = await predict_open_matchday_entry(
            entry, odds_response=odds_response, record_to_journal=False
        )
        forecast = dict(prediction.get("forecast") or {})
        if forecast.get("primary_forecast"):
            forecast["primary_forecast"] = {
                **forecast["primary_forecast"],
                "status": (prediction.get("primary_pick") or {}).get(
                    "status", "INSUFFICIENT_DATA"
                ),
            }
        model_inputs = dict(
            (prediction.get("match_analysis") or {}).get("model_inputs") or {}
        )
        model_inputs["opponent_adjustment_as_of"] = entry.get(
            "opponent_strengths_as_of"
        )
        model_inputs["opponent_adjustment_available"] = bool(
            (model_inputs.get("home") or {}).get("opponent_adjustment_available")
            or (model_inputs.get("away") or {}).get("opponent_adjustment_available")
        )
        reports.append({
            **prediction,
            "fixture": fixture,
            "forecast": forecast,
            "forecast_candidates": prediction.get("candidates") or [],
            "success": prediction.get("success", False),
            "status": prediction.get("status", "INSUFFICIENT_DATA"),
            "odds_available": prediction.get("odds_available", False),
            "model_inputs": model_inputs,
            "data_source": journal_source,
            "source": source,
        })

    ranked = sorted(
        (entry for entry in reports if entry.get("primary_pick")),
        key=_rank_key,
    )
    journal = record_scan_reports(reports, data_source=journal_source)
    provider_requests = len(odds_by_sport_key)
    provider_credits = sum(
        int((response.get("quota") or {}).get("last_cost") or 0)
        for response in odds_by_sport_key.values()
    )
    priced = [entry for entry in reports if entry.get("odds_available")]
    fixtures_found = scan.get(
        "fixtures_found_in_window",
        scan.get("fixtures_found", len(entries)),
    )
    if not reports:
        status = "NO_UPCOMING_FIXTURES"
    elif is_sportradar:
        status = "SCAN_COMPLETED"
    else:
        status = "FALLBACK_SCAN_COMPLETED"

    if is_sportradar:
        warning = (
            "Experimental goals-based Poisson forecast. Sportradar coverage and "
            "statistics vary by competition and access package. Verified StatZ "
            "xG/xGA, injuries and confirmed lineups are unavailable; no xG is "
            "inferred from goals or shots. VALUE_BET remains disabled."
        )
    else:
        warning = (
            "Experimental goals-based Poisson forecast. Open-Matchday is a "
            "temporary daily snapshot, not a live feed; it does not supply xG, "
            "injuries or confirmed lineups. Odds are shown only for deterministically "
            "matched events. VALUE_BET remains disabled."
        )

    return {
        "success": True,
        "journal": journal,
        "status": status,
        "source": source,
        "data_source": journal_source,
        "fallback_reason": scan.get("fallback_reason"),
        "scan_window": {"from": start.isoformat(), "to": end.isoformat()},
        "timezone": timezone_name,
        "fixtures_found": fixtures_found,
        "fixtures_selected": len(reports),
        "fixtures_analyzed": len(reports),
        "fixtures_with_odds": len(priced),
        "ranked_opportunities": ranked,
        "all_matches": reports,
        "best_opportunity": next(
            (entry for entry in ranked if entry.get("odds_available")), None
        ),
        "odds_provider_usage": {
            "provider": "The Odds API",
            "requests": provider_requests,
            "credits_reported": provider_credits,
            "strategy": "one h2h + totals request per mapped league, reused across fixtures",
        },
        "model_validated": False,
        "data_limitations": scan.get("data_limitations", []),
        "warning": warning,
    }


@mcp.tool()
async def scan_best_bets(
    scan_date: str | None = None,
    days_ahead: int = 1,
    league_id: int | None = None,
    max_fixtures: int = 5,
    timezone_name: str = "UTC",
) -> dict[str, Any]:
    """Find upcoming fixtures using Sportradar first and a labelled fallback only if unconfigured.

    The scan never uses API-Football for current-season fixture discovery. Sportradar
    is primary when SPORTRADAR_API_KEY is configured; Open-Matchday is a temporary,
    explicitly labelled fallback only when that key is absent. A configured
    Sportradar feed failure is returned as an error without provider substitution.
    """
    if not 1 <= days_ahead <= 7:
        return {"success": False, "error": "days_ahead must be between 1 and 7."}
    if not 1 <= max_fixtures <= 10:
        return {"success": False, "error": "max_fixtures must be between 1 and 10."}
    try:
        start = (
            date.fromisoformat(scan_date)
            if scan_date
            else datetime.now(timezone.utc).date()
        )
        end = start + timedelta(days=days_ahead - 1)
    except ValueError:
        return {"success": False, "error": "scan_date must use YYYY-MM-DD format."}

    scan = await fetch_open_matchday_scan(
        league_id, start.isoformat(), end.isoformat(), max_fixtures
    )
    if not scan.get("success"):
        return {
            "success": False,
            "stage": "fixture_discovery",
            "status": scan.get("status", "FIXTURE_DISCOVERY_FAILED"),
            "source": scan.get("source"),
            "error": scan.get("error", "Could not retrieve fixtures from the configured source."),
            "retryable": scan.get("retryable", False),
            "data_limitations": scan.get("data_limitations", []),
        }

    return await _format_provider_scan_result(scan, start, end, timezone_name)
