"""Resolve a fixture from team names and run the automatic odds-backed forecast."""

from __future__ import annotations

import re
import unicodedata
from datetime import date
from typing import Any

from api_client import api_request
from server import mcp
from tools.recommendation import predict_match_bet


def _normalize_name(value: str) -> str:
    """Normalize accents and punctuation for conservative team-name matching."""
    folded = unicodedata.normalize("NFKD", str(value).casefold())
    ascii_text = "".join(ch for ch in folded if not unicodedata.combining(ch))
    return re.sub(r"[^a-z0-9]+", "", ascii_text)


def _team_candidates(response: dict[str, Any], requested_name: str) -> list[dict[str, Any]]:
    """Return unique exact/contained team matches; never choose between ties."""
    if not response.get("success"):
        return []
    query = _normalize_name(requested_name)
    found: dict[int, dict[str, Any]] = {}
    for item in response.get("data") or []:
        team = item.get("team") or item
        team_id = team.get("id")
        name = team.get("name")
        if not team_id or not name:
            continue
        normalized = _normalize_name(name)
        if normalized == query or query in normalized:
            found[int(team_id)] = {
                "id": int(team_id),
                "name": name,
                "country": team.get("country"),
            }
    candidates = list(found.values())
    exact = [item for item in candidates if _normalize_name(item["name"]) == query]
    return exact or candidates


def _fixture_summary(item: dict[str, Any]) -> dict[str, Any]:
    fixture = item.get("fixture") or {}
    teams = item.get("teams") or {}
    league = item.get("league") or {}
    home = teams.get("home") or {}
    away = teams.get("away") or {}
    return {
        "fixture_id": fixture.get("id"),
        "kickoff": fixture.get("date"),
        "status": (fixture.get("status") or {}).get("short"),
        "home_team": home.get("name"),
        "home_team_id": home.get("id"),
        "away_team": away.get("name"),
        "away_team_id": away.get("id"),
        "league": league.get("name"),
        "country": league.get("country"),
    }


@mcp.tool()
async def predict_match_by_names(
    home_team: str,
    away_team: str,
    match_date: str | None = None,
) -> dict[str, Any]:
    """Find an upcoming fixture by team names, fetch its bookmaker odds and forecast it.

    The Odds API is preferred for mapped leagues, selecting the best available
    complete bookmaker market. API-Football is an explicitly labelled fallback.
    If team or fixture resolution is ambiguous, this tool
    returns candidate matches instead of guessing.
    """
    home_query = home_team.strip() if isinstance(home_team, str) else ""
    away_query = away_team.strip() if isinstance(away_team, str) else ""
    if len(home_query) < 3 or len(away_query) < 3:
        return {
            "success": False,
            "status": "INSUFFICIENT_DATA",
            "stage": "input_validation",
            "error": "home_team and away_team must each contain at least 3 characters.",
        }
    if match_date:
        try:
            date.fromisoformat(match_date)
        except (TypeError, ValueError):
            return {
                "success": False,
                "status": "INSUFFICIENT_DATA",
                "stage": "input_validation",
                "error": "match_date must use YYYY-MM-DD.",
            }

    import asyncio

    home_response, away_response = await asyncio.gather(
        api_request("/teams", {"search": home_query}),
        api_request("/teams", {"search": away_query}),
    )
    home_candidates = _team_candidates(home_response, home_query)
    away_candidates = _team_candidates(away_response, away_query)

    if len(home_candidates) != 1 or len(away_candidates) != 1:
        return {
            "success": True,
            "status": "INSUFFICIENT_DATA",
            "stage": "team_resolution",
            "home_team_candidates": home_candidates[:10],
            "away_team_candidates": away_candidates[:10],
            "reason": (
                "Team names could not be resolved uniquely. No fixture or odds were selected."
            ),
        }

    home = home_candidates[0]
    away = away_candidates[0]
    fixtures_response = await api_request(
        "/fixtures",
        {"team": home["id"], "next": 30, "timezone": "UTC"},
    )
    if not fixtures_response.get("success"):
        return {
            "success": False,
            "status": "INSUFFICIENT_DATA",
            "stage": "fixture_search",
            "error": fixtures_response.get("error", "Could not retrieve upcoming fixtures."),
            "resolved_teams": {"home": home, "away": away},
        }

    matches = []
    for item in fixtures_response.get("data") or []:
        summary = _fixture_summary(item)
        if summary["home_team_id"] != home["id"] or summary["away_team_id"] != away["id"]:
            continue
        if match_date and (summary.get("kickoff") or "")[:10] != match_date:
            continue
        if summary.get("fixture_id"):
            matches.append((item, summary))

    if not matches:
        return {
            "success": True,
            "status": "INSUFFICIENT_DATA",
            "stage": "fixture_search",
            "resolved_teams": {"home": home, "away": away},
            "reason": "No matching upcoming fixture was found in the next 30 home-team fixtures.",
            "match_date_filter": match_date,
        }

    if len(matches) > 1:
        return {
            "success": True,
            "status": "INSUFFICIENT_DATA",
            "stage": "fixture_resolution",
            "resolved_teams": {"home": home, "away": away},
            "candidate_fixtures": [summary for _, summary in matches[:10]],
            "reason": "More than one upcoming fixture matches. No fixture was selected automatically.",
        }

    fixture, summary = matches[0]
    prediction = await predict_match_bet(int(summary["fixture_id"]))
    return {
        "success": prediction.get("success", False),
        "status": prediction.get("status", "INSUFFICIENT_DATA"),
        "match_resolution": {
            **summary,
            "source": "API-Football fixtures",
            "team_match_policy": "unique normalized name match",
        },
        "prediction": prediction,
        "odds_workflow": {
            "automatic": True,
            "source": prediction.get("odds_source"),
            "retrieved_at": prediction.get("odds_retrieved_at"),
            "available": prediction.get("odds_available", False),
            "bookmaker_policy": "The Odds API best complete bookmaker market; API-Football fallback explicitly labelled",
        },
        "warning": (
            "Forecast probabilities are experimental and not a validated profitable strategy. "
            "Check bookmaker, market, and quote timestamp before any decision."
        ),
    }
