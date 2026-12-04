"""Automatic pre-match candidate selection using model probabilities and best prices."""

from __future__ import annotations

import math
import re
import unicodedata
from datetime import datetime, timezone
from typing import Any

from api_client import api_request
from server import mcp
from tools.analyzer import analyze_match
from tools.prediction import evaluate_candidate, select_primary_candidate
from tools.the_odds_api_provider import get_the_odds_api_soccer_odds


_MARKET_OUTCOMES = {
    "1x2": {"home_win", "draw", "away_win"},
    "total_goals_2_5": {"over_2_5", "under_2_5"},
    "btts": {"btts_yes", "btts_no"},
}


def _normalize_bookmaker_name(value: str) -> str:
    return "".join(ch for ch in str(value).casefold() if ch.isalnum())


def _market_key(bet_name: str, value: str) -> str | None:
    name = (bet_name or "").strip().lower()
    selection = (value or "").strip().lower()

    if "match winner" in name or name in {"1x2", "match result"}:
        return {"home": "home_win", "draw": "draw", "away": "away_win"}.get(selection)
    if "over/under" in name or "goals over" in name or "total goals" in name:
        if selection in {"over 2.5", "over 2,5"}:
            return "over_2_5"
        if selection in {"under 2.5", "under 2,5"}:
            return "under_2_5"
    if "both teams score" in name or "both teams to score" in name or name == "btts":
        return {"yes": "btts_yes", "no": "btts_no"}.get(selection)
    return None


def _market_group(selection_key: str) -> str | None:
    for group, outcomes in _MARKET_OUTCOMES.items():
        if selection_key in outcomes:
            return group
    return None


def extract_best_prices(
    odds_response: dict[str, Any],
    *,
    allowed_bookmakers: set[str] | None = None,
    preferred_bookmaker: str = "PARI",
) -> dict[str, dict[str, Any]]:
    """Prefer the configured bookmaker; explicitly label other-book fallback prices.

    An optional allowlist can restrict providers, using exact normalized names.
    PARI is preferred by default. If it has no quote for a selection, the best
    available non-PARI quote is returned with an explicit fallback marker.
    No-vig probabilities are never synthesized across bookmakers.
    """
    best: dict[str, dict[str, Any]] = {}
    if not odds_response.get("success"):
        return best

    allowed_names = (
        {_normalize_bookmaker_name(name) for name in allowed_bookmakers}
        if allowed_bookmakers is not None else None
    )
    preferred_name = _normalize_bookmaker_name(preferred_bookmaker)
    observed_at = odds_response.get("retrieved_at")
    for fixture in odds_response.get("data") or []:
        provider_updated_at = fixture.get("update")
        for bookmaker in fixture.get("bookmakers") or []:
            book_name = bookmaker.get("name", "Unknown")
            if allowed_names is not None and _normalize_bookmaker_name(book_name) not in allowed_names:
                continue
            markets: dict[str, dict[str, float]] = {}

            for bet in bookmaker.get("bets") or []:
                bet_name = bet.get("name", "")
                for value in bet.get("values") or []:
                    key = _market_key(bet_name, str(value.get("value", "")))
                    if not key:
                        continue
                    try:
                        price = float(value.get("odd"))
                    except (TypeError, ValueError):
                        continue
                    if price <= 1.0:
                        continue
                    group = _market_group(key)
                    if group:
                        markets.setdefault(group, {})[key] = price

            for group, selections in markets.items():
                required = _MARKET_OUTCOMES[group]
                complete = required.issubset(selections)
                implied = {key: 1.0 / selections[key] for key in required if key in selections}
                overround = sum(implied.values()) if complete else None
                if complete and (overround is None or overround <= 0):
                    complete = False
                    overround = None

                for key, price in selections.items():
                    is_preferred = bool(preferred_name) and (
                        _normalize_bookmaker_name(book_name) == preferred_name
                    )
                    quote = {
                        "odds": price,
                        "bookmaker": book_name,
                        "preferred_bookmaker": preferred_bookmaker,
                        "bookmaker_policy": "PREFERRED" if is_preferred else "NON_PREFERRED_FALLBACK",
                        "bookmaker_fallback": not is_preferred,
                        "bookmaker_fallback_reason": (
                            None if is_preferred else
                            f"{preferred_bookmaker} quote unavailable for this selection"
                        ),
                        "implied_probability": round(1.0 / price, 6),
                        "no_vig_probability": (
                            round(implied[key] / overround, 6)
                            if complete and overround is not None else None
                        ),
                        "overround": round(overround - 1.0, 6) if complete and overround is not None else None,
                        "market_complete": complete,
                        "provider_updated_at": provider_updated_at,
                        "odds_observed_at": observed_at,
                        "odds_source": "API-Football",
                    }
                    current = best.get(key)
                    if (
                        current is None
                        or (current.get("bookmaker_fallback") and not quote["bookmaker_fallback"])
                        or (
                            current.get("bookmaker_fallback") == quote["bookmaker_fallback"]
                            and price > current["odds"]
                        )
                    ):
                        best[key] = quote
    return best


