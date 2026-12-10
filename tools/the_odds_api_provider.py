"""Read-only football odds adapter for The Odds API.

Requires THE_ODDS_API_KEY. The provider stays separate from the model until
live coverage, bookmaker availability, event matching, and quote freshness are
verified. Credentials are sent in the x-api-key header and never returned.
"""
from __future__ import annotations

import math
import os
import re
from datetime import datetime, timedelta, timezone
from typing import Any

import httpx

from server import mcp

BASE_URL = "https://api.the-odds-api.com/v4"
TIMEOUT = 20.0
SOURCE = "The Odds API"
_LAST_KNOWN_QUOTA_REMAINING: int | None = None
_LAST_QUOTA_REFRESHED_AT: datetime | None = None
_LAST_KNOWN_QUOTA_USED: int | None = None
_LAST_KNOWN_QUOTA_LAST_COST: int | None = None
_ALLOWED_REGIONS = {"au", "eu", "uk", "us", "us2"}
_ALLOWED_MARKETS = {"h2h", "spreads", "totals"}
_ALLOWED_EVENT_MARKETS = {
    "btts", "double_chance", "team_totals", "alternate_totals", "spreads",
    "alternate_team_totals", "alternate_spreads", "h2h_3_way",
}
_BOOKMAKER_RE = re.compile(r"^[a-z0-9_,-]+$")
_EVENT_ID_RE = re.compile(r"^[A-Za-z0-9_-]+$")


def _quota_headers(headers: Any) -> dict[str, int | None]:
    """Expose quota counters without copying arbitrary upstream headers."""
    result: dict[str, int | None] = {}
    for header, key in (
        ("x-requests-remaining", "remaining"),
        ("x-requests-used", "used"),
        ("x-requests-last", "last_cost"),
    ):
        raw = headers.get(header)
        try:
            result[key] = int(raw) if raw is not None else None
        except (TypeError, ValueError):
            result[key] = None
    return result


def _result(
    *,
    success: bool,
    data: Any = None,
    error: str | None = None,
    retrieved_at: str | None = None,
    quota: dict[str, int | None] | None = None,
    request_sent: bool | None = None,
    quota_guarded: bool = False,
) -> dict[str, Any]:
    response: dict[str, Any] = {
        "success": success,
        "source": SOURCE,
        "retrieved_at": retrieved_at or datetime.now(timezone.utc).isoformat(),
        "data": data,
    }
    if request_sent is not None:
        response["request_sent"] = request_sent
    if quota_guarded:
        response["quota_guarded"] = True
    if error:
        response["error"] = error
    if quota is not None:
        response["quota"] = quota
    return response


