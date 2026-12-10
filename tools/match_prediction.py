"""Resolve an upcoming fixture by team names using the approved results source."""
from __future__ import annotations

import re
import unicodedata
from datetime import date, datetime, timedelta, timezone
from typing import Any

from server import mcp
from tools.open_matchday_provider import fetch_open_matchday_scan


def _normalize_name(value: str) -> str:
    """Normalize accents and punctuation for conservative exact team matching."""
    folded = unicodedata.normalize("NFKD", str(value).casefold())
    ascii_text = "".join(ch for ch in folded if not unicodedata.combining(ch))
    return re.sub(r"[^a-z0-9]+", "", ascii_text)


def _teams(entry: dict[str, Any]) -> tuple[str, str]:
    teams = (entry.get("fixture") or {}).get("teams") or {}
    home = teams.get("home") or {}
    away = teams.get("away") or {}
    return str(home.get("name") or teams.get("home_name") or ""), str(
        away.get("name") or teams.get("away_name") or ""
    )


@mcp.tool()
async def predict_match_by_names(
    home_team: str,
    away_team: str,
    match_date: str | None = None,
) -> dict[str, Any]:
    """Resolve and forecast a fixture using Sportradar first and a labelled temporary fallback.

    Fixture/results discovery never uses API-Football. The Odds API is used for
    bookmaker prices; its free-quota guard can return no current prices without
    suppressing the model's NO_BET or INSUFFICIENT_DATA output.
    """
    home_query = home_team.strip() if isinstance(home_team, str) else ""
    away_query = away_team.strip() if isinstance(away_team, str) else ""
    if len(home_query) < 3 or len(away_query) < 3:
        return {
            "success": False, "status": "INSUFFICIENT_DATA", "stage": "input_validation",
            "error": "home_team and away_team must each contain at least 3 characters.",
        }
    try:
        start = date.fromisoformat(match_date) if match_date else datetime.now(timezone.utc).date()
        end = start if match_date else start + timedelta(days=7)
    except (TypeError, ValueError):
        return {
            "success": False, "status": "INSUFFICIENT_DATA", "stage": "input_validation",
            "error": "match_date must use YYYY-MM-DD.",
        }

    source_result = await fetch_open_matchday_scan(
        None, start.isoformat(), end.isoformat(), max_fixtures=100
    )
    if not source_result.get("success"):
        return {
            "success": False,
            "status": "INSUFFICIENT_DATA",
            "stage": "fixture_discovery",
            "error": source_result.get("error", "The configured results source is unavailable."),
            "data_source": source_result.get("source"),
            "source_status": source_result.get("status"),
            "fallback_reason": source_result.get("fallback_reason"),
        }

    home_key, away_key = _normalize_name(home_query), _normalize_name(away_query)
    matches = []
    for entry in source_result.get("fixtures") or []:
        home, away = _teams(entry)
        fixture_date = str((entry.get("fixture") or {}).get("date") or "")[:10]
        if (
            _normalize_name(home) == home_key
            and _normalize_name(away) == away_key
            and (not match_date or fixture_date == match_date)
        ):
            matches.append(entry)

    source_name = str(source_result.get("source") or "Open-Matchday")
    if not matches:
        return {
            "success": True,
            "status": "INSUFFICIENT_DATA",
            "stage": "fixture_resolution",
            "data_source": source_name,
            "fallback_reason": source_result.get("fallback_reason"),
            "reason": "No exact upcoming home/away fixture matched the requested teams and date.",
            "resolved_teams": {"home": home_query, "away": away_query},
            "match_date_filter": match_date,
        }
    if len(matches) > 1:
        return {
            "success": True,
            "status": "INSUFFICIENT_DATA",
            "stage": "fixture_resolution",
            "data_source": source_name,
            "fallback_reason": source_result.get("fallback_reason"),
            "candidate_fixtures": [
                {"fixture": item.get("fixture"), "source": item.get("source") or source_name}
                for item in matches[:10]
            ],
            "reason": "More than one exact upcoming fixture matched. No fixture was selected automatically.",
        }

    from tools.scanner import _format_source_result

    selected = matches[0]
    formatted = await _format_source_result(
        {
            **source_result,
            "fixtures": [selected],
            "fixtures_found_in_window": 1,
        },
        start,
        end,
        "UTC",
    )
    predictions = formatted.get("all_matches") or []
    if not predictions:
        return {
            "success": False,
            "status": "INSUFFICIENT_DATA",
            "stage": "forecast",
            "data_source": formatted.get("data_source") or source_name,
            "error": "The selected fixture did not produce a forecast report.",
        }
    prediction = predictions[0]
    fixture = selected.get("fixture") or {}
    league = fixture.get("league") or {}
    home, away = _teams(selected)
    return {
        "success": prediction.get("success", False),
        "status": prediction.get("status", "INSUFFICIENT_DATA"),
        "match_resolution": {
            "fixture_id": fixture.get("id"),
            "kickoff": fixture.get("date"),
            "home_team": home,
            "away_team": away,
            "league": league.get("name"),
            "league_id": league.get("id"),
            "source": selected.get("source") or source_name,
            "team_match_policy": "exact normalized home/away names",
        },
        "prediction": prediction,
        "odds_workflow": {
            "automatic": True,
            "source": prediction.get("odds_source") or "The Odds API",
            "retrieved_at": prediction.get("odds_retrieved_at"),
            "available": prediction.get("odds_available", False),
            "bookmaker_policy": "one provider per quote; no cross-provider mixing",
            "quota": formatted.get("odds_provider_usage"),
        },
        "data_source": formatted.get("data_source") or source_name,
        "fallback_reason": formatted.get("fallback_reason"),
        "journal": formatted.get("journal"),
        "warning": formatted.get("warning"),
    }
