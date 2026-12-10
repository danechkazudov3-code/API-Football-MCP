"""Aggregated matchup-first analysis for a single football fixture."""
from __future__ import annotations

import asyncio
from datetime import datetime
from typing import Any

from api_client import api_request, _error_response
from server import mcp
from tools.poisson_model import (
    extract_team_rates,
    extract_league_goal_baseline,
    extract_standings_team_strengths,
    adjust_recent_form_for_opponents,
    forecast_from_recent_form,
)


FINISHED = {"FT", "AET", "PEN"}


def _summarize_team_form(team_id: int, team_name: str, result: dict[str, Any]) -> dict[str, Any]:
    """Summarize up to ten recent finished matches, including home/away splits."""
    if not result.get("success"):
        return {"available": False, "team": team_name, "error": result.get("error", "Could not load team form.")}

    matches = result.get("data") or []
    finished = [
        item for item in matches
        if item.get("fixture", {}).get("status", {}).get("short") in FINISHED
    ]
    finished.sort(key=lambda item: item.get("fixture", {}).get("date") or "")

    summary: list[dict[str, Any]] = []
    splits: dict[str, list[dict[str, Any]]] = {"home": [], "away": []}
    wins = draws = losses = goals_for = goals_against = 0

    for item in finished:
        teams = item.get("teams") or {}
        home, away = teams.get("home") or {}, teams.get("away") or {}
        goals = item.get("goals") or {}
        hg, ag = goals.get("home"), goals.get("away")
        if hg is None or ag is None:
            continue

        if home.get("id") == team_id:
            scored, conceded, opponent, opponent_id, venue = hg, ag, away.get("name"), away.get("id"), "home"
        elif away.get("id") == team_id:
            scored, conceded, opponent, opponent_id, venue = ag, hg, home.get("name"), home.get("id"), "away"
        else:
            continue

        if scored > conceded:
            outcome = "W"
            wins += 1
        elif scored == conceded:
            outcome = "D"
            draws += 1
        else:
            outcome = "L"
            losses += 1

        goals_for += scored
        goals_against += conceded
        match_row = {
            "date": item.get("fixture", {}).get("date"),
            "opponent": opponent, "opponent_id": opponent_id,
            "venue": venue, "score": f"{scored}-{conceded}",
            "result": outcome, "scored": scored, "conceded": conceded,
        }
        splits[venue].append(match_row)
        summary.append(match_row)

    def split_summary(rows: list[dict[str, Any]]) -> dict[str, Any]:
        count = len(rows)
        return {
            "available": count > 0,
            "matches_played": count,
            "wins": sum(row["result"] == "W" for row in rows),
            "draws": sum(row["result"] == "D" for row in rows),
            "losses": sum(row["result"] == "L" for row in rows),
            "average_goals_scored": round(sum(row["scored"] for row in rows) / count, 2) if count else None,
            "average_goals_conceded": round(sum(row["conceded"] for row in rows) / count, 2) if count else None,
            "form": "".join(row["result"] for row in rows),
            "matches": rows,
        }

    count = len(summary)
    return {
        "available": count > 0,
        "team": team_name,
        "matches_played": count,
        "form": "".join(item["result"] for item in summary),
        "wins": wins,
        "draws": draws,
        "losses": losses,
        "goals_scored": goals_for,
        "goals_conceded": goals_against,
        "average_goals_scored": round(goals_for / count, 2) if count else None,
        "average_goals_conceded": round(goals_against / count, 2) if count else None,
        "venue_splits": {
            "home": split_summary(splits["home"]),
            "away": split_summary(splits["away"]),
        },
        "matches": summary,
    }


def _summarize_head_to_head(result: dict[str, Any], home_team_id: int, away_team_id: int) -> dict[str, Any]:
    if not result.get("success"):
        return {"available": False, "error": result.get("error", "Head-to-head data unavailable.")}
    rows = [
        item for item in (result.get("data") or [])
        if item.get("fixture", {}).get("status", {}).get("short") in FINISHED
    ]
    rows.sort(key=lambda item: item.get("fixture", {}).get("date") or "", reverse=True)
    matches = []
    home_wins = draws = away_wins = 0
    for item in rows[:5]:
        teams, goals = item.get("teams") or {}, item.get("goals") or {}
        home, away = teams.get("home") or {}, teams.get("away") or {}
        hg, ag = goals.get("home"), goals.get("away")
        if hg is None or ag is None:
            continue
        current_home_goals = hg if home.get("id") == home_team_id else ag
        current_away_goals = ag if away.get("id") == away_team_id else hg
        if current_home_goals > current_away_goals:
            home_wins += 1
        elif current_home_goals == current_away_goals:
            draws += 1
        else:
            away_wins += 1
        matches.append({
            "date": (item.get("fixture") or {}).get("date"),
            "home": home.get("name"), "away": away.get("name"),
            "score": f"{hg}-{ag}",
        })
    return {
        "available": bool(matches),
        "matches_played": len(matches),
        "current_home_team_wins": home_wins,
        "draws": draws,
        "current_away_team_wins": away_wins,
        "matches": matches,
        "note": "Historical H2H is contextual evidence, not the primary form signal.",
    }


def _summarize_injuries(result: dict[str, Any]) -> dict[str, Any]:
    if not result.get("success"):
        return {"available": False, "error": result.get("error", "Injury data unavailable.")}
    rows = result.get("data") or []
    items = []
    for row in rows:
        player = row.get("player") or {}
        team = row.get("team") or {}
        items.append({
            "player": player.get("name"),
            "team": team.get("name"),
            "type": row.get("type"),
            "reason": row.get("reason"),
        })
    return {"available": True, "count": len(items), "items": items}


def _season_for_fixture(date_value: str | None) -> int | None:
    """API-Football season year: season starts in July."""
    if not date_value:
        return None
    try:
        kickoff = datetime.fromisoformat(date_value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return kickoff.year if kickoff.month >= 7 else kickoff.year - 1


@mcp.tool()
async def analyze_match(fixture_id: int) -> dict[str, Any]:
    """Deprecated: API-Football fixture analysis is disabled by source policy.

    Use predict_match_by_names for a name-resolved forecast or
    get_sportradar_match_summary with an exact Sportradar event ID.
    """
    return {
        "success": False,
        "status": "SOURCE_NOT_APPROVED",
        "stage": "source_policy",
        "error": (
            "API-Football is not an approved source for fixtures, results, or match statistics. "
            "No request was sent."
        ),
        "replacement_tools": ["predict_match_by_names", "scan_best_bets", "get_sportradar_match_summary"],
        "received_fixture_id": fixture_id,
    }