_THE_ODDS_API_SPORTS_BY_LEAGUE_ID = {
    39: "soccer_epl",
    140: "soccer_spain_la_liga",
    135: "soccer_italy_serie_a",
    78: "soccer_germany_bundesliga",
    61: "soccer_france_ligue_one",
    2: "soccer_uefa_champs_league",
    3: "soccer_uefa_europa_league",
}
_TEAM_NAME_RE = re.compile(r"[^a-z0-9]+")


def _normalize_team_name(value: Any) -> str:
    folded = unicodedata.normalize("NFKD", str(value or "").casefold())
    ascii_text = "".join(ch for ch in folded if not unicodedata.combining(ch))
    return _TEAM_NAME_RE.sub("", ascii_text)


def _parse_utc_timestamp(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def match_odds_api_event_to_fixture(
    event: dict[str, Any],
    fixture: dict[str, Any],
    *,
    kickoff_tolerance_minutes: int = 15,
) -> dict[str, Any]:
    """Match only exact normalized home/away names and a close kickoff time."""
    teams = fixture.get("teams") or {}
    home = teams.get("home") or {}
    away = teams.get("away") or {}
    event_home = _normalize_team_name(event.get("home_team"))
    event_away = _normalize_team_name(event.get("away_team"))
    fixture_home = _normalize_team_name(home.get("name"))
    fixture_away = _normalize_team_name(away.get("name"))
    if not all((event_home, event_away, fixture_home, fixture_away)):
        return {"status": "INVALID_FIXTURE", "reason": "Home/away team names are missing."}
    if event_home != fixture_home or event_away != fixture_away:
        return {"status": "NOT_FOUND", "reason": "Exact normalized home/away team names do not match."}

    event_time = _parse_utc_timestamp(event.get("commence_time"))
    fixture_time = _parse_utc_timestamp(fixture.get("date"))
    if event_time is None or fixture_time is None:
        return {"status": "INVALID_FIXTURE", "reason": "A valid kickoff timestamp is missing."}
    delta = abs((event_time - fixture_time).total_seconds())
    if delta > kickoff_tolerance_minutes * 60:
        return {
            "status": "TIME_MISMATCH",
            "reason": "Team names match, but kickoff differs beyond the configured tolerance.",
            "time_delta_seconds": int(delta),
        }
    return {
        "status": "MATCHED",
        "event_id": event.get("id"),
        "fixture_id": fixture.get("id"),
        "time_delta_seconds": int(delta),
        "matching_policy": "exact_normalized_home_away_and_kickoff_within_15_minutes",
    }


def extract_the_odds_api_prices(
    odds_response: dict[str, Any],
    fixture: dict[str, Any],
) -> tuple[dict[str, dict[str, Any]], dict[str, Any]]:
    """Extract 1X2 and Over/Under 2.5 from one deterministically matched event.

    No-vig probabilities are computed within each complete bookmaker market.
    The best complete quote is preferred; incomplete quotes are exposed only
    when no complete market exists for that selection.
    """
    if not odds_response.get("success"):
        return {}, {"status": "PROVIDER_ERROR", "reason": odds_response.get("error")}
    events = odds_response.get("data") or []
    matches = [
        (event, match_odds_api_event_to_fixture(event, fixture))
        for event in events if isinstance(event, dict)
    ]
    matched = [(event, result) for event, result in matches if result.get("status") == "MATCHED"]
    if len(matched) > 1:
        return {}, {"status": "AMBIGUOUS", "reason": "More than one provider event matched the fixture."}
    if not matched:
        time_mismatches = [result for _, result in matches if result.get("status") == "TIME_MISMATCH"]
        if time_mismatches:
            return {}, {"status": "TIME_MISMATCH", "reason": time_mismatches[0].get("reason")}
        return {}, {"status": "NOT_FOUND", "reason": "No provider event matched teams and kickoff."}

    event, match_info = matched[0]
    teams = fixture.get("teams") or {}
    home_name = _normalize_team_name((teams.get("home") or {}).get("name"))
    away_name = _normalize_team_name((teams.get("away") or {}).get("name"))
    best_complete: dict[str, dict[str, Any]] = {}
    best_incomplete: dict[str, dict[str, Any]] = {}
    observed_at = odds_response.get("retrieved_at")

    for bookmaker in event.get("bookmakers") or []:
        if not isinstance(bookmaker, dict):
            continue
        bookmaker_name = bookmaker.get("title") or bookmaker.get("key") or "Unknown"
        bookmaker_key = bookmaker.get("key")
        for market in bookmaker.get("markets") or []:
            if not isinstance(market, dict):
                continue
            market_key = market.get("key")
            selections: dict[str, float] = {}
            if market_key == "h2h":
                group = "1x2"
                for outcome in market.get("outcomes") or []:
                    if not isinstance(outcome, dict):
                        continue
                    name = _normalize_team_name(outcome.get("name"))
                    selection_key = (
                        "home_win" if name == home_name else
                        "away_win" if name == away_name else
                        "draw" if str(outcome.get("name", "")).strip().casefold() == "draw" else None
                    )
                    try:
                        price = float(outcome.get("price"))
                    except (TypeError, ValueError):
                        continue
                    if selection_key and math.isfinite(price) and price > 1.0:
                        selections[selection_key] = price
            elif market_key == "totals":
                group = "total_goals_2_5"
                for outcome in market.get("outcomes") or []:
                    if not isinstance(outcome, dict):
                        continue
                    try:
                        point = float(outcome.get("point"))
                        price = float(outcome.get("price"))
                    except (TypeError, ValueError):
                        continue
                    if abs(point - 2.5) > 1e-9 or not math.isfinite(price) or price <= 1.0:
                        continue
                    name = str(outcome.get("name", "")).strip().casefold()
                    selection_key = {"over": "over_2_5", "under": "under_2_5"}.get(name)
                    if selection_key:
                        selections[selection_key] = price
            else:
                continue

            if not selections:
                continue
            required = _MARKET_OUTCOMES[group]
            complete = required.issubset(selections)
            implied = {key: 1.0 / price for key, price in selections.items()}
            overround = sum(implied.values()) if complete else None
            if complete and (overround is None or not math.isfinite(overround) or overround <= 0):
                complete = False
                overround = None

            labels = {
                "home_win": "Home win", "draw": "Draw", "away_win": "Away win",
                "over_2_5": "Over 2.5", "under_2_5": "Under 2.5",
            }
            provider_updated_at = market.get("last_update") or bookmaker.get("last_update")
            for selection_key, price in selections.items():
                quote = {
                    "market": "1X2" if group == "1x2" else "Total goals 2.5",
                    "selection": labels[selection_key],
                    "odds": price,
                    "bookmaker": bookmaker_name,
                    "bookmaker_key": bookmaker_key,
                    "preferred_bookmaker": None,
                    "bookmaker_policy": "BEST_AVAILABLE",
                    "bookmaker_fallback": False,
                    "bookmaker_fallback_reason": None,
                    "implied_probability": round(1.0 / price, 6),
                    "no_vig_probability": (
                        round(implied[selection_key] / overround, 6)
                        if complete and overround is not None else None
                    ),
                    "overround": round(overround - 1.0, 6) if complete and overround is not None else None,
                    "market_complete": complete,
                    "provider_updated_at": provider_updated_at,
                    "odds_observed_at": observed_at,
                    "odds_source": "The Odds API",
                    "provider_event_id": event.get("id"),
                    "sport_key": event.get("sport_key"),
                }
                destination = best_complete if complete else best_incomplete
                current = destination.get(selection_key)
                if current is None or price > current["odds"]:
                    destination[selection_key] = quote

    best = dict(best_incomplete)
    best.update(best_complete)
    return best, {
        "status": "MATCHED",
        "event_id": event.get("id"),
        "fixture_id": fixture.get("id"),
        "time_delta_seconds": match_info.get("time_delta_seconds"),
        "bookmakers_with_odds": len(event.get("bookmakers") or []),
    }


async def _load_fixture_odds(analysis: dict[str, Any]) -> dict[str, Any]:
    """Use The Odds API first for mapped leagues; fall back explicitly to API-Football."""
    fixture = analysis.get("fixture") or {}
    league = fixture.get("league") or {}
    try:
        league_id = int(league.get("id"))
    except (TypeError, ValueError):
        league_id = None
    sport_key = _THE_ODDS_API_SPORTS_BY_LEAGUE_ID.get(league_id)
    provider_error = None
    provider_match = {"status": "NOT_REQUESTED", "reason": "League is not mapped to The Odds API."}
    provider_quota = None

    if sport_key:
        provider_response = await get_the_odds_api_soccer_odds(
            sport_key, regions="eu", markets="h2h,totals"
        )
        provider_quota = provider_response.get("quota")
        if provider_response.get("success"):
            prices, provider_match = extract_the_odds_api_prices(provider_response, fixture)
            if prices:
                return {
                    "best_prices": prices,
                    "response": provider_response,
                    "source": "The Odds API (EU; best complete bookmaker market)",
                    "fallback_reason": None,
                    "provider_match": provider_match,
                    "provider_quota": provider_quota,
                    "rate_limit_remaining": analysis.get("rate_limit_remaining"),
                }
            provider_error = provider_match.get("reason", "No usable odds for the matched event.")
        else:
            provider_error = provider_response.get("error", "The Odds API request failed.")
            provider_match = {"status": "PROVIDER_ERROR", "reason": provider_error}

    fallback_response = await api_request("/odds", {"fixture": fixture.get("id")})
    fallback_prices = extract_best_prices(fallback_response)
    fallback_used = bool(sport_key)
    return {
        "best_prices": fallback_prices,
        "response": fallback_response,
        "source": (
            "API-Football fallback (PARI preferred; non-PARI quotes explicitly marked)"
            if fallback_used else
            "API-Football (PARI preferred; non-PARI quotes explicitly marked)"
        ),
        "fallback_reason": provider_error,
        "provider_match": provider_match,
        "provider_quota": provider_quota,
        "rate_limit_remaining": fallback_response.get("rate_limit_remaining"),
    }


@mcp.tool()
async def predict_match_bet(fixture_id: int) -> dict[str, Any]:
    """Generate a primary pre-match pick and keep all supported candidates visible."""
    analysis = await analyze_match(fixture_id)
    if not analysis.get("success"):
        return {
            "success": False,
            "stage": "match_analysis",
            "error": analysis.get("error", "Match analysis failed."),
        }

    forecast = analysis.get("forecast") or {}

    # Fetch prices independently of model-data sufficiency so quotes remain visible.
    odds_result = await _load_fixture_odds(analysis)
    prices_response = odds_result["response"]
    best_prices = odds_result["best_prices"]
    available_odds = [
        {"selection_key": key, **quote}
        for key, quote in sorted(best_prices.items())
    ]
    odds_source = odds_result["source"]
    odds_fallback_reason = odds_result.get("fallback_reason")

    if not forecast.get("available"):
        return {
            "success": True,
            "status": "INSUFFICIENT_DATA",
            "fixture": analysis.get("fixture"),
            "analysis_status": analysis.get("analysis_status"),
            "match_analysis": {
                "recent_form": analysis.get("recent_form"),
                "head_to_head": analysis.get("head_to_head"),
                "injuries": analysis.get("injuries"),
                "season_statistics": analysis.get("season_statistics"),
                "data_limitations": analysis.get("data_limitations"),
            },
            "primary_pick": None,
            "candidates": [],
            "odds_source": odds_source,
            "odds_available": bool(best_prices),
            "odds_retrieved_at": prices_response.get("retrieved_at"),
            "available_odds": available_odds,
            "odds_error": prices_response.get("error") if not prices_response.get("success") else None,
            "odds_fallback_reason": odds_fallback_reason,
            "odds_provider_match": odds_result.get("provider_match"),
            "odds_provider_quota": odds_result.get("provider_quota"),
            "reason": forecast.get("reason", "Not enough recent-form data."),
        }

    candidates = []

    for item in forecast.get("candidates") or []:
        candidate = dict(item)
        market_key = next(
            (key for key, label in {
                "home_win": "Home win", "draw": "Draw", "away_win": "Away win",
                "over_2_5": "Over 2.5", "under_2_5": "Under 2.5",
                "btts_yes": "Yes", "btts_no": "No",
            }.items() if label == candidate.get("selection") and (
                (key in {"home_win", "draw", "away_win"} and candidate.get("market") == "1X2")
                or (key in {"over_2_5", "under_2_5"} and candidate.get("market") == "Total goals 2.5")
                or (key in {"btts_yes", "btts_no"} and candidate.get("market") == "Both teams to score")
            )),
            None,
        )
        price = best_prices.get(market_key) if market_key else None
        if price:
            candidate.update(price)
        candidate = evaluate_candidate(candidate, model_validated=False)
        candidates.append(candidate)

    primary = select_primary_candidate(candidates)
    most_likely = max(
        (item for item in candidates if 0.0 < float(item.get("model_probability") or 0.0) < 1.0),
        key=lambda item: float(item["model_probability"]),
        default=None,
    )
    return {
        "success": True,
        "status": primary.get("status") if primary else "INSUFFICIENT_DATA",
        "fixture": analysis.get("fixture"),
        "analysis_status": analysis.get("analysis_status"),
        "match_analysis": {
            "recent_form": analysis.get("recent_form"),
            "head_to_head": analysis.get("head_to_head"),
            "injuries": analysis.get("injuries"),
            "season_statistics": analysis.get("season_statistics"),
            "data_limitations": analysis.get("data_limitations"),
        },
        "model": forecast.get("model"),
        "model_validated": False,
        "primary_pick": primary,
        "most_likely_outcome": most_likely,
        "candidates": candidates,
        "available_odds": available_odds,
        "odds_source": "API-Football; PARI preferred; non-PARI quotes explicitly marked as fallbacks",
        "odds_available": bool(best_prices),
        "odds_retrieved_at": prices_response.get("retrieved_at"),
        "odds_error": prices_response.get("error") if not prices_response.get("success") else None,
        "warning": (
            "Experimental Poisson baseline only; it has not been calibrated or backtested. "
            "Positive EV plus positive same-bookmaker no-vig edge may be labelled LEAN; "
            "VALUE_BET remains disabled until validation."
        ),
        "rate_limit_remaining": odds_result.get("rate_limit_remaining"),
        "odds_fallback_reason": odds_fallback_reason,
        "odds_provider_match": odds_result.get("provider_match"),
        "odds_provider_quota": odds_result.get("provider_quota"),
    }
