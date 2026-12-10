"""Automatic discovery and ranking of upcoming football betting opportunities."""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from typing import Any

from server import mcp
from tools.recommendation import (
    _THE_ODDS_API_SPORTS_BY_LEAGUE_ID,
    predict_open_matchday_entry,
)
from tools.the_odds_api_provider import (
    get_the_odds_api_soccer_odds,
    get_the_odds_api_soccer_sports,
)
from tools.open_matchday_provider import fetch_open_matchday_scan
from tools.prediction_journal import record_scan_reports


def _rank_key(entry: dict[str, Any]) -> tuple[int, float, float]:
    """Rank by recommendation status, then EV and probability—not odds bands."""
    pick = entry.get("primary_pick") or {}
    status = {"VALUE_BET": 0, "LEAN": 1, "WATCHLIST": 2, "NO_BET": 3,
              "INSUFFICIENT_DATA": 4}.get(pick.get("status"), 5)
    try:
        ev = float(pick.get("conservative_expected_value", pick.get("expected_value")))
    except (TypeError, ValueError):
        ev = float("-inf")
    try:
        probability = float(pick.get("model_probability"))
    except (TypeError, ValueError):
        probability = float("-inf")
    return status, -ev, -probability


def _journal_source(source: str | None) -> str:
    return "sportradar" if "sportradar" in str(source or "").casefold() else "open-matchday"


async def _format_source_result(
    source_result: dict[str, Any], start: date, end: date, timezone_name: str,
) -> dict[str, Any]:
    """Build odds-aware reports from the selected results provider."""
    entries = source_result.get("fixtures") or []
    odds_by_sport_key: dict[str, dict[str, Any]] = {}

    # The sports catalogue is free. It refreshes quota headers before any
    # credit-consuming odds request and confirms active competition keys.
    catalogue = await get_the_odds_api_soccer_sports()
    active_sport_keys = {
        str(row.get("key"))
        for row in (catalogue.get("data") or [])
        if isinstance(row, dict) and row.get("key") and row.get("active") is not False
    } if catalogue.get("success") else set()

    for entry in entries:
        league = (entry.get("fixture") or {}).get("league") or {}
        try:
            league_id = int(league.get("id"))
        except (TypeError, ValueError):
            continue
        sport_key = _THE_ODDS_API_SPORTS_BY_LEAGUE_ID.get(league_id)
        if sport_key and sport_key in active_sport_keys and sport_key not in odds_by_sport_key:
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
        provider_response = odds_by_sport_key.get(sport_key) if sport_key else None
        prediction = await predict_open_matchday_entry(
            entry, odds_response=provider_response, record_to_journal=False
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
        model_inputs["opponent_adjustment_as_of"] = entry.get("opponent_strengths_as_of")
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
        })

    ranked = sorted(
        (entry for entry in reports if entry.get("primary_pick")),
        key=_rank_key,
    )
    source_name = str(source_result.get("source") or "Open-Matchday")
    journal = record_scan_reports(reports, data_source=_journal_source(source_name))
    quota_responses = [catalogue, *odds_by_sport_key.values()]
    quota_remaining = next(
        (response.get("quota", {}).get("remaining") for response in reversed(quota_responses)
         if response.get("quota", {}).get("remaining") is not None),
        None,
    )
    provider_requests = sum(bool(response.get("request_sent")) for response in odds_by_sport_key.values())
    provider_attempts = len(odds_by_sport_key)
    provider_credits = sum(
        int((response.get("quota") or {}).get("last_cost") or 0)
        for response in odds_by_sport_key.values()
    )
    quota_guarded = sum(bool(response.get("quota_guarded")) for response in odds_by_sport_key.values())
    priced = [entry for entry in reports if entry.get("odds_available")]
    is_sportradar = "sportradar" in source_name.casefold()
    warning = (
        "Experimental goals-based Poisson forecast using Sportradar results. StatZ xG/xGA is unavailable; "
        "injuries and confirmed lineups are not currently requested. VALUE_BET remains disabled."
        if is_sportradar else
        "Experimental goals-based Poisson forecast using the explicitly labelled temporary Open-Matchday "
        "fallback because SPORTRADAR_API_KEY is not configured. StatZ xG/xGA is unavailable; VALUE_BET remains disabled."
    )
    return {
        "success": True,
        "journal": journal,
        "status": "SCAN_COMPLETED" if reports else "NO_UPCOMING_FIXTURES",
        "data_source": source_name,
        "fallback_reason": source_result.get("fallback_reason"),
        "scan_window": {"from": start.isoformat(), "to": end.isoformat()},
        "timezone": timezone_name,
        "fixtures_found": source_result.get("fixtures_found_in_window", 0),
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
            "catalogue_checked": True,
            "catalogue_success": catalogue.get("success", False),
            "attempts": provider_attempts,
            "network_requests": provider_requests,
            "quota_guarded_requests": quota_guarded,
            "credits_reported": provider_credits,
            "quota_remaining": quota_remaining,
            "strategy": "free sports catalogue refresh; one h2h + totals request per active mapped league",
        },
        "model_validated": False,
        "data_limitations": source_result.get("data_limitations", []),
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
    """Find upcoming fixtures using Sportradar first, then an explicitly labelled temporary fallback.

    API-Football fixture, result, and statistics endpoints are not used by this
    scanner. API-Football remains a labelled fallback source for bookmaker odds only.
    """
    if not 1 <= days_ahead <= 7:
        return {"success": False, "error": "days_ahead must be between 1 and 7."}
    if not 1 <= max_fixtures <= 10:
        return {"success": False, "error": "max_fixtures must be between 1 and 10."}
    try:
        start = date.fromisoformat(scan_date) if scan_date else datetime.now(timezone.utc).date()
        end = start + timedelta(days=days_ahead - 1)
    except ValueError:
        return {"success": False, "error": "scan_date must use YYYY-MM-DD format."}

    source_result = await fetch_open_matchday_scan(
        league_id, start.isoformat(), end.isoformat(), max_fixtures
    )
    if not source_result.get("success"):
        return {
            "success": False,
            "stage": "fixture_discovery",
            "error": source_result.get("error", "The configured results source is unavailable."),
            "data_source": source_result.get("source"),
            "source_status": source_result.get("status"),
            "fallback_reason": source_result.get("fallback_reason"),
        }
    return await _format_source_result(source_result, start, end, timezone_name)
