"""Read-only Sportradar Soccer v4 adapter for fixtures and match statistics.

The adapter fails closed when SPORTRADAR_API_KEY is absent. It never falls
back to another provider and never exposes credentials.
"""
from __future__ import annotations

import asyncio
import os
import re
from datetime import date, datetime, timedelta, timezone
from typing import Any

import httpx

from server import mcp

BASE_URL = "https://api.sportradar.com/soccer"
TIMEOUT = 20.0
_EVENT_ID_RE = re.compile(r"^sr:sport_event:\d+$")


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


# Internal scan integration: Sportradar is the primary fixture/results source.
LEAGUE_NAME_MAP = {
    39: ("Premier League", "English Premier League"),
    140: ("La Liga", "LaLiga", "Primera Division", "Spanish La Liga"),
    135: ("Serie A", "Italian Serie A"),
    78: ("Bundesliga", "German Bundesliga"),
    61: ("Ligue 1", "Ligue 1 Uber Eats", "French Ligue 1"),
    2: ("UEFA Champions League", "Champions League"),
    3: ("UEFA Europa League", "Europa League"),
}


def _summary_rows(payload: dict[str, Any]) -> list[dict[str, Any]]:
    rows = payload.get("summaries") or payload.get("sport_events") or []
    return [row for row in rows if isinstance(row, dict)]



def _parse_provider_datetime(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)

def _result_row_from_summary(row: dict[str, Any]) -> dict[str, Any] | None:
    event = row.get("sport_event") or {}
    status = row.get("sport_event_status") or {}
    if str(status.get("status") or "").casefold() not in {"ended", "closed"}:
        return None
    competitors = event.get("competitors") or row.get("competitors") or []
    home = next((item for item in competitors if item.get("qualifier") == "home"), None)
    away = next((item for item in competitors if item.get("qualifier") == "away"), None)
    if not home or not away:
        return None
    score_basis = (
        "normal_time"
        if status.get("home_normaltime_score") is not None
        and status.get("away_normaltime_score") is not None
        else "provider_total"
    )
    try:
        home_raw = status.get("home_normaltime_score")
        away_raw = status.get("away_normaltime_score")
        home_score = int(home_raw if home_raw is not None else status.get("home_score"))
        away_score = int(away_raw if away_raw is not None else status.get("away_score"))
    except (TypeError, ValueError):
        return None
    if home_score < 0 or away_score < 0:
        return None
    stats_root = row.get("statistics") or {}
    stats_items = stats_root.get("competitors") or stats_root.get("competitor") or []
    stats_by_side = {
        item.get("qualifier"): item.get("statistics") or {}
        for item in stats_items if isinstance(item, dict)
    }
    hs, aws = stats_by_side.get("home", {}), stats_by_side.get("away", {})
    context = event.get("sport_event_context") or row.get("sport_event_context") or {}
    competition = context.get("competition") or {}
    return {
        "event_id": event.get("id"),
        "date": event.get("start_time") or event.get("scheduled"),
        "home": str(home.get("name") or ""),
        "away": str(away.get("name") or ""),
        "ft_home": str(home_score),
        "ft_away": str(away_score),
        "score_basis": score_basis,
        "home_shots": hs.get("shots_total"),
        "away_shots": aws.get("shots_total"),
        "home_target": hs.get("shots_on_target"),
        "away_target": aws.get("shots_on_target"),
        "home_fouls": hs.get("fouls"),
        "away_fouls": aws.get("fouls"),
        "home_corners": hs.get("corner_kicks"),
        "away_corners": aws.get("corner_kicks"),
        "home_yellow": hs.get("yellow_cards"),
        "away_yellow": aws.get("yellow_cards"),
        "home_red": hs.get("red_cards"),
        "away_red": aws.get("red_cards"),
        "competition_id": competition.get("id"),
        "competition": competition.get("name"),
    }