async def _get(path: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
    """Call The Odds API using a header credential; never expose response text."""
    api_key = os.getenv("THE_ODDS_API_KEY", "").strip()
    if not api_key:
        return _result(
            success=False,
            error="The Odds API key is not configured. Set THE_ODDS_API_KEY.",
        )

    clean_params = {
        key: value for key, value in (params or {}).items() if value is not None
    }
    global _LAST_KNOWN_QUOTA_REMAINING, _LAST_QUOTA_REFRESHED_AT
    global _LAST_KNOWN_QUOTA_USED, _LAST_KNOWN_QUOTA_LAST_COST
    is_odds_request = path.rstrip("/").endswith("/odds")
    if is_odds_request:
        now = datetime.now(timezone.utc)
        quota_is_fresh = (
            _LAST_QUOTA_REFRESHED_AT is not None
            and (now - _LAST_QUOTA_REFRESHED_AT) <= timedelta(seconds=60)
        )
        if not quota_is_fresh:
            # The /sports catalogue is free and returns current quota headers.
            # Refresh at least once per minute and before a process's first odds request.
            refresh = await _get("/sports")
            refreshed_remaining = (refresh.get("quota") or {}).get("remaining")
            if not refresh.get("success") or refreshed_remaining is None:
                return _result(
                    success=False,
                    error=(
                        "Odds request skipped: current quota could not be verified "
                        "from the free sports catalogue."
                    ),
                    quota={
                        "remaining": _LAST_KNOWN_QUOTA_REMAINING,
                        "used": _LAST_KNOWN_QUOTA_USED,
                        "last_cost": _LAST_KNOWN_QUOTA_LAST_COST,
                    },
                    request_sent=False,
                    quota_guarded=True,
                )
        remaining = _LAST_KNOWN_QUOTA_REMAINING
        markets = [x for x in str(clean_params.get("markets") or "").split(",") if x]
        bookmakers = [x for x in str(clean_params.get("bookmakers") or "").split(",") if x]
        regions = [x for x in str(clean_params.get("regions") or "").split(",") if x]
        region_units = math.ceil(len(bookmakers) / 10) if bookmakers else max(1, len(regions))
        required_credits = max(1, len(markets)) * region_units
        if remaining is None:
            return _result(
                success=False,
                error="Odds request skipped: current quota is unknown.",
                quota={
                    "remaining": None,
                    "used": _LAST_KNOWN_QUOTA_USED,
                    "last_cost": _LAST_KNOWN_QUOTA_LAST_COST,
                },
                request_sent=False,
                quota_guarded=True,
            )
        if remaining < required_credits:
            return _result(
                success=False,
                error=f"Odds request skipped: only {remaining} credits remain; {required_credits} required.",
                quota={
                    "remaining": remaining,
                    "used": _LAST_KNOWN_QUOTA_USED,
                    "last_cost": _LAST_KNOWN_QUOTA_LAST_COST,
                },
                request_sent=False,
                quota_guarded=True,
            )
    try:
        async with httpx.AsyncClient(
            base_url=BASE_URL,
            timeout=TIMEOUT,
            headers={"x-api-key": api_key, "Accept": "application/json"},
        ) as client:
            response = await client.get(path, params=clean_params)
    except httpx.TimeoutException:
        return _result(success=False, error="The Odds API request timed out.", request_sent=True)
    except httpx.HTTPError:
        return _result(success=False, error="Could not connect to The Odds API.", request_sent=True)

    retrieved_at = datetime.now(timezone.utc).isoformat()
    quota = _quota_headers(response.headers)
    if any(value is not None for value in quota.values()):
        _LAST_QUOTA_REFRESHED_AT = datetime.now(timezone.utc)
    if quota.get("remaining") is not None:
        _LAST_KNOWN_QUOTA_REMAINING = quota["remaining"]
    if quota.get("used") is not None:
        _LAST_KNOWN_QUOTA_USED = quota["used"]
    if quota.get("last_cost") is not None:
        _LAST_KNOWN_QUOTA_LAST_COST = quota["last_cost"]
    if response.status_code == 401:
        return _result(
            success=False, error="The Odds API rejected the configured key (HTTP 401).",
            retrieved_at=retrieved_at, quota=quota, request_sent=True,
        )
    if response.status_code == 403:
        return _result(
            success=False, error="The Odds API denied access to this endpoint or data tier (HTTP 403).",
            retrieved_at=retrieved_at, quota=quota, request_sent=True,
        )
    if response.status_code == 429:
        return _result(
            success=False, error="The Odds API quota or rate limit was reached (HTTP 429).",
            retrieved_at=retrieved_at, quota=quota, request_sent=True,
        )
    if response.status_code >= 400:
        return _result(
            success=False, error=f"The Odds API returned HTTP {response.status_code}.",
            retrieved_at=retrieved_at, quota=quota, request_sent=True,
        )
    try:
        payload = response.json()
    except ValueError:
        return _result(
            success=False, error="The Odds API returned invalid JSON.",
            retrieved_at=retrieved_at, quota=quota, request_sent=True,
        )
    if not isinstance(payload, (dict, list)):
        return _result(
            success=False, error="The Odds API returned an unexpected response shape.",
            retrieved_at=retrieved_at, quota=quota, request_sent=True,
        )
    return _result(
        success=True, data=payload, retrieved_at=retrieved_at, quota=quota, request_sent=True,
    )


@mcp.tool()
async def get_the_odds_api_soccer_sports(include_inactive: bool = False) -> dict[str, Any]:
    """List soccer competitions supported by The Odds API.

    The sports catalogue endpoint does not consume monthly odds credits.
    """
    params = {"all": "true"} if include_inactive else {}
    result = await _get("/sports", params)
    if not result.get("success"):
        return result
    rows = result.get("data")
    if not isinstance(rows, list):
        return _result(
            success=False, error="The Odds API sports catalogue was not a list.",
            retrieved_at=result.get("retrieved_at"), quota=result.get("quota"),
        )
    result["data"] = [
        row for row in rows
        if isinstance(row, dict) and str(row.get("group", "")).casefold() == "soccer"
    ]
    result["results"] = len(result["data"])
    return result


@mcp.tool()
async def get_the_odds_api_soccer_odds(
    sport_key: str,
    regions: str = "eu",
    markets: str = "h2h,totals",
    bookmakers: str | None = None,
) -> dict[str, Any]:
    """Get upcoming/live soccer odds from The Odds API without using API-Football.

    sport_key must be an exact soccer key returned by
    get_the_odds_api_soccer_sports (for example, soccer_epl).
    Default request cost is 2 credits: h2h + totals in one region.
    Each returned event retains provider event ID, teams, kickoff, bookmaker,
    market, outcome, and update timestamps. This tool does not place bets,
    match events to API-Football fixtures, or write to the prediction journal.
    """
    if not isinstance(sport_key, str) or not sport_key.startswith("soccer_") or len(sport_key) > 80:
        return _result(success=False, error="sport_key must be an exact soccer_* key from the provider catalogue.")

    market_items = [item.strip().lower() for item in markets.split(",") if item.strip()]
    if not market_items or len(set(market_items)) != len(market_items) or any(
        item not in _ALLOWED_MARKETS for item in market_items
    ):
        return _result(success=False, error="markets must be a comma-separated unique list of h2h, spreads, totals.")

    params: dict[str, Any] = {
        "markets": ",".join(market_items),
        "oddsFormat": "decimal",
        "dateFormat": "iso",
    }
    if bookmakers is not None:
        bookmaker_items = [item.strip().lower() for item in bookmakers.split(",") if item.strip()]
        if (
            not bookmaker_items
            or len(bookmaker_items) > 20
            or any(not _BOOKMAKER_RE.fullmatch(item) for item in bookmaker_items)
        ):
            return _result(success=False, error="bookmakers must contain 1..20 comma-separated provider keys.")
        params["bookmakers"] = ",".join(bookmaker_items)
    else:
        region_items = [item.strip().lower() for item in regions.split(",") if item.strip()]
        if (
            not region_items
            or len(set(region_items)) != len(region_items)
            or any(item not in _ALLOWED_REGIONS for item in region_items)
        ):
            return _result(success=False, error="regions must be a unique comma-separated list from au, eu, uk, us, us2.")
        params["regions"] = ",".join(region_items)

    return await _get(f"/sports/{sport_key}/odds", params)


@mcp.tool()
async def get_the_odds_api_soccer_event_odds(
    sport_key: str,
    event_id: str,
    regions: str = "eu",
    markets: str = "btts,double_chance,team_totals,alternate_totals,alternate_team_totals,alternate_spreads,spreads",
    bookmakers: str | None = None,
) -> dict[str, Any]:
    """Get event-specific soccer markets from The Odds API.

    Additional markets are requested one event at a time. Provider quota is
    charged only for unique markets actually returned, per region. Coverage is
    bookmaker/event dependent; missing markets are normal and are never filled
    with fabricated or cross-bookmaker prices.
    """
    if not isinstance(sport_key, str) or not sport_key.startswith("soccer_") or len(sport_key) > 80:
        return _result(success=False, error="sport_key must be an exact soccer_* key from the provider catalogue.")
    if not isinstance(event_id, str) or not _EVENT_ID_RE.fullmatch(event_id) or len(event_id) > 128:
        return _result(success=False, error="event_id must be a non-empty provider event ID.")
    market_items = [item.strip().lower() for item in markets.split(",") if item.strip()]
    if not market_items or len(set(market_items)) != len(market_items) or any(
        item not in _ALLOWED_EVENT_MARKETS for item in market_items
    ):
        return _result(
            success=False,
            error="markets must be a unique comma-separated list of supported event market keys.",
        )
    params: dict[str, Any] = {
        "markets": ",".join(market_items),
        "oddsFormat": "decimal",
        "dateFormat": "iso",
    }
    if bookmakers is not None:
        bookmaker_items = [item.strip().lower() for item in bookmakers.split(",") if item.strip()]
        if not bookmaker_items or len(bookmaker_items) > 20 or any(
            not _BOOKMAKER_RE.fullmatch(item) for item in bookmaker_items
        ):
            return _result(success=False, error="bookmakers must contain 1..20 comma-separated provider keys.")
        params["bookmakers"] = ",".join(bookmaker_items)
    else:
        region_items = [item.strip().lower() for item in regions.split(",") if item.strip()]
        if not region_items or len(set(region_items)) != len(region_items) or any(
            item not in _ALLOWED_REGIONS for item in region_items
        ):
            return _result(success=False, error="regions must be a unique comma-separated list from au, eu, uk, us, us2.")
        params["regions"] = ",".join(region_items)
    return await _get(f"/sports/{sport_key}/events/{event_id}/odds", params)


async def run_startup_smoke_test(*, include_events: bool = False) -> dict[str, Any]:
    """Run a bounded production smoke test: free catalogue + at most one h2h request.

    The odds request costs two provider credits in one region. The returned
    summary deliberately excludes raw event payloads and all credentials.
    """
    catalogue = await _get("/sports")
    if not catalogue.get("success"):
        return {
            "success": False,
            "stage": "catalogue",
            "error": catalogue.get("error", "Catalogue request failed."),
            "quota": catalogue.get("quota"),
        }

    rows = catalogue.get("data")
    if not isinstance(rows, list):
        return {"success": False, "stage": "catalogue", "error": "Unexpected catalogue shape."}

    soccer = [
        row for row in rows
        if isinstance(row, dict)
        and str(row.get("group", "")).casefold() == "soccer"
    ]
    active = [row for row in soccer if row.get("active") is not False]
    preferred = next(
        (row for row in active if row.get("key") == "soccer_epl"),
        active[0] if active else None,
    )
    if preferred is None or not isinstance(preferred.get("key"), str):
        return {
            "success": True,
            "stage": "catalogue_only",
            "soccer_competitions": len(soccer),
            "odds_check": "skipped_no_active_soccer_competition",
            "quota": catalogue.get("quota"),
        }

    sport_key = preferred["key"]
    odds = await _get(
        f"/sports/{sport_key}/odds",
        {
            "regions": "eu",
            "markets": "h2h,totals",
            "oddsFormat": "decimal",
            "dateFormat": "iso",
        },
    )
    if not odds.get("success"):
        return {
            "success": False,
            "stage": "odds",
            "soccer_competitions": len(soccer),
            "sport_key": sport_key,
            "error": odds.get("error", "Odds request failed."),
            "quota": odds.get("quota"),
        }

    events = odds.get("data")
    if not isinstance(events, list):
        return {
            "success": False,
            "stage": "odds",
            "sport_key": sport_key,
            "error": "Unexpected odds response shape.",
            "quota": odds.get("quota"),
        }

    bookmaker_keys: set[str] = set()
    market_counts: dict[str, int] = {"h2h": 0, "totals": 0}
    h2h_complete_market_count = 0
    totals_complete_line_count = 0
    totals_2_5_complete_line_count = 0
    totals_points: set[float] = set()
    for event in events:
        if not isinstance(event, dict):
            continue
        for bookmaker in event.get("bookmakers") or []:
            if not isinstance(bookmaker, dict):
                continue
            key = bookmaker.get("key")
            if isinstance(key, str):
                bookmaker_keys.add(key)
            for market in bookmaker.get("markets") or []:
                if not isinstance(market, dict) or market.get("key") not in market_counts:
                    continue
                market_key = market["key"]
                market_counts[market_key] += 1
                outcomes = market.get("outcomes") or []
                if market_key == "h2h":
                    names = {
                        str(item.get("name", "")).casefold()
                        for item in outcomes if isinstance(item, dict)
                    }
                    event_home = str(event.get("home_team", "")).casefold()
                    event_away = str(event.get("away_team", "")).casefold()
                    if event_home and event_away and {event_home, event_away, "draw"}.issubset(names):
                        h2h_complete_market_count += 1
                elif market_key == "totals":
                    by_point: dict[float, set[str]] = {}
                    for item in outcomes:
                        if not isinstance(item, dict):
                            continue
                        try:
                            point = float(item.get("point"))
                        except (TypeError, ValueError):
                            continue
                        by_point.setdefault(point, set()).add(str(item.get("name", "")).casefold())
                        totals_points.add(point)
                    for point, names in by_point.items():
                        if {"over", "under"}.issubset(names):
                            totals_complete_line_count += 1
                            if abs(point - 2.5) < 1e-9:
                                totals_2_5_complete_line_count += 1

    summary = {
        "success": True,
        "stage": "complete",
        "soccer_competitions": len(soccer),
        "sport_key": sport_key,
        "event_count": len(events),
        "bookmaker_count": len(bookmaker_keys),
        "bookmaker_keys": sorted(bookmaker_keys)[:20],
        "market_counts": market_counts,
        "h2h_complete_market_count": h2h_complete_market_count,
        "totals_complete_line_count": totals_complete_line_count,
        "totals_2_5_complete_line_count": totals_2_5_complete_line_count,
        "totals_points": sorted(totals_points),
        "quota": odds.get("quota"),
        "note": "One EU h2h + totals odds request was made; this normally costs two credits.",
    }
    if include_events:
        summary["_events"] = events
        summary["_odds_response"] = odds
    return summary
