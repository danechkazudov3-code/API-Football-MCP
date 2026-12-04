"""Automatic discovery and ranking of upcoming football betting opportunities."""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from typing import Any

from api_client import api_request
from server import mcp
from tools.recommendation import (
    _THE_ODDS_API_SPORTS_BY_LEAGUE_ID,
    _predict_match_bet,
    predict_open_matchday_entry,
)
from tools.the_odds_api_provider import get_the_odds_api_soccer_odds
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



async def _format_fallback_result(
    fallback: dict[str, Any], start: date, end: date, timezone_name: str,
    api_error: str | None,
) -> dict[str, Any]:
    """Build odds-aware fallback reports, reusing one provider request per league."""
    entries = fallback.get("fixtures") or []
    odds_by_sport_key: dict[str, dict[str, Any]] = {}

    # One request returns all upcoming events for a competition. Reuse it across
    # fixtures to protect the provider's limited free monthly credit allowance.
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

    fallback_reports = []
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
        fallback_reports.append({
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
        (entry for entry in fallback_reports if entry.get("primary_pick")),
        key=_rank_key,
    )
    journal = record_scan_reports(
        fallback_reports, data_source=fallback.get("source") or "open-matchday"
    )
    provider_requests = len(odds_by_sport_key)
    provider_credits = sum(
        int((response.get("quota") or {}).get("last_cost") or 0)
        for response in odds_by_sport_key.values()
    )
    priced = [entry for entry in fallback_reports if entry.get("odds_available")]
    return {
        "success": True,
        "journal": journal,
        "status": "FALLBACK_SCAN_COMPLETED" if fallback_reports else "NO_UPCOMING_FIXTURES",
        "data_source": fallback.get("source"),
        "scan_window": {"from": start.isoformat(), "to": end.isoformat()},
        "timezone": timezone_name,
        "fixtures_found": fallback.get("fixtures_found_in_window", 0),
        "fixtures_selected": len(fallback_reports),
        "fixtures_analyzed": len(fallback_reports),
        "fixtures_with_odds": len(priced),
        "ranked_opportunities": ranked,
        "all_matches": fallback_reports,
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
        "api_football_error": api_error,
        "data_limitations": fallback.get("data_limitations", []),
        "warning": (
            "Experimental goals-based Poisson forecast. Open-Matchday is a daily "
            "snapshot without xG, injuries or confirmed lineups. Odds are shown "
            "only for deterministically matched events; VALUE_BET remains disabled."
        ),
    }

@mcp.tool()
async def scan_best_bets(
    scan_date: str | None = None,
    days_ahead: int = 1,
    league_id: int | None = None,
    max_fixtures: int = 5,
    timezone_name: str = "UTC",
) -> dict[str, Any]:
    """Find upcoming fixtures, analyze a capped number, and rank their primary picks.

    Each analyzed fixture consumes multiple API requests. The default cap is five
    and the hard cap is ten to protect the free API quota. Missing prices are never
    invented; all available candidates remain visible in each match report.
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

    params: dict[str, Any] = {
        "from": start.isoformat(), "to": end.isoformat(), "timezone": timezone_name,
    }
    if league_id is not None:
        params["league"] = league_id
    fixtures_result = await api_request("/fixtures", params)
    if (
        not fixtures_result.get("success")
        or not fixtures_result.get("data")
        or not any(
            (item.get("fixture") or {}).get("status", {}).get("short") in {"NS", "TBD"}
            for item in (fixtures_result.get("data") or [])
        )
    ):
        fallback = await fetch_open_matchday_scan(
            league_id, start.isoformat(), end.isoformat(), max_fixtures
        )
        if not fallback.get("success"):
            return {
                "success": False, "stage": "fixture_discovery",
                "error": fixtures_result.get("error", "No API-Football fixtures."),
                "api_football_error": fixtures_result.get("error", "No API-Football fixtures."),
                "fallback_error": fallback.get("error"),
                "fallback_source": fallback.get("source", "open-matchday"),
                "rate_limit_remaining": fixtures_result.get("rate_limit_remaining"),
            }
        return await _format_fallback_result(
            fallback, start, end, timezone_name,
            fixtures_result.get("error", "API-Football returned no fixtures."),
        )
    remaining_quota = fixtures_result.get("rate_limit_remaining")
    if not fixtures_result.get("success"):
        return {
            "success": False, "stage": "fixture_discovery",
            "error": fixtures_result.get("error", "Could not retrieve fixtures."),
            "rate_limit_remaining": remaining_quota,
        }

    upcoming = [
        item for item in (fixtures_result.get("data") or [])
        if (item.get("fixture") or {}).get("status", {}).get("short") in {"NS", "TBD"}
    ]
    upcoming.sort(key=lambda item: (item.get("fixture") or {}).get("date") or "")
    selected = upcoming[:max_fixtures]
    reports: list[dict[str, Any]] = []

    # Sequential calls avoid a burst against the user's limited daily API quota.
    for item in selected:
        fixture = item.get("fixture") or {}
        fixture_id = fixture.get("id")
        if not fixture_id:
            continue
        result = await _predict_match_bet(int(fixture_id), record_to_journal=False)
        reports.append({
            "fixture": {
                "id": fixture_id, "date": fixture.get("date"),
                "league": item.get("league"), "teams": item.get("teams"),
            },
            "success": result.get("success", False),
            "status": result.get("status", "INSUFFICIENT_DATA"),
            "primary_pick": result.get("primary_pick"),
            "candidates": result.get("candidates", []),
            "model": result.get("model"),
            "model_validated": result.get("model_validated", False),
            "odds_source": result.get("odds_source"),
            "match_analysis": result.get("match_analysis"),
            "reason": result.get("reason") or result.get("error"),
            "odds_available": result.get("odds_available", False),
        })
        remaining = result.get("rate_limit_remaining")
        if isinstance(remaining, int):
            remaining_quota = remaining
        if isinstance(remaining, int) and remaining <= 2:
            break

    if any(not entry.get("success") for entry in reports):
        fallback = await fetch_open_matchday_scan(
            league_id, start.isoformat(), end.isoformat(), max_fixtures
        )
        if fallback.get("success") and fallback.get("fixtures"):
            return await _format_fallback_result(
                fallback, start, end, timezone_name,
                "API-Football fixture discovery worked, but one or more match analyses failed.",
            )

    ranked = sorted(
        (entry for entry in reports if entry.get("primary_pick")),
        key=_rank_key,
    )
    journal = record_scan_reports(reports, data_source="api-football")
    return {
        "success": True,
        "journal": journal,
        "status": "SCAN_COMPLETED" if reports else "NO_UPCOMING_FIXTURES",
        "scan_window": {"from": start.isoformat(), "to": end.isoformat()},
        "timezone": timezone_name,
        "fixtures_found": len(upcoming),
        "fixtures_selected": len(selected),
        "fixtures_analyzed": len(reports),
        "ranked_opportunities": ranked,
        "all_matches": reports,
        "best_opportunity": ranked[0] if ranked else None,
        "model_validated": False,
        "warning": (
            "Experimental model; ranking is not proof of positive long-term ROI. "
            "VALUE_BET remains disabled until out-of-sample validation."
        ),
        "rate_limit_remaining": remaining_quota,
    }
