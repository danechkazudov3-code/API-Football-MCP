"""Live prediction tool guarded by the approved provider policy.

The previous implementation consumed API-Football live statistics, events and
in-play odds. It remains unavailable until Sportradar live coverage and
The Odds API in-play markets are verified.
"""
from __future__ import annotations

from typing import Any

from server import mcp


@mcp.tool()
async def predict_live_match_bet(fixture_id: int) -> dict[str, Any]:
    """Deprecated: use only after approved Sportradar live coverage is configured."""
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
