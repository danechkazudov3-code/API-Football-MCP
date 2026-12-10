"""Pre-match analysis using the approved Sportradar results source."""
from __future__ import annotations

import re
from datetime import date
from typing import Any

from server import mcp
from tools.poisson_model import forecast_from_recent_form
from tools.sportradar_provider import (
    LEAGUE_NAME_MAP,
    fetch_sportradar_scan,
    get_sportradar_match_summary,
)


def _mapped_league_id(competition_name: str) -> int | None:
    target = competition_name.casefold()
    return next(
        (league_id for league_id, names in LEAGUE_NAME_MAP.items()
         if target in {name.casefold() for name in names}),
        None,
    )


def _head_to_head(home_name: str, away_name: str, rows: list[dict[str, Any]]) -> dict[str, Any]:
    unique: dict[str, dict[str, Any]] = {}
    for row in rows:
        home, away = str(row.get("home") or ""), str(row.get("away") or "")
        if {home.casefold(), away.casefold()} != {home_name.casefold(), away_name.casefold()}:
            continue
        if row.get("event_id"):
            unique[str(row["event_id"])] = row
    matches = sorted(unique.values(), key=lambda row: str(row.get("date") or ""), reverse=True)
    home_wins = draws = away_wins = 0
    for row in matches:
        try:
            hg, ag = int(row["ft_home"]), int(row["ft_away"])
        except (KeyError, TypeError, ValueError):
            continue
        home_is_current_home = str(row.get("home") or "").casefold() == home_name.casefold()
        current_home_goals, current_away_goals = (hg, ag) if home_is_current_home else (ag, hg)
        if current_home_goals > current_away_goals:
            home_wins += 1
        elif current_home_goals < current_away_goals:
            away_wins += 1
        else:
            draws += 1
    return {
        "available": bool(matches),
        "matches_played": len(matches),
        "home_team_wins": home_wins,
        "draws": draws,
        "away_team_wins": away_wins,
        "matches": matches[:10],
        "source": "Sportradar Competitor Summaries",
    }


@mcp.tool()
async def analyze_match(fixture_id: str) -> dict[str, Any]:
    """Analyze an upcoming match by Sportradar event ID (sr:sport_event:<id>).

    API-Football numeric fixture IDs are intentionally rejected. Results and
    recent form are sourced from Sportradar; no substitute results provider is used.
    """
    if not isinstance(fixture_id, str) or not re.fullmatch(r"sr:sport_event:\d+", fixture_id):
        return {
            "success": False,
            "status": "SOURCE_MIGRATION_REQUIRED",
            "stage": "input_validation",
            "error": (
                "Use a Sportradar event ID in the form sr:sport_event:<id>. "
                "API-Football numeric fixture IDs are no longer accepted for match analysis."
            ),
            "data_source": "Sportradar",
        }

    summary = await get_sportradar_match_summary(fixture_id)
    if not summary.get("success"):
        return {
            "success": False,
            "status": summary.get("status", "PROVIDER_ERROR"),
            "stage": "match_lookup",
            "error": summary.get("error", "Sportradar match summary is unavailable."),
            "data_source": "Sportradar",
        }

    data = summary.get("data") or {}
    event = data.get("event") or {}
    competition = event.get("competition") or data.get("competition") or {}
    kickoff = str(event.get("start_time") or "")
    try:
        match_day = date.fromisoformat(kickoff[:10])
    except ValueError:
        return {
            "success": False,
            "status": "INVALID_PROVIDER_DATA",
            "stage": "match_lookup",
            "error": "Sportradar event has no valid kickoff date.",
            "data_source": "Sportradar",
        }
    league_name = str(competition.get("name") or "")
    league_id = _mapped_league_id(league_name)
    if league_id is None:
        return {
            "success": False,
            "status": "UNSUPPORTED_LEAGUE",
            "stage": "match_lookup",
            "error": f"No approved Sportradar competition mapping for {league_name or 'unknown competition'}.",
            "data_source": "Sportradar",
        }

    scan = await fetch_sportradar_scan(
        league_id, match_day.isoformat(), match_day.isoformat(), 100
    )
    if not scan.get("success"):
        return {
            "success": False,
            "status": scan.get("status", "PROVIDER_ERROR"),
            "stage": "recent_form",
            "error": scan.get("error", "Sportradar competitor summaries are unavailable."),
            "data_source": "Sportradar",
        }
    entries = (scan.get("data") or {}).get("fixtures") or []
    entry = next(
        (item for item in entries
         if str((item.get("fixture") or {}).get("id") or "") == fixture_id),
        None,
    )
    if entry is None:
        return {
            "success": False,
            "status": "NOT_FOUND_OR_NOT_UPCOMING",
            "stage": "recent_form",
            "error": "The event is not in the upcoming Sportradar schedule for its kickoff date.",
            "data_source": "Sportradar",
        }

    home_form = entry.get("home_form") or {}
    away_form = entry.get("away_form") or {}
    model_home = entry.get("model_home_form") or home_form
    model_away = entry.get("model_away_form") or away_form
    forecast = forecast_from_recent_form(model_home, model_away)
    fixture = entry.get("fixture") or {}
    teams = fixture.get("teams") or {}
    home_name = str((teams.get("home") or {}).get("name") or "")
    away_name = str((teams.get("away") or {}).get("name") or "")
    h2h_rows = (home_form.get("matches") or []) + (away_form.get("matches") or [])
    h2h = _head_to_head(home_name, away_name, h2h_rows)
    xg_status = "UNAVAILABLE"

    return {
        "success": True,
        "status": "ANALYZED" if forecast.get("available") else "INSUFFICIENT_DATA",
        "analysis_status": "COMPLETE" if forecast.get("available") else "PARTIAL",
        "data_source": "sportradar",
        "fixture": fixture,
        "match_resolution": {
            "source": "Sportradar Soccer API v4",
            "fixture_id": fixture_id,
            "kickoff": kickoff,
            "competition": league_name,
            "team_match_policy": "Sportradar event ID exact match",
        },
        "recent_form": {
            "home": home_form,
            "away": away_form,
            "venue_home": entry.get("home_venue_form"),
            "venue_away": entry.get("away_venue_form"),
        },
        "head_to_head": h2h,
        "injuries": {"available": False, "reason": "Not requested by this Sportradar integration."},
        "season_statistics": {
            "available": False,
            "reason": "Season-wide standings and team aggregates are not part of this current scan adapter.",
        },
        "match_statistics": data.get("team_statistics") or {
            "available": False, "reason": "No match statistics were supplied by the summary endpoint."
        },
        "xg_provider": {
            "provider": "StatZ",
            "status": xg_status,
            "available": False,
            "used_for_model": False,
            "reason": "No verified raw StatZ xG/xGA feed is currently available; no substitute provider is used.",
        },
        "model_inputs": {"home": model_home, "away": model_away},
        "forecast": forecast,
        "model_validated": False,
        "history_data_quality": entry.get("history_data_quality"),
        "data_limitations": (scan.get("data") or {}).get("data_limitations", []),
    }
