"""Read-only Sportradar Soccer v4 adapter for fixtures and match statistics.

The adapter fails closed when SPORTRADAR_API_KEY is absent. It never falls
back to another provider and never exposes credentials.
"""
from __future__ import annotations

import os
import re
from datetime import date, datetime, timezone
from typing import Any

import httpx

from server import mcp

BASE_URL = "https://api.sportradar.com/soccer"
TIMEOUT = 20.0
_EVENT_ID_RE = re.compile(r"^sr:sport_event:\\d+$")


def _result(*, success: bool, data: Any = None, status: str, error: str | None = None) -> dict[str, Any]:
    value: dict[str, Any] = {
        "success": success,
        "source": "Sportradar Soccer API v4",
        "status": status,
        "retrieved_at": datetime.now(timezone.utc).isoformat(),
        "data": data,
    }
    if error:
        value["error"] = error
    return value


def _access_config() -> tuple[str, str, str] | None:
    key = os.getenv("SPORTRADAR_API_KEY", "").strip()
    if not key:
        return None
    access_level = os.getenv("SPORTRADAR_ACCESS_LEVEL", "trial").strip().lower()
    language = os.getenv("SPORTRADAR_LANGUAGE", "en").strip().lower()
    if access_level not in {"trial", "production"} or not re.fullmatch(r"[a-z]{2,3}", language):
        return None
    return key, access_level, language


async def _get_json(feed_path: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
    config = _access_config()
    if config is None:
        if not os.getenv("SPORTRADAR_API_KEY", "").strip():
            return _result(success=False, status="NOT_CONFIGURED", error="SPORTRADAR_API_KEY is not configured.")
        return _result(success=False, status="INVALID_CONFIGURATION", error="Check SPORTRADAR_ACCESS_LEVEL and SPORTRADAR_LANGUAGE.")
    key, access_level, language = config
    url = f"{BASE_URL}/{access_level}/v4/{language}/{feed_path.lstrip('/')}"
    try:
        async with httpx.AsyncClient(timeout=TIMEOUT, headers={"x-api-key": key, "Accept": "application/json"}) as client:
            response = await client.get(url, params=params or {})
    except httpx.TimeoutException:
        return _result(success=False, status="TIMEOUT", error="Sportradar request timed out.")
    except httpx.HTTPError:
        return _result(success=False, status="CONNECTION_ERROR", error="Could not connect to Sportradar.")
    if response.status_code in {401, 403}:
        return _result(success=False, status="AUTH_ERROR", error=f"Sportradar rejected access (HTTP {response.status_code}).")
    if response.status_code == 404:
        return _result(success=False, status="NOT_FOUND", error="Sportradar feed or event was not found.")
    if response.status_code == 429:
        return _result(success=False, status="RATE_LIMITED", error="Sportradar rate limit was reached.")
    if response.status_code >= 400:
        return _result(success=False, status="HTTP_ERROR", error=f"Sportradar returned HTTP {response.status_code}.")
    try:
        payload = response.json()
    except ValueError:
        return _result(success=False, status="INVALID_JSON", error="Sportradar returned invalid JSON.")
    if not isinstance(payload, dict):
        return _result(success=False, status="INVALID_RESPONSE", error="Sportradar returned an unexpected response shape.")
    return _result(success=True, status="OK", data=payload)


def _competitors(row: dict[str, Any]) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    competitors = row.get("competitors") or []
    home = next((item for item in competitors if item.get("qualifier") == "home"), None)
    away = next((item for item in competitors if item.get("qualifier") == "away"), None)
    return home, away


def _normalize_event(row: dict[str, Any]) -> dict[str, Any]:
    event = row.get("sport_event") or {}
    context = row.get("sport_event_context") or {}
    status = row.get("sport_event_status") or {}
    home, away = _competitors(event)
    competition = context.get("competition") or {}
    return {
        "event_id": event.get("id"),
        "start_time": event.get("start_time"),
        "start_time_confirmed": event.get("start_time_confirmed"),
        "competition": {"id": competition.get("id"), "name": competition.get("name")},
        "home": {"id": home.get("id"), "name": home.get("name")} if home else None,
        "away": {"id": away.get("id"), "name": away.get("name")} if away else None,
        "status": status.get("status"),
        "match_status": status.get("match_status"),
        "home_score": status.get("home_score"),
        "away_score": status.get("away_score"),
        "coverage": event.get("coverage"),
    }


def _schedule_rows(payload: dict[str, Any]) -> list[dict[str, Any]]:
    rows = payload.get("schedules")
    if not isinstance(rows, list):
        rows = payload.get("sport_events")
    if not isinstance(rows, list):
        return []
    return [row for row in rows if isinstance(row, dict)]


@mcp.tool()
async def get_sportradar_daily_schedule(match_date: str) -> dict[str, Any]:
    """Get Sportradar's daily soccer schedule (all competitions) for YYYY-MM-DD."""
    try:
        parsed = date.fromisoformat(match_date)
        if parsed.isoformat() != match_date:
            raise ValueError
    except (TypeError, ValueError):
        return _result(success=False, status="INVALID_DATE", error="match_date must use YYYY-MM-DD.")
    result = await _get_json(f"schedules/{match_date}/schedules.json")
    if not result.get("success"):
        return result
    rows = _schedule_rows(result.get("data") or {})
    events = [_normalize_event(row) for row in rows]
    return _result(success=True, status="OK", data={"date": match_date, "events": events, "event_count": len(events)})


@mcp.tool()
async def get_sportradar_match_summary(sport_event_id: str) -> dict[str, Any]:
    """Get Sportradar match result and basic team/player statistics by exact SR event ID."""
    if not isinstance(sport_event_id, str) or not _EVENT_ID_RE.fullmatch(sport_event_id):
        return _result(success=False, status="INVALID_EVENT_ID", error="sport_event_id must look like sr:sport_event:123456.")
    result = await _get_json(f"sport_events/{sport_event_id}/summary.json")
    if not result.get("success"):
        return result
    payload = result.get("data") or {}
    event = payload.get("sport_event") or {}
    context = payload.get("sport_event_context") or {}
    status = payload.get("sport_event_status") or {}
    statistics = payload.get("statistics") or {}
    competitors = statistics.get("competitors") or []
    team_statistics = []
    for item in competitors:
        if not isinstance(item, dict):
            continue
        team_statistics.append({
            "competitor_id": item.get("id"),
            "name": item.get("name"),
            "qualifier": item.get("qualifier"),
            "statistics": item.get("statistics") or {},
        })
    return _result(success=True, status="OK", data={
        "event": _normalize_event({
            "sport_event": event,
            "sport_event_context": context,
            "sport_event_status": status,
        }),
        "team_statistics": team_statistics,
        "player_statistics_available": bool(statistics.get("players")),
        "provider_payload": payload,
    })
