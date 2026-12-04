"""Read the latest automatically collected compact PARI odds snapshot."""

from __future__ import annotations

import re
import unicodedata
from datetime import datetime, timezone
from typing import Any

import httpx

from server import mcp

SNAPSHOT_URL = (
    "https://raw.githubusercontent.com/danechkazudov3-code/"
    "API-Football-MCP/pari-live-data/snapshots/markets.json"
)
SOURCE = "SStats.net Pari.ru feed (third-party; experimental; scheduled snapshot)"
TIMEOUT = 15.0
MAX_SNAPSHOT_AGE_SECONDS = 45 * 60


def _normalise(value: str) -> str:
    ascii_value = unicodedata.normalize("NFKD", value).encode("ascii", "ignore").decode("ascii")
    return re.sub(r"[^a-z0-9]+", "", ascii_value.casefold())


def _parse_timestamp(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            return None
        return parsed.astimezone(timezone.utc)
    except (TypeError, ValueError, OverflowError):
        return None


async def _fetch_snapshot_index() -> dict[str, Any]:
    async with httpx.AsyncClient(timeout=TIMEOUT, follow_redirects=True) as client:
        response = await client.get(SNAPSHOT_URL, headers={"Cache-Control": "no-cache"})
        response.raise_for_status()
        payload = response.json()
    if not isinstance(payload, dict) or payload.get("index_version") != 1:
        raise ValueError("Invalid snapshot index schema.")
    return payload


def _match_filter(
    match: dict[str, Any],
    home_team: str | None,
    away_team: str | None,
    league: str | None,
    date: str | None,
    event_id: int | None,
) -> bool:
    if event_id is not None and str(match.get("event_id")) != str(event_id):
        return False
    if home_team and _normalise(home_team) not in _normalise(str(match.get("home_team", ""))):
        return False
    if away_team and _normalise(away_team) not in _normalise(str(match.get("away_team", ""))):
        return False
    if league and _normalise(league) not in _normalise(str(match.get("league", ""))):
        return False
    if date and str(match.get("kickoff", ""))[:10] != date:
        return False
    return True


@mcp.tool()
async def get_pari_odds_snapshot(
    home_team: str | None = None,
    away_team: str | None = None,
    league: str | None = None,
    date: str | None = None,
    event_id: int | None = None,
    limit: int = 20,
) -> dict[str, Any]:
    """Read current 1X2 and totals 2.5 quotes from the scheduled PARI snapshot.

    Filters are optional. Without filters, returns the next upcoming fixtures.
    Prices remain visible when history is inconsistent; market quality flags
    explain whether all outcomes match the latest recorded history values.
    """
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 50:
        return {
            "success": False,
            "source": SOURCE,
            "error": "limit must be an integer from 1 to 50.",
        }
    for value, label in ((home_team, "home_team"), (away_team, "away_team"), (league, "league")):
        if value is not None and (not isinstance(value, str) or not value.strip()):
            return {
                "success": False,
                "source": SOURCE,
                "error": f"{label} must be a non-empty string when supplied.",
            }
    if date is not None:
        try:
            datetime.strptime(date, "%Y-%m-%d")
        except (TypeError, ValueError):
            return {
                "success": False,
                "source": SOURCE,
                "error": "date must use YYYY-MM-DD format.",
            }

    try:
        snapshot = await _fetch_snapshot_index()
    except httpx.HTTPError:
        return {
            "success": False,
            "source": SOURCE,
            "error": "Unable to fetch the published PARI odds snapshot.",
        }
    except (ValueError, TypeError):
        return {
            "success": False,
            "source": SOURCE,
            "error": "The published PARI odds snapshot has an invalid format.",
        }

    now = datetime.now(timezone.utc)
    generated_at = _parse_timestamp(snapshot.get("generated_at"))
    age_seconds = int((now - generated_at).total_seconds()) if generated_at else None
    freshness = (
        "UNKNOWN" if age_seconds is None or age_seconds < 0
        else "FRESH" if age_seconds <= MAX_SNAPSHOT_AGE_SECONDS
        else "STALE"
    )

    matches = [
        match for match in snapshot.get("matches", [])
        if isinstance(match, dict)
        and _match_filter(match, home_team, away_team, league, date, event_id)
    ]
    matches.sort(key=lambda row: row.get("kickoff") or "")
    for match in matches:
        quote_observed = _parse_timestamp(match.get("quote_observed_at"))
        quote_age = int((now - quote_observed).total_seconds()) if quote_observed else None
        match["quote_age_seconds"] = quote_age
        match["quote_freshness"] = (
            "UNKNOWN" if quote_age is None or quote_age < 0
            else "FRESH" if quote_age <= MAX_SNAPSHOT_AGE_SECONDS
            else "STALE"
        )
    return {
        "success": True,
        "source": SOURCE,
        "retrieved_at": now.isoformat(),
        "data": {
            "snapshot_generated_at": snapshot.get("generated_at"),
            "snapshot_age_seconds": age_seconds,
            "snapshot_freshness": freshness,
            "total_matches": snapshot.get("match_count", len(snapshot.get("matches", []))),
            "returned_matches": len(matches[:limit]),
            "detail_hydration": snapshot.get("detail_hydration", {}),
            "matches": matches[:limit],
        },
    }
