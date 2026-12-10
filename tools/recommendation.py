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
from tools.the_odds_api_provider import (
    get_the_odds_api_soccer_sports,
    get_the_odds_api_soccer_odds,
    get_the_odds_api_soccer_event_odds,
)
from tools.poisson_model import adjust_recent_form_for_opponents, forecast_from_recent_form
from tools.prediction_journal import record_scan_reports


_MARKET_OUTCOMES = {
    "1x2": {"home_win", "draw", "away_win"},
    "total_goals_2_5": {"over_2_5", "under_2_5"},
    "btts": {"btts_yes", "btts_no"},
}


def _forecast_diagnostics(forecast: dict[str, Any]) -> dict[str, Any]:
    """Expose model probabilities and goal rates without inventing uncertainty bounds."""
    available = bool(forecast.get("available"))
    return {
        "available": available,
        "market_probabilities": forecast.get("market_probabilities") if available else None,
        "goal_rates": forecast.get("goal_rates") if available else None,
        "probability_uncertainty": {
            "available": False,
            "method": None,
            "reason": (
                "No calibrated out-of-sample uncertainty interval is implemented. "
                "Point probabilities are experimental and must not be interpreted as confidence bounds."
            ),
            "required_for_estimation": [
                "time-safe out-of-sample predictions",
                "calibration analysis",
                "empirical probability-error intervals",
            ],
        },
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

def _candidate_selection_key(candidate: dict[str, Any]) -> str | None:
    """Map every model-generated market label to its stable probability key."""
    market = str(candidate.get("market") or "").strip().casefold()
    selection = str(candidate.get("selection") or "").strip().casefold()

    fixed = {
        ("1x2", "home win"): "home_win",
        ("1x2", "draw"): "draw",
        ("1x2", "away win"): "away_win",
        ("double chance", "1x"): "double_chance_1x",
        ("double chance", "x2"): "double_chance_x2",
        ("double chance", "12"): "double_chance_12",
        ("both teams to score", "yes"): "btts_yes",
        ("both teams to score", "no"): "btts_no",
    }
    if (market, selection) in fixed:
        return fixed[(market, selection)]

    total = re.fullmatch(r"total goals (\d+(?:\.\d+)?)", market)
    if total:
        line = total.group(1).replace(".", "_")
        outcome = re.fullmatch(r"(over|under)\s+\d+(?:\.\d+)?", selection)
        if outcome:
            return f"{outcome.group(1)}_{line}"

    team_total = re.fullmatch(r"(home|away) team total (\d+(?:\.\d+)?)", market)
    if team_total:
        side, raw_line = team_total.groups()
        line = raw_line.replace(".", "_")
        outcome = re.fullmatch(r"(over|under)\s+\d+(?:\.\d+)?", selection)
        if outcome:
            return f"{side}_team_{outcome.group(1)}_{line}"

    asian = re.fullmatch(r"asian handicap (home|away) team ([+-]\d+(?:\.\d+)?)", market)
    if asian:
        side, raw_handicap = asian.groups()
        handicap = float(raw_handicap)
        sign = "plus" if handicap > 0 else "minus"
        suffix = str(abs(handicap)).replace(".", "_")
        return f"asian_{side}_{sign}_{suffix}"

    european = re.fullmatch(r"european handicap (home|away) team ([+-]\d+(?:\.\d+)?)", market)
    if european:
        side, raw_handicap = european.groups()
        handicap = float(raw_handicap)
        sign = "plus" if handicap > 0 else "minus"
        suffix = str(abs(handicap)).replace(".", "_")
        outcome = selection.rsplit(" ", 1)[-1]
        if outcome in {"win", "draw", "lose"}:
            return f"european_{side}_{sign}_{suffix}_{outcome}"
    return None


def extract_best_prices(
    odds_response: dict[str, Any],
    *,
    allowed_bookmakers: set[str] | None = None,
) -> dict[str, dict[str, Any]]:
    """Select the best available API-Football quote without a bookmaker preference.

    An optional allowlist restricts providers using exact normalized names.
    Each no-vig probability is calculated only from a complete market offered
    by the same bookmaker; selections from different bookmakers are never
    combined to synthesize a market probability.
    """
    best_complete: dict[str, dict[str, Any]] = {}
    best_incomplete: dict[str, dict[str, Any]] = {}
    if not odds_response.get("success"):
        return {}

    allowed_names = (
        {_normalize_bookmaker_name(name) for name in allowed_bookmakers}
        if allowed_bookmakers is not None else None
    )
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
                    if not math.isfinite(price) or price <= 1.0:
                        continue
                    group = _market_group(key)
                    if group:
                        markets.setdefault(group, {})[key] = price

            for group, selections in markets.items():
                required = _MARKET_OUTCOMES[group]
                complete = required.issubset(selections)
                implied = {key: 1.0 / selections[key] for key in required if key in selections}
                overround = sum(implied.values()) if complete else None
                if complete and (overround is None or not math.isfinite(overround) or overround <= 0):
                    complete = False
                    overround = None

                for key, price in selections.items():
                    quote = {
                        "odds": price,
                        "bookmaker": book_name,
                        "preferred_bookmaker": None,
                        "bookmaker_policy": "BEST_AVAILABLE",
                        "bookmaker_fallback": False,
                        "bookmaker_fallback_reason": None,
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
                    destination = best_complete if complete else best_incomplete
                    current = destination.get(key)
                    if current is None or price > current["odds"]:
                        destination[key] = quote

    best = dict(best_incomplete)
    best.update(best_complete)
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


# Conservative aliases for common provider-specific club naming. Values are
# canonical normalized identities; unknown names remain exact-match only.
_TEAM_NAME_ALIASES = {
    "athleticbilbao": "athleticclub",
    "athleticclubdebilbao": "athleticclub",
    "athleticclub": "athleticclub",
    "internazionale": "internazionale",
    "intermilan": "internazionale",
    "fcinternazionalemilano": "internazionale",
    "parissaintgermain": "parissaintgermain",
    "psg": "parissaintgermain",
    "fcparissaintgermain": "parissaintgermain",
    "bayernmunich": "bayernmunich",
    "fcbayernmunchen": "bayernmunich",
    "fcbayern": "bayernmunich",
    "sevillafc": "sevilla",
    "sevillafutbolclub": "sevilla",
    "ajauxerre": "auxerre",
    "toulousefc": "toulouse",
    # Open-Matchday Champions League provider spellings.
    "paris": "parissaintgermain",
    "mancity": "manchestercity",
    "manutd": "manchesterunited",
    "leipzig": "rbleipzig",
    "bdortmund": "borussiadortmund",
    "bayernmunchen": "bayernmunich",
    # Additional Open-Matchday / The Odds API spellings observed in UCL fixtures.
    "feyenoordrotterdam": "feyenoord",
    "vikingfk": "viking",
    "villarrealcf": "villarreal",
    "sabahfk": "sabah",
    "sabahfc": "sabah",
    "asroma": "roma",
    "sportingcp": "sportingcp",
    "sportinglisbon": "sportingcp",
    "sportingclubedeportugal": "sportingcp",
}


def _normalize_team_name(value: Any) -> str:
    folded = unicodedata.normalize("NFKD", str(value or "").casefold())
    ascii_text = "".join(ch for ch in folded if not unicodedata.combining(ch))
    normalized = _TEAM_NAME_RE.sub("", ascii_text)
    return _TEAM_NAME_ALIASES.get(normalized, normalized)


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
    """Extract supported soccer prices with no-vig computed within each bookmaker market."""
    if not odds_response.get("success"):
        return {}, {"status": "PROVIDER_ERROR", "reason": odds_response.get("error")}
    events = odds_response.get("data") or []
    matches = [(event, match_odds_api_event_to_fixture(event, fixture)) for event in events if isinstance(event, dict)]
    matched = [(event, result) for event, result in matches if result.get("status") == "MATCHED"]
    if len(matched) > 1:
        return {}, {"status": "AMBIGUOUS", "reason": "More than one provider event matched the fixture."}
    if not matched:
        mismatches = [result for _, result in matches if result.get("status") == "TIME_MISMATCH"]
        if mismatches:
            return {}, {"status": "TIME_MISMATCH", "reason": mismatches[0].get("reason")}
        return {}, {"status": "NOT_FOUND", "reason": "No provider event matched teams and kickoff."}

    event, match_info = matched[0]
    teams = fixture.get("teams") or {}
    home_name = _normalize_team_name((teams.get("home") or {}).get("name"))
    away_name = _normalize_team_name((teams.get("away") or {}).get("name"))
    complete_quotes: dict[str, dict[str, Any]] = {}
    incomplete_quotes: dict[str, dict[str, Any]] = {}
    observations: dict[str, list[dict[str, Any]]] = {}
    observed_at = odds_response.get("retrieved_at")

    def add_group(bookmaker: dict[str, Any], market: dict[str, Any], group_key: str,
                  display_market: str, required: set[str], selections: dict[str, tuple[float, str]]) -> None:
        if not selections:
            return
        implied = {key: 1.0 / value[0] for key, value in selections.items()}
        complete = required.issubset(selections)
        overround = sum(implied.values()) if complete else None
        if complete and (overround is None or not math.isfinite(overround) or overround <= 0):
            complete, overround = False, None
        book_name = bookmaker.get("title") or bookmaker.get("key") or "Unknown"
        book_key = bookmaker.get("key")
        updated = market.get("last_update") or bookmaker.get("last_update")
        for key, (price, label) in selections.items():
            quote = {
                "market": display_market, "selection": label, "odds": price,
                "bookmaker": book_name, "bookmaker_key": book_key,
                "bookmaker_policy": "BEST_AVAILABLE", "bookmaker_fallback": False,
                "implied_probability": round(1.0 / price, 6),
                "no_vig_probability": round(implied[key] / overround, 6) if complete and overround else None,
                "overround": round(overround - 1.0, 6) if complete and overround else None,
                "market_complete": complete, "provider_updated_at": updated,
                "odds_observed_at": observed_at, "odds_source": "The Odds API",
                "provider_event_id": event.get("id"), "sport_key": event.get("sport_key"),
                "provider_market_key": market.get("key"), "market_group": group_key,
            }
            observations.setdefault(key, []).append(quote)
            target = complete_quotes if complete else incomplete_quotes
            if key not in target or price > target[key]["odds"]:
                target[key] = quote

    for bookmaker in event.get("bookmakers") or []:
        if not isinstance(bookmaker, dict):
            continue
        for market in bookmaker.get("markets") or []:
            if not isinstance(market, dict):
                continue
            market_key = market.get("key")
            groups: dict[str, dict[str, Any]] = {}

            def put(group_key: str, label_market: str, required: set[str], key: str, raw_price: Any, label: str) -> None:
                try:
                    price = float(raw_price)
                except (TypeError, ValueError):
                    return
                if not math.isfinite(price) or price <= 1:
                    return
                group = groups.setdefault(group_key, {"display": label_market, "required": required, "selections": {}})
                group["selections"][key] = (price, label)

            for outcome in market.get("outcomes") or []:
                if not isinstance(outcome, dict):
                    continue
                raw = str(outcome.get("name", "")).strip()
                name = raw.casefold()
                normalized = _normalize_team_name(raw)
                if market_key in {"h2h", "h2h_3_way"}:
                    key = "home_win" if normalized == home_name else "away_win" if normalized == away_name else "draw" if name == "draw" else None
                    if key:
                        put("1x2", "1X2", {"home_win","draw","away_win"}, key, outcome.get("price"),
                            {"home_win":"Home win","draw":"Draw","away_win":"Away win"}[key])
                elif market_key in {"totals", "alternate_totals"}:
                    try:
                        point = float(outcome.get("point"))
                    except (TypeError, ValueError):
                        continue
                    if not 0.5 <= point <= 6.5 or abs(point * 2 - round(point * 2)) > 1e-9:
                        continue
                    suffix = str(point).replace(".", "_")
                    key = {"over":f"over_{suffix}","under":f"under_{suffix}"}.get(name)
                    if key:
                        put(f"total_{suffix}", f"Total goals {point}", {f"over_{suffix}",f"under_{suffix}"},
                            key, outcome.get("price"), f"{raw.title()} {point}")
                elif market_key == "btts":
                    key = {"yes":"btts_yes","no":"btts_no"}.get(name)
                    if key:
                        put("btts", "Both teams to score", {"btts_yes","btts_no"}, key, outcome.get("price"), raw.title())
                elif market_key == "double_chance":
                    compact = re.sub(r"[^a-z0-9]", "", name)
                    has_home = "home" in compact or home_name in _normalize_team_name(raw)
                    has_away = "away" in compact or away_name in _normalize_team_name(raw)
                    has_draw = "draw" in compact
                    key = "double_chance_1x" if has_home and has_draw else "double_chance_x2" if has_away and has_draw else "double_chance_12" if has_home and has_away else {"1x":"double_chance_1x","x2":"double_chance_x2","12":"double_chance_12"}.get(compact)
                    if key:
                        # Double-chance outcomes overlap; they are NOT a
                        # mutually-exclusive three-way market. Leave no-vig blank
                        # here and pair each selection with its 1X2 complement below.
                        put(f"double_chance_{key}", "Double chance", {key, f"complement_{key}"},
                            key, outcome.get("price"), {"double_chance_1x":"1X","double_chance_x2":"X2","double_chance_12":"12"}[key])
                elif market_key in {"team_totals", "alternate_team_totals"}:
                    team = _normalize_team_name(str(outcome.get("description") or raw))
                    side = "home" if team == home_name or home_name in team else "away" if team == away_name or away_name in team else None
                    try:
                        point = float(outcome.get("point"))
                    except (TypeError, ValueError):
                        continue
                    if side is None or point not in (0.5,1.5,2.5):
                        continue
                    suffix = str(point).replace(".", "_")
                    over_key, under_key = f"{side}_team_over_{suffix}", f"{side}_team_under_{suffix}"
                    key = {"over":over_key,"under":under_key}.get(name)
                    if key:
                        put(f"team_{side}_{suffix}", f"{side.title()} team total {point}", {over_key,under_key},
                            key, outcome.get("price"), f"{raw.title()} {point}")
                elif market_key in {"spreads", "alternate_spreads"}:
                    side = "home" if normalized == home_name else "away" if normalized == away_name else None
                    try:
                        point = float(outcome.get("point"))
                    except (TypeError, ValueError):
                        continue
                    if side is None or point == 0 or abs(point) not in (0.5,1.5):
                        continue
                    sign, suffix = ("plus" if point > 0 else "minus"), str(abs(point)).replace(".", "_")
                    key = f"asian_{side}_{sign}_{suffix}"
                    if (side == "home" and point < 0) or (side == "away" and point > 0):
                        required, group_key = {f"asian_home_minus_{suffix}",f"asian_away_plus_{suffix}"}, f"asian_home_minus_{suffix}"
                    else:
                        required, group_key = {f"asian_home_plus_{suffix}",f"asian_away_minus_{suffix}"}, f"asian_home_plus_{suffix}"
                    put(group_key, f"Asian handicap {abs(point)}", required, key, outcome.get("price"), f"{raw} {point:+g}")

            for group_key, group in groups.items():
                add_group(bookmaker, market, group_key, group["display"], group["required"], group["selections"])

    # Double-chance selections overlap each other. Calculate a valid two-outcome
    # no-vig probability only against the mutually exclusive opposing 1X2 result,
    # from the same bookmaker and event snapshot:
    # 1X vs 2, X2 vs 1, and 12 vs X.
    double_chance_complements = {
        "double_chance_1x": "away_win",
        "double_chance_x2": "home_win",
        "double_chance_12": "draw",
    }
    for dc_key, complement_key in double_chance_complements.items():
        for dc_quote in observations.get(dc_key, []):
            same_book_complements = [
                quote for quote in observations.get(complement_key, [])
                if quote.get("bookmaker_key") == dc_quote.get("bookmaker_key")
                and quote.get("provider_event_id") == dc_quote.get("provider_event_id")
                and quote.get("odds_observed_at") == dc_quote.get("odds_observed_at")
            ]
            if not same_book_complements:
                continue
            opposing_quote = max(same_book_complements, key=lambda quote: quote["odds"])
            inverse_sum = 1.0 / dc_quote["odds"] + 1.0 / opposing_quote["odds"]
            if not math.isfinite(inverse_sum) or inverse_sum <= 0:
                continue
            dc_quote["no_vig_probability"] = round((1.0 / dc_quote["odds"]) / inverse_sum, 6)
            dc_quote["overround"] = round(inverse_sum - 1.0, 6)
            dc_quote["market_complete"] = True
            dc_quote["market_group"] = f"{dc_key}_vs_{complement_key}"
            dc_quote["no_vig_method"] = "same_bookmaker_double_chance_vs_opposing_1x2_outcome"

    best: dict[str, dict[str, Any]] = {}
    for selection_key, quotes in observations.items():
        complete = [quote for quote in quotes if quote.get("market_complete")]
        pool = complete or quotes
        if pool:
            best[selection_key] = max(pool, key=lambda quote: quote["odds"])
    for key, quote in best.items():
        by_book: dict[str, float] = {}
        for observation in observations.get(key, []):
            book = str(observation.get("bookmaker_key") or observation.get("bookmaker") or "Unknown")
            price = observation.get("odds")
            if isinstance(price, (int,float)) and math.isfinite(price) and price > 1:
                by_book[book] = max(price, by_book.get(book, 0))
        values = sorted(by_book.values())
        if len(values) >= 3:
            mid = len(values)//2
            median = values[mid] if len(values)%2 else (values[mid-1]+values[mid])/2
            deviation = quote["odds"]/median-1 if median > 0 else None
            quality = "POTENTIAL_OUTLIER" if deviation is not None and deviation >= .20 else "WITHIN_COMPARISON_RANGE"
        else:
            median, deviation, quality = None, None, "INSUFFICIENT_COMPARISON"
        quote["quote_quality"] = quality
        quote["comparison_bookmakers"] = len(values)
        quote["median_market_odds"] = round(median,4) if median is not None else None
        quote["odds_vs_median_pct"] = round(deviation*100,2) if deviation is not None else None
        quote["quote_quality_policy"] = "best_quote_retained; >=3 bookmakers; >=20% above median flags review only"

    return best, {
        "status":"MATCHED", "event_id":event.get("id"), "fixture_id":fixture.get("id"),
        "time_delta_seconds":match_info.get("time_delta_seconds"),
        "bookmakers_with_odds":len(event.get("bookmakers") or []),
    }


def _merge_the_odds_api_event_responses(
    featured_response: dict[str, Any], additional_response: dict[str, Any], event_id: str
) -> dict[str, Any]:
    """Merge event-specific markets into the already matched featured event."""
    if not additional_response.get("success"):
        return featured_response
    payload = additional_response.get("data") or []
    if isinstance(payload, dict):
        extra = payload if str(payload.get("id")) == str(event_id) else None
    elif isinstance(payload, list):
        extra = next((item for item in payload
                      if isinstance(item,dict) and str(item.get("id")) == str(event_id)), None)
    else:
        extra = None
    if extra is None:
        return featured_response
    merged = dict(featured_response)
    merged["retrieved_at"] = additional_response.get("retrieved_at") or featured_response.get("retrieved_at")
    events = [dict(item) for item in (featured_response.get("data") or []) if isinstance(item,dict)]
    for event in events:
        if str(event.get("id")) != str(event_id):
            continue
        books = {str(b.get("key") or b.get("title")):dict(b) for b in (event.get("bookmakers") or []) if isinstance(b,dict)}
        for extra_book in extra.get("bookmakers") or []:
            if not isinstance(extra_book,dict):
                continue
            book_key = str(extra_book.get("key") or extra_book.get("title"))
            target = books.setdefault(book_key,dict(extra_book))
            markets = list(target.get("markets") or [])
            known = {m.get("key") for m in markets if isinstance(m,dict)}
            markets.extend(m for m in (extra_book.get("markets") or []) if isinstance(m,dict) and m.get("key") not in known)
            target["markets"] = markets
        event["bookmakers"] = list(books.values())
    merged["data"] = events
    if additional_response.get("quota") is not None:
        merged["quota"] = additional_response["quota"]
    return merged


async def _load_fixture_odds(analysis: dict[str, Any]) -> dict[str, Any]:
    """Use The Odds API first; API-Football odds fallback is numeric-ID-only and explicitly labelled."""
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

    catalogue = await get_the_odds_api_soccer_sports()
    active_keys = {
        str(row.get("key")) for row in (catalogue.get("data") or [])
        if isinstance(row, dict) and row.get("key") and row.get("active") is not False
    } if catalogue.get("success") else set()

    if sport_key and not catalogue.get("success"):
        provider_error = catalogue.get("error", "The Odds API sports catalogue is unavailable.")
        provider_match = {"status": "CATALOGUE_ERROR", "reason": provider_error}
    elif sport_key and sport_key not in active_keys:
        provider_error = "The mapped sport key is not active in the current The Odds API catalogue."
        provider_match = {"status": "SPORT_NOT_ACTIVE", "reason": provider_error}

    if sport_key and sport_key in active_keys:
        provider_response = await get_the_odds_api_soccer_odds(
            sport_key, regions="eu", markets="h2h,totals"
        )
        provider_quota = provider_response.get("quota")
        if provider_response.get("success"):
            prices, provider_match = extract_the_odds_api_prices(provider_response, fixture)
            if provider_match.get("status") == "MATCHED" and provider_match.get("event_id"):
                remaining = (provider_quota or {}).get("remaining")
                if isinstance(remaining, int) and remaining < 10:
                    provider_match["additional_markets_status"] = "SKIPPED_LOW_QUOTA"
                else:
                    # Additional soccer markets are event-specific. A single request
                    # is made only after strict team + kickoff matching has succeeded.
                    additional_response = await get_the_odds_api_soccer_event_odds(
                        sport_key,
                        str(provider_match["event_id"]),
                        regions="eu",
                        markets="btts,double_chance,team_totals,alternate_totals,alternate_team_totals,alternate_spreads,spreads",
                    )
                    provider_response = _merge_the_odds_api_event_responses(
                        provider_response, additional_response, str(provider_match["event_id"])
                    )
                    provider_quota = additional_response.get("quota") or provider_quota
                    prices, provider_match = extract_the_odds_api_prices(provider_response, fixture)
                    provider_match["additional_markets_status"] = (
                        "AVAILABLE" if additional_response.get("success") and additional_response.get("data")
                        else "UNAVAILABLE_OR_NO_COVERAGE"
                    )
                    provider_match["additional_markets_error"] = (
                        additional_response.get("error") if not additional_response.get("success") else None
                    )
            if prices:
                return {
                    "best_prices": prices,
                    "response": provider_response,
                    "source": "The Odds API (EU; event-specific soccer markets; best available prices)",
                    "fallback_reason": None,
                    "provider_match": provider_match,
                    "provider_quota": provider_quota,
                    "rate_limit_remaining": analysis.get("rate_limit_remaining"),
                }
            provider_error = provider_match.get("reason", "No usable odds for the matched event.")
        else:
            provider_error = provider_response.get("error", "The Odds API request failed.")
            provider_match = {"status": "PROVIDER_ERROR", "reason": provider_error}

    fixture_id = fixture.get("id")
    is_numeric_api_football_id = (
        isinstance(fixture_id, int)
        or (isinstance(fixture_id, str) and fixture_id.isdigit())
    )
    if is_numeric_api_football_id:
        fallback_response = await api_request("/odds", {"fixture": fixture_id})
        fallback_prices = extract_best_prices(fallback_response)
        fallback_used = bool(sport_key)
    else:
        fallback_response = {
            "success": False,
            "error": "API-Football odds fallback requires a numeric API-Football fixture ID; none is available for this Sportradar event.",
            "rate_limit_remaining": None,
        }
        fallback_prices = {}
        fallback_used = False
    if is_numeric_api_football_id:
        fallback_source = (
            "API-Football fallback (best available bookmaker; explicitly labelled)"
            if fallback_used else
            "API-Football odds (best available bookmaker; explicitly labelled)"
        )
    else:
        fallback_source = "No odds available for this Sportradar event"
        if provider_error is None:
            provider_error = "The Odds API did not return usable prices and no numeric API-Football fixture ID is available."
        fallback_response["error"] = provider_error
    return {
        "best_prices": fallback_prices,
        "response": fallback_response,
        "source": fallback_source,
        "fallback_reason": provider_error,
        "provider_match": provider_match,
        "provider_quota": provider_quota,
        "rate_limit_remaining": fallback_response.get("rate_limit_remaining"),
    }


def _summarize_odds_provider_events(
    events: list[dict[str, Any]],
    matches: list[tuple[dict[str, Any], dict[str, Any]]],
    *,
    limit: int = 25,
) -> list[dict[str, Any]]:
    """Expose names/dates/status only to diagnose provider event resolution."""
    summaries = []
    for event, result in matches[:limit]:
        summaries.append({
            "event_id": event.get("id"),
            "home_team": event.get("home_team"),
            "away_team": event.get("away_team"),
            "commence_time": event.get("commence_time"),
            "match_status": result.get("status"),
        })
    return summaries


def match_odds_api_event_to_open_matchday_fixture(
    event: dict[str, Any],
    fixture: dict[str, Any],
    *,
    date_tolerance_days: int = 1,
) -> dict[str, Any]:
    """Match exact home/away names and calendar date for the daily Open-Matchday feed."""
    teams = fixture.get("teams") or {}
    home = teams.get("home") or {}
    away = teams.get("away") or {}
    if (
        _normalize_team_name(event.get("home_team")) != _normalize_team_name(home.get("name"))
        or _normalize_team_name(event.get("away_team")) != _normalize_team_name(away.get("name"))
    ):
        return {"status": "NOT_FOUND", "reason": "Exact normalized home/away names do not match."}
    event_time = _parse_utc_timestamp(event.get("commence_time"))
    fixture_date_raw = str(fixture.get("date") or "")
    try:
        fixture_day = datetime.fromisoformat(fixture_date_raw.replace("Z", "+00:00")).date()
    except ValueError:
        return {"status": "INVALID_FIXTURE", "reason": "Open-Matchday fixture date is invalid."}
    if event_time is None:
        return {"status": "INVALID_FIXTURE", "reason": "Odds API kickoff timestamp is invalid."}
    day_delta = abs((event_time.date() - fixture_day).days)
    if day_delta > date_tolerance_days:
        return {
            "status": "DATE_MISMATCH",
            "reason": "Exact teams match, but provider and Open-Matchday dates differ.",
            "date_delta_days": day_delta,
        }
    return {
        "status": "MATCHED",
        "event_id": event.get("id"),
        "fixture_id": fixture.get("id"),
        "date_delta_days": day_delta,
        "matching_policy": "exact normalized home/away names and calendar date within one day",
    }


async def predict_open_matchday_entry(
    entry: dict[str, Any],
    *,
    odds_response: dict[str, Any] | None = None,
    record_to_journal: bool = False,
) -> dict[str, Any]:
    """Build an experimental current-season forecast from Open-Matchday plus live odds."""

    fixture = entry.get("fixture") or {}
    source_name = str(entry.get("source") or "open-matchday")
    source_is_sportradar = "sportradar" in source_name.casefold()
    source_label = "Sportradar Soccer API v4" if source_is_sportradar else "Open-Matchday daily fixture CSV"
    journal_data_source = "sportradar" if source_is_sportradar else "open-matchday"
    source_fallback_reason = entry.get("fallback_reason")
    teams = fixture.get("teams") or {}
    home_team = teams.get("home") or {}
    away_team = teams.get("away") or {}
    league = fixture.get("league") or {}
    try:
        league_id = int(league.get("id"))
    except (TypeError, ValueError):
        league_id = None
    sport_key = _THE_ODDS_API_SPORTS_BY_LEAGUE_ID.get(league_id)

    opponent_strengths = entry.get("opponent_strengths") or {}
    home_input = adjust_recent_form_for_opponents(
        entry.get("model_home_form") or entry.get("home_form") or {},
        opponent_strengths,
    )
    away_input = adjust_recent_form_for_opponents(
        entry.get("model_away_form") or entry.get("away_form") or {},
        opponent_strengths,
    )
    # StatZ is the designated xG/xGA source, but its currently documented
    # connector does not expose raw team-match xG/xGA observations. Do not
    # substitute another provider or feed model projections into this input.
    xg_provider_result: dict[str, Any] = {
        "success": False,
        "status": "UNAVAILABLE",
        "provider": "StatZ",
        "error": "No verified machine-readable StatZ xG/xGA feed is currently available.",
    }
    forecast = forecast_from_recent_form(home_input, away_input)
    provider_response: dict[str, Any] = odds_response or {
        "success": False,
        "error": "The Odds API league mapping is unavailable.",
    }
    best_prices: dict[str, dict[str, Any]] = {}
    provider_match: dict[str, Any] = {"status": "NOT_REQUESTED"}
    odds_error: str | None = None

    if sport_key:
        if odds_response is None:
            provider_response = await get_the_odds_api_soccer_odds(
                sport_key, regions="eu", markets="h2h,totals"
            )
        if provider_response.get("success"):
            events = [
                event for event in (provider_response.get("data") or [])
                if isinstance(event, dict)
            ]
            matches = [
                (event, match_odds_api_event_to_open_matchday_fixture(event, fixture))
                for event in events
            ]
            matched = [(event, result) for event, result in matches if result.get("status") == "MATCHED"]
            if len(matched) == 1:
                selected_event, provider_match = matched[0]
                odds_fixture = {
                    "id": fixture.get("id"),
                    "date": selected_event.get("commence_time"),
                    "league": league,
                    "teams": teams,
                }
                best_prices, strict_match = extract_the_odds_api_prices(
                    provider_response, odds_fixture
                )
                if strict_match.get("status") == "MATCHED":
                    provider_match = {**provider_match, **strict_match}
                    remaining = (provider_response.get("quota") or {}).get("remaining")
                    if isinstance(remaining, int) and remaining < 10:
                        provider_match["additional_markets_status"] = "SKIPPED_LOW_QUOTA"
                    else:
                        additional_response = await get_the_odds_api_soccer_event_odds(
                            sport_key,
                            str(strict_match["event_id"]),
                            regions="eu",
                            markets="btts,double_chance,team_totals,alternate_totals,alternate_team_totals,alternate_spreads,spreads",
                        )
                        provider_response = _merge_the_odds_api_event_responses(
                            provider_response, additional_response, str(strict_match["event_id"])
                        )
                        best_prices, strict_match = extract_the_odds_api_prices(
                            provider_response, odds_fixture
                        )
                        provider_match = {
                            **provider_match,
                            **strict_match,
                            "additional_markets_status": (
                                "AVAILABLE" if additional_response.get("success") and additional_response.get("data")
                                else "UNAVAILABLE_OR_NO_COVERAGE"
                            ),
                            "additional_markets_error": (
                                additional_response.get("error") if not additional_response.get("success") else None
                            ),
                        }
                if not best_prices:
                    odds_error = "The matched provider event contains no usable supported market prices."
            elif len(matched) > 1:
                provider_match = {
                    "status": "AMBIGUOUS",
                    "reason": "More than one Odds API event matched this Open-Matchday fixture.",
                }
                odds_error = provider_match["reason"]
            else:
                date_mismatch = any(
                    result.get("status") == "DATE_MISMATCH" for _, result in matches
                )
                provider_match = {
                    "status": "DATE_MISMATCH" if date_mismatch else "NOT_FOUND",
                    "reason": (
                        "Teams match but dates differ by more than one day."
                        if date_mismatch else
                        "No exact Odds API event matched the Open-Matchday fixture."
                    ),
                    "events_checked": len(events),
                    "event_candidates": _summarize_odds_provider_events(events, matches),
                }
                odds_error = provider_match["reason"]
        else:
            odds_error = provider_response.get("error", "The Odds API request failed.")
            provider_match = {"status": "PROVIDER_ERROR", "reason": odds_error}
    else:
        odds_error = "The Odds API does not have a configured sport key for this league."

    candidates = []
    for original in forecast.get("candidates") or []:
        candidate = dict(original)
        selection_key = _candidate_selection_key(candidate)
        quote = best_prices.get(selection_key) if selection_key else None
        if quote:
            candidate.update(quote)
        candidates.append(evaluate_candidate(candidate, model_validated=False, require_quote_freshness=True))
    forecast = dict(forecast)
    forecast["candidates"] = candidates
    primary = select_primary_candidate(candidates)
    available_odds = [
        {"selection_key": key, **quote}
        for key, quote in sorted(best_prices.items())
    ]
    if not forecast.get("available"):
        # Expose and journal prices without inventing model probabilities.
        candidates = [
            {
                "market": quote.get("market"),
                "selection": quote.get("selection"),
                "status": "INSUFFICIENT_DATA",
                "model_probability": None,
                "fair_odds": None,
                "odds": quote.get("odds"),
                "bookmaker": quote.get("bookmaker"),
                "odds_source": quote.get("odds_source") or "The Odds API",
                "odds_observed_at": quote.get("odds_observed_at"),
                "provider_updated_at": quote.get("provider_updated_at"),
                "implied_probability": quote.get("implied_probability"),
                "no_vig_probability": quote.get("no_vig_probability"),
                "market_complete": quote.get("market_complete"),
                "quote_only": True,
            }
            for quote in available_odds
        ]

    report = {
        "success": True,
        "status": primary.get("status") if primary else "INSUFFICIENT_DATA",
        "mode": "PREMATCH",
        "fixture": fixture,
        "match_resolution": {
            "source": source_label,
            "fallback_reason": source_fallback_reason,
            "fixture_id": fixture.get("id"),
            "kickoff_from_source": fixture.get("date"),
            "league": league,
            "home_team": home_team.get("name"),
            "away_team": away_team.get("name"),
            "provider_event_id": provider_match.get("event_id"),
            "team_match_policy": "exact normalized home/away names",
        },
        "forecast": forecast,
        "primary_pick": primary,
        "candidates": candidates,
        "available_odds": available_odds,
        "odds_available": bool(best_prices),
        "odds_source": "The Odds API (EU; best complete bookmaker market)" if best_prices else None,
        "odds_retrieved_at": provider_response.get("retrieved_at"),
        "odds_error": odds_error,
        "odds_provider_match": provider_match,
        "odds_provider_quota": provider_response.get("quota"),
        "xg_provider": {
            "provider": "StatZ",
            "status": xg_provider_result.get("status"),
            "available": bool(xg_provider_result.get("success")),
            "used_for_model": bool(forecast.get("goal_rates", {}).get("xg_form_used")),
            "error": xg_provider_result.get("error"),
        },
        "match_analysis": {
            "recent_form": {
                "home": entry.get("home_form"),
                "away": entry.get("away_form"),
            },
            "venue_form": {
                "home": entry.get("home_venue_form"),
                "away": entry.get("away_venue_form"),
            },
            "model_inputs": {"home": home_input, "away": away_input},
            "head_to_head": {"available": False, "reason": f"Not supplied by {source_label} integration."},
            "injuries": {"available": False, "reason": f"Not requested by the {source_label} integration."},
            "lineups": {"available": False, "reason": f"Not requested by the {source_label} integration."},
            "xg": {
                "available": bool(xg_provider_result.get("success")),
                "provider": "StatZ",
                "status": xg_provider_result.get("status"),
                "used_for_model": bool(
                    forecast.get("goal_rates", {}).get("xg_form_used")
                ),
                "teams": xg_provider_result.get("teams") if xg_provider_result.get("success") else None,
                "data_quality": xg_provider_result.get("data_quality"),
                "error": xg_provider_result.get("error"),
                "reason": (
                    None if xg_provider_result.get("success") else
                    "StatZ does not currently expose a verified raw xG/xGA feed; no substitute provider is used."
                ),
            },
        },
        "data_source": journal_data_source,
        "data_limitations": (
            [
                "Sportradar coverage and available team statistics vary by competition and access package.",
                "Recent form uses completed competitor summaries filtered strictly before kickoff.",
                "Missing match statistics remain unavailable and are never filled with zero.",
                "No injuries, confirmed lineups or live statistics are requested by this integration.",
                "StatZ raw xG/xGA is unavailable through a verified feed; no substitute provider is used.",
            ] if source_is_sportradar else [
                "Open-Matchday is a daily snapshot and a temporary fallback used only because SPORTRADAR_API_KEY is not configured.",
                "Recent form is based on actual goals and partial match statistics; StatZ xG/xGA is unavailable through a verified feed.",
                "No injuries, confirmed lineups or live match data are supplied.",
                "The Open-Matchday source is informational and non-commercial; attribution is required.",
            ]
        ) + ["The Odds API prices are live provider observations and may differ by bookmaker and update time."],
        "model_validated": False,
        "journal_recorded": False,
        "warning": (
            "No model pick was generated because recent-form data is insufficient. Saved odds, "
            "if any, are quote-only observations. The experimental Poisson model is not calibrated "
            "or validated as a profitable betting strategy."
            if not forecast.get("available") else
            "Experimental goals-based Poisson forecast. This path is not calibrated or validated as a profitable betting strategy. "
            "If odds are missing, fair odds are model estimates only and the result is not a bet recommendation."
        ),
    }
    if record_to_journal:
        try:
            journal_result = record_scan_reports(
                [report], data_source=journal_data_source, mode="PREMATCH"
            )
        except Exception as exc:
            journal_result = {
                "enabled": False,
                "recorded": 0,
                "reason": f"Journal write raised {type(exc).__name__}: {exc}",
            }
        report["journal_recorded"] = bool(
            journal_result.get("enabled") and journal_result.get("recorded") == 1
        )
        report["journal_write_status"] = journal_result
    else:
        report["journal_recorded"] = False
        report["journal_write_status"] = {
            "skipped": True,
            "reason": "No journal write requested for this internal or diagnostic call.",
        }
    return report


async def _predict_match_bet(
    fixture_id: str, *, record_to_journal: bool = True
) -> dict[str, Any]:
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
        # Keep bookmaker observations auditable even when the model cannot
        # estimate probabilities. These are quote-only rows, not picks.
        odds_only_candidates = [
            {
                "market": quote.get("market"),
                "selection": quote.get("selection"),
                "status": "INSUFFICIENT_DATA",
                "model_probability": None,
                "fair_odds": None,
                "odds": quote.get("odds"),
                "bookmaker": quote.get("bookmaker"),
                "odds_source": quote.get("odds_source") or odds_source,
                "odds_observed_at": quote.get("odds_observed_at"),
                "provider_updated_at": quote.get("provider_updated_at"),
                "implied_probability": quote.get("implied_probability"),
                "no_vig_probability": quote.get("no_vig_probability"),
                "market_complete": quote.get("market_complete"),
                "quote_only": True,
            }
            for quote in available_odds
        ]
        report = {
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
            "model": forecast.get("model"),
            "model_validated": False,
            "forecast_diagnostics": _forecast_diagnostics(forecast),
            "primary_pick": None,
            "candidates": odds_only_candidates,
            "odds_source": odds_source,
            "odds_available": bool(best_prices),
            "odds_retrieved_at": prices_response.get("retrieved_at"),
            "available_odds": available_odds,
            "odds_error": prices_response.get("error") if not prices_response.get("success") else None,
            "odds_fallback_reason": odds_fallback_reason,
            "odds_provider_match": odds_result.get("provider_match"),
            "odds_provider_quota": odds_result.get("provider_quota"),
            "reason": forecast.get("reason", "Not enough recent-form data."),
            "warning": "No model pick was generated. Any saved rows below are bookmaker quote observations only.",
        }
        if record_to_journal:
            try:
                journal_result = record_scan_reports(
                    [report],
                    data_source=analysis.get("data_source") or "sportradar",
                    mode="PREMATCH",
                )
            except Exception as exc:
                journal_result = {
                    "enabled": False,
                    "recorded": 0,
                    "reason": f"Journal write raised {type(exc).__name__}: {exc}",
                }
            report["journal_recorded"] = bool(
                journal_result.get("enabled") and journal_result.get("recorded") == 1
            )
            report["journal_write_status"] = journal_result
        else:
            report["journal_recorded"] = False
            report["journal_write_status"] = {
                "skipped": True,
                "reason": "Journal write deferred to the enclosing scan to avoid duplicate snapshots.",
            }
        return report

    candidates = []

    for item in forecast.get("candidates") or []:
        candidate = dict(item)
        market_key = _candidate_selection_key(candidate)
        price = best_prices.get(market_key) if market_key else None
        if price:
            candidate.update(price)
        candidate = evaluate_candidate(candidate, model_validated=False, require_quote_freshness=True)
        candidates.append(candidate)

    primary = select_primary_candidate(candidates)
    valid_probability = lambda item: 0.0 < float(item.get("model_probability") or 0.0) < 1.0
    most_likely = max(
        (
            item for item in candidates
            if item.get("market") == "1X2" and valid_probability(item)
        ),
        key=lambda item: float(item["model_probability"]),
        default=None,
    )
    most_likely_market = max(
        (item for item in candidates if valid_probability(item)),
        key=lambda item: float(item["model_probability"]),
        default=None,
    )
    report = {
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
        "forecast_diagnostics": _forecast_diagnostics(forecast),
        "primary_pick": primary,
        "most_likely_outcome": most_likely,
        "most_likely_market": most_likely_market,
        "candidates": candidates,
        "available_odds": available_odds,
        "odds_source": odds_source,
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
    if record_to_journal:
        try:
            journal_result = record_scan_reports(
                [report],
                data_source=analysis.get("data_source") or "sportradar",
                mode="PREMATCH",
            )
        except Exception as exc:
            journal_result = {
                "enabled": False,
                "recorded": 0,
                "reason": f"Journal write raised {type(exc).__name__}: {exc}",
            }
        report["journal_recorded"] = bool(
            journal_result.get("enabled") and journal_result.get("recorded") == 1
        )
        report["journal_write_status"] = journal_result
    else:
        report["journal_recorded"] = False
        report["journal_write_status"] = {
            "skipped": True,
            "reason": "Journal write deferred to the enclosing scan to avoid duplicate snapshots.",
        }
    return report


@mcp.tool()
async def predict_match_bet(fixture_id: str) -> dict[str, Any]:
    """Generate a pre-match pick from a Sportradar event ID and append one immutable snapshot."""
    return await _predict_match_bet(fixture_id, record_to_journal=True)
