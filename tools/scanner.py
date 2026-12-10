"""Automatic discovery and ranking of upcoming football betting opportunities."""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
import os
from typing import Any

from api_client import api_request

from server import mcp
from tools.recommendation import (
    _THE_ODDS_API_SPORTS_BY_LEAGUE_ID,
    predict_open_matchday_entry,
    _candidate_selection_key,
    _normalize_team_name,
    extract_best_prices,
)
from tools.prediction import evaluate_candidate, select_primary_candidate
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


def _parse_provider_datetime(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return parsed.replace(tzinfo=timezone.utc) if parsed.tzinfo is None else parsed.astimezone(timezone.utc)
    except ValueError:
        return None


async def _api_football_odds_fallback(
    entry: dict[str, Any],
    *,
    fixture_cache: dict[tuple[int, str, int], dict[str, Any]],
    odds_cache: dict[int, dict[str, Any]],
    usage: dict[str, Any],
) -> dict[str, Any]:
    """Resolve an API-Football fixture ID only to retrieve explicitly labelled odds.

    API-Football fixture metadata is used only for quote-ID resolution. No
    scores, results, standings, or statistics from this response enter the model.
    """
    allowed_bookmakers = {
        name.strip() for name in os.getenv("API_FOOTBALL_ALLOWED_BOOKMAKERS", "").split(",")
        if name.strip()
    }
    if not os.getenv("API_FOOTBALL_KEY"):
        return {"success": False, "status": "NOT_CONFIGURED", "error": "API-Football odds fallback key is not configured."}
    if not allowed_bookmakers:
        return {"success": False, "status": "BOOKMAKER_ALLOWLIST_REQUIRED", "error": "API-Football fallback is disabled until an approved bookmaker allowlist is configured."}

    fixture = entry.get("fixture") or {}
    league = fixture.get("league") or {}
    teams = fixture.get("teams") or {}
    home = (teams.get("home") or {}).get("name") or teams.get("home_name") or ""
    away = (teams.get("away") or {}).get("name") or teams.get("away_name") or ""
    kickoff = _parse_provider_datetime(fixture.get("date"))
    try:
        league_id = int(league.get("id"))
    except (TypeError, ValueError):
        league_id = None
    if league_id not in _THE_ODDS_API_SPORTS_BY_LEAGUE_ID or kickoff is None:
        return {"success": False, "status": "UNMAPPABLE_FIXTURE", "error": "Fixture league or kickoff cannot be mapped to an API-Football odds lookup."}

    season = kickoff.year if kickoff.month >= 7 else kickoff.year - 1
    cache_key = (league_id, kickoff.date().isoformat(), season)
    if cache_key not in fixture_cache:
        usage["mapping_requests"] += 1
        fixture_cache[cache_key] = await api_request(
            "/fixtures",
            {"date": kickoff.date().isoformat(), "league": league_id, "season": season},
        )
        remaining = fixture_cache[cache_key].get("rate_limit_remaining")
        if remaining is not None:
            usage["rate_limit_remaining"] = remaining
    mapped_response = fixture_cache[cache_key]
    if not mapped_response.get("success"):
        usage["mapping_errors"] += 1
        return {"success": False, "status": "MAPPING_PROVIDER_ERROR", "error": mapped_response.get("error", "API-Football fixture-ID mapping failed.")}

    matches = []
    for row in mapped_response.get("data") or []:
        api_fixture = row.get("fixture") or {}
        api_teams = row.get("teams") or {}
        api_home = (api_teams.get("home") or {}).get("name") or ""
        api_away = (api_teams.get("away") or {}).get("name") or ""
        if _normalize_team_name(api_home) != _normalize_team_name(home):
            continue
        if _normalize_team_name(api_away) != _normalize_team_name(away):
            continue
        api_kickoff = _parse_provider_datetime(api_fixture.get("date"))
        if api_kickoff is None or abs((api_kickoff - kickoff).total_seconds()) > 1800:
            continue
        api_id = api_fixture.get("id")
        if isinstance(api_id, int) or (isinstance(api_id, str) and api_id.isdigit()):
            matches.append((int(api_id), api_fixture.get("date")))

    if len(matches) != 1:
        usage["unmapped_fixtures"] += 1
        status = "AMBIGUOUS_FIXTURE_MAPPING" if len(matches) > 1 else "FIXTURE_MAPPING_NOT_FOUND"
        return {"success": False, "status": status, "error": "API-Football odds fallback requires exactly one exact team-and-kickoff fixture mapping."}

    api_fixture_id, api_kickoff = matches[0]
    usage["mapped_fixtures"] += 1
    if api_fixture_id not in odds_cache:
        remaining = usage.get("rate_limit_remaining")
        if remaining is not None and int(remaining) <= 0:
            return {"success": False, "status": "RATE_LIMITED", "error": "API-Football rate limit is exhausted; odds fallback skipped."}
        usage["odds_requests"] += 1
        odds_cache[api_fixture_id] = await api_request("/odds", {"fixture": api_fixture_id})
        remaining = odds_cache[api_fixture_id].get("rate_limit_remaining")
        if remaining is not None:
            usage["rate_limit_remaining"] = remaining
    odds_response = odds_cache[api_fixture_id]
    best_prices = extract_best_prices(odds_response, allowed_bookmakers=allowed_bookmakers)
    if not odds_response.get("success") or not best_prices:
        usage["odds_errors"] += 1
        return {
            "success": False,
            "status": "ODDS_UNAVAILABLE",
            "error": odds_response.get("error", "No odds from the configured API-Football bookmaker allowlist."),
            "api_fixture_id": api_fixture_id,
            "rate_limit_remaining": odds_response.get("rate_limit_remaining"),
        }
    return {
        "success": True,
        "status": "AVAILABLE",
        "source": "API-Football",
        "api_fixture_id": api_fixture_id,
        "api_fixture_kickoff": api_kickoff,
        "response": odds_response,
        "best_prices": best_prices,
        "allowed_bookmakers": sorted(allowed_bookmakers),
        "rate_limit_remaining": odds_response.get("rate_limit_remaining"),
    }


def _apply_api_football_fallback(
    prediction: dict[str, Any], fallback: dict[str, Any], primary_error: str | None,
) -> dict[str, Any]:
    """Apply one fallback provider only when The Odds API produced no usable quotes."""
    candidates = []
    for candidate in prediction.get("candidates") or []:
        updated = dict(candidate)
        quote = fallback.get("best_prices", {}).get(_candidate_selection_key(updated))
        if quote:
            updated.update(quote)
        candidates.append(evaluate_candidate(
            updated, model_validated=False, require_quote_freshness=True,
            max_quote_age_seconds=900,
        ))
    primary = select_primary_candidate(candidates)
    prediction["candidates"] = candidates
    prediction["primary_pick"] = primary
    prediction["status"] = primary.get("status", "INSUFFICIENT_DATA") if primary else "INSUFFICIENT_DATA"
    prediction["success"] = True
    prediction["odds_available"] = any(candidate.get("odds") for candidate in candidates)
    prediction["odds_source"] = "API-Football" if prediction["odds_available"] else None
    prediction["odds_retrieved_at"] = (fallback.get("response") or {}).get("retrieved_at")
    prediction["odds_error"] = None if prediction["odds_available"] else fallback.get("error")
    prediction["odds_fallback_used"] = bool(prediction["odds_available"])
    prediction["odds_fallback_status"] = "AVAILABLE" if prediction["odds_available"] else "ODDS_UNAVAILABLE"
    prediction["odds_fallback_reason"] = primary_error or "The Odds API returned no usable prices."
    prediction["odds_fallback_mapping"] = {
        "provider": "API-Football",
        "api_fixture_id": fallback.get("api_fixture_id"),
        "api_fixture_kickoff": fallback.get("api_fixture_kickoff"),
        "bookmaker_policy": "BEST_AVAILABLE_WITH_EXPLICIT_ALLOWLIST",
        "allowed_bookmakers": fallback.get("allowed_bookmakers", []),
    }
    forecast = prediction.get("forecast") or {}
    forecast["candidates"] = candidates
    if forecast.get("primary_forecast") and primary:
        forecast["primary_forecast"] = {
            **forecast["primary_forecast"], "status": primary.get("status", "INSUFFICIENT_DATA")
        }
    prediction["forecast"] = forecast
    return prediction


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
    api_fixture_cache: dict[tuple[int, str, int], dict[str, Any]] = {}
    api_odds_cache: dict[int, dict[str, Any]] = {}
    api_football_usage: dict[str, Any] = {
        "enabled": bool(os.getenv("API_FOOTBALL_KEY")),
        "bookmaker_allowlist_configured": bool(os.getenv("API_FOOTBALL_ALLOWED_BOOKMAKERS", "").strip()),
        "mapping_requests": 0, "odds_requests": 0, "mapped_fixtures": 0,
        "unmapped_fixtures": 0, "mapping_errors": 0, "odds_errors": 0,
        "rate_limit_remaining": None,
    }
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
        if not prediction.get("odds_available"):
            fallback = await _api_football_odds_fallback(
                entry, fixture_cache=api_fixture_cache,
                odds_cache=api_odds_cache, usage=api_football_usage,
            )
            if fallback.get("success"):
                primary_error = (provider_response or {}).get("error")
                prediction = _apply_api_football_fallback(prediction, fallback, primary_error)
            else:
                prediction["odds_fallback_used"] = False
                prediction["odds_fallback_status"] = fallback.get("status")
                prediction["odds_fallback_error"] = fallback.get("error")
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
    if not api_football_usage["enabled"]:
        api_football_usage["status"] = "NOT_CONFIGURED"
    elif not api_football_usage["bookmaker_allowlist_configured"]:
        api_football_usage["status"] = "BOOKMAKER_ALLOWLIST_REQUIRED"
    elif api_football_usage["odds_requests"] and not api_football_usage["odds_errors"]:
        api_football_usage["status"] = "AVAILABLE"
    elif api_football_usage["mapping_requests"]:
        api_football_usage["status"] = "PARTIAL_OR_UNAVAILABLE"
    else:
        api_football_usage["status"] = "NOT_NEEDED_PRIMARY_QUOTES_AVAILABLE"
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
            "api_football_fallback": api_football_usage,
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