async def fetch_sportradar_scan(
    league_id: int | None, start_date: str, end_date: str, max_fixtures: int,
) -> dict[str, Any]:
    """Build the existing forecast-input contract from Sportradar feeds only."""
    try:
        start, end = date.fromisoformat(start_date), date.fromisoformat(end_date)
        if end < start or (end - start).days > 31 or not 1 <= int(max_fixtures) <= 100:
            raise ValueError
    except (TypeError, ValueError):
        return _result(success=False, status="INVALID_INPUT",
                       error="Use YYYY-MM-DD dates, a range of at most 31 days, and max_fixtures from 1 to 100.")
    if league_id is not None and league_id not in LEAGUE_NAME_MAP:
        return _result(success=False, status="UNSUPPORTED_LEAGUE",
                       error=f"No Sportradar competition mapping for league_id={league_id}.")
    if _access_config() is None:
        return _result(success=False, status="NOT_CONFIGURED",
                       error="SPORTRADAR_API_KEY is not configured or Sportradar access settings are invalid.")

    day_values = [(start + timedelta(days=offset)).isoformat()
                  for offset in range((end - start).days + 1)]
    semaphore = asyncio.Semaphore(5)

    async def bounded_get(path: str) -> dict[str, Any]:
        async with semaphore:
            return await _get_json(path)

    daily_results = await asyncio.gather(*(
        bounded_get(f"schedules/{day}/schedules.json") for day in day_values
    ))
    successful_days = [item for item in daily_results if item.get("success")]
    if not successful_days:
        first = next((item for item in daily_results if not item.get("success")), None)
        return _result(success=False, status=(first or {}).get("status", "NO_DATA"),
                       error=(first or {}).get("error", "No Sportradar daily schedules were available."))
    accepted_names = ({name.casefold() for name in LEAGUE_NAME_MAP[league_id]}
                      if league_id is not None else
                      {name.casefold() for names in LEAGUE_NAME_MAP.values() for name in names})
    upcoming: list[dict[str, Any]] = []
    for result in successful_days:
        for item in _schedule_rows(result.get("data") or {}):
            event = item.get("sport_event") or {}
            context = event.get("sport_event_context") or item.get("sport_event_context") or {}
            status = item.get("sport_event_status") or {}
            competition_data = context.get("competition") or {}
            competition_names = {str(competition_data.get("name") or "").casefold(), str(competition_data.get("alternative_name") or "").casefold()}
            if not (competition_names & accepted_names):
                continue
            kickoff = str(event.get("start_time") or "")
            if not kickoff or not (start.isoformat() <= kickoff[:10] <= end.isoformat()):
                continue
            try:
                kickoff_dt = _parse_provider_datetime(kickoff)
                if kickoff_dt is None or kickoff_dt <= datetime.now(timezone.utc):
                    continue
            except ValueError:
                continue
            if str(status.get("status") or "").casefold() in {
                "ended", "closed", "cancelled", "canceled", "abandoned", "postponed"
            }:
                continue
            home, away = _competitors(event)
            if not home or not away or not home.get("id") or not away.get("id"):
                continue
            upcoming.append(item)
