"""MCP workflow for live match state, live statistics and in-play odds."""
from __future__ import annotations
import asyncio
from typing import Any
from api_client import api_request
from server import mcp
from tools.analyzer import analyze_match
from tools.live_model import estimate_remaining_goal_rates, derive_live_probabilities
from tools.prediction import evaluate_candidate, select_primary_candidate
from tools.recommendation import extract_best_prices


LIVE_STATUSES = {"1H", "HT", "2H", "ET", "BT", "LIVE"}


def _number(value: Any) -> float:
    if value is None:
        return 0.0
    try:
        return float(str(value).replace("%", "").strip())
    except (TypeError, ValueError):
        return 0.0


def _live_stats(response: dict[str, Any], home_id: int, away_id: int) -> dict[str, float]:
    values = {
        home_id: {"shots": 0.0, "sot": 0.0},
        away_id: {"shots": 0.0, "sot": 0.0},
    }
    if not response.get("success"):
        return {"shots_home": 0, "shots_away": 0, "sot_home": 0, "sot_away": 0}
    for team_stats in response.get("data") or []:
        team_id = (team_stats.get("team") or {}).get("id")
        if team_id not in values:
            continue
        for stat in team_stats.get("statistics") or []:
            name = str(stat.get("type") or "").lower()
            if name == "total shots":
                values[team_id]["shots"] = _number(stat.get("value"))
            elif name in {"shots on goal", "shots on target"}:
                values[team_id]["sot"] = _number(stat.get("value"))
    return {
        "shots_home": values[home_id]["shots"], "shots_away": values[away_id]["shots"],
        "sot_home": values[home_id]["sot"], "sot_away": values[away_id]["sot"],
    }


def _red_cards(response: dict[str, Any], home_id: int, away_id: int) -> tuple[int, int]:
    home_red = away_red = 0
    if not response.get("success"):
        return home_red, away_red
    for event in response.get("data") or []:
        if str(event.get("type") or "").lower() != "card":
            continue
        detail = str(event.get("detail") or "").lower()
        if "red" not in detail and "second yellow" not in detail:
            continue
        team_id = (event.get("team") or {}).get("id")
        if team_id == home_id:
            home_red += 1
        elif team_id == away_id:
            away_red += 1
    return home_red, away_red


@mcp.tool()
async def predict_live_match_bet(fixture_id: int) -> dict[str, Any]:
    """Deprecated: live predictions require approved Sportradar live data and verified in-play odds."""
    return {
        "success": False,
        "mode": "LIVE",
        "status": "SOURCE_NOT_APPROVED",
        "stage": "source_policy",
        "live_data_source": "UNAVAILABLE",
        "error": (
            "The legacy live workflow used API-Football match statistics, events and live odds. "
            "That provider is not approved for live match data. Sportradar live coverage and "
            "The Odds API in-play market availability have not yet been verified. No provider request was sent."
        ),
        "received_fixture_id": fixture_id,
        "replacement_tools": ["get_sportradar_match_summary"],
    }