# Daily feeds can overlap around provider corrections; keep one row per immutable SR event ID.
    upcoming_by_id = {
        str((item.get("sport_event") or {}).get("id")): item
        for item in upcoming
        if (item.get("sport_event") or {}).get("id")
    }
    upcoming = list(upcoming_by_id.values())
    upcoming.sort(key=lambda item: str((item.get("sport_event") or {}).get("start_time") or ""))
    upcoming = upcoming[:int(max_fixtures)]
    competitor_ids = sorted({
        str(team["id"])
        for item in upcoming
        for team in _competitors(item.get("sport_event") or {})
        if team and team.get("id")
    })
    history_results = await asyncio.gather(*(
        bounded_get(f"competitors/{competitor_id}/summaries.json")
        for competitor_id in competitor_ids
    ))
    histories: dict[str, list[dict[str, Any]]] = {}
    history_errors: dict[str, str] = {}
    for competitor_id, result in zip(competitor_ids, history_results):
        if not result.get("success"):
            histories[competitor_id] = []
            history_errors[competitor_id] = str(result.get("error") or result.get("status"))
            continue
        histories[competitor_id] = [
            converted for summary in _summary_rows(result.get("data") or {})
            if (converted := _result_row_from_summary(summary)) is not None
        ]

    from tools.open_matchday_provider import _form

    fixtures: list[dict[str, Any]] = []
    for item in upcoming:
        event = item.get("sport_event") or {}
        context = event.get("sport_event_context") or item.get("sport_event_context") or {}
        home, away = _competitors(event)
        home_id, away_id = str(home["id"]), str(away["id"])
        home_name, away_name = str(home.get("name") or ""), str(away.get("name") or "")
        kickoff = str(event.get("start_time") or "")
        kickoff_dt = _parse_provider_datetime(kickoff)
        if kickoff_dt is None:
            continue
        unique_rows: dict[str, dict[str, Any]] = {}
        for row in histories.get(home_id, []) + histories.get(away_id, []):
            row_date = str(row.get("date") or "")
            row_dt = _parse_provider_datetime(row_date)
            if row.get("event_id") and row_dt is not None and row_dt < kickoff_dt:
                unique_rows[str(row["event_id"])] = row
        prior = list(unique_rows.values())
        home_form, away_form = _form(home_name, prior), _form(away_name, prior)
        home_venue, away_venue = _form(home_name, prior, "home"), _form(away_name, prior, "away")
        model_home = home_venue if home_venue["matches_played"] >= 3 else home_form
        model_away = away_venue if away_venue["matches_played"] >= 3 else away_form
        competition = context.get("competition") or {}
        season = context.get("season") or {}
        competition_name = str(competition.get("name") or competition.get("alternative_name") or "Unknown competition")
        mapped_id = next((
            key for key, names in LEAGUE_NAME_MAP.items()
            if ({competition_name.casefold(), str(competition.get("alternative_name") or "").casefold()} & {name.casefold() for name in names})
        ), None)
        fixtures.append({
            "fixture": {
                "id": event.get("id"),
                "date": kickoff,
                "league": {"id": mapped_id, "name": competition_name, "season": season.get("year")},
                "teams": {
                    "home": {"id": home_id, "name": home_name},
                    "away": {"id": away_id, "name": away_name},
                    "home_name": home_name, "away_name": away_name,
                },
                "round": (context.get("round") or {}).get("name") or (context.get("round") or {}).get("number"),
            },
            "home_form": home_form, "away_form": away_form,
            "home_venue_form": home_venue, "away_venue_form": away_venue,
            "model_home_form": model_home, "model_away_form": model_away,
            "opponent_strengths": {},
            "opponent_strengths_as_of": kickoff,
            "source": "Sportradar Soccer API v4",
            "history_data_quality": {
                "home_history_available": home_id not in history_errors,
                "away_history_available": away_id not in history_errors,
                "home_history_error": history_errors.get(home_id),
                "away_history_error": history_errors.get(away_id),
            },
        })
    return _result(success=True, status="OK", data={
        "fixtures": fixtures,
        "fixtures_found_in_window": len(fixtures),
        "competitors_queried": len(competitor_ids),
        "history_errors": history_errors,
        "daily_schedule_errors": [
            item.get("error") for item in daily_results if not item.get("success")
        ],
        "data_limitations": [
            "Sportradar coverage and available team statistics vary by competition and access package.",
            "Competitor Summaries provide the latest 30 completed matches; match history is filtered before each fixture kickoff.",
            "Missing match statistics remain unavailable and are never filled with zero.",
            "This adapter does not provide xG; xG is not inferred from shots or goals.",
        ],
    })
