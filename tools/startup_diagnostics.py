"""Opt-in startup diagnostics that avoid credit-consuming provider probes."""
from __future__ import annotations

import json
import os
from typing import Any


async def run_startup_diagnostics() -> dict[str, Any]:
    """Check the free Odds API catalogue, provider configuration and test journal only.

    The /sports catalogue does not consume monthly odds credits. Startup diagnostics
    never call credit-consuming odds endpoints or live Sportradar feeds.
    """
    results: dict[str, Any] = {}

    try:
        from tools.the_odds_api_provider import get_the_odds_api_soccer_sports

        catalogue = await get_the_odds_api_soccer_sports()
        results["the_odds_api"] = {
            "success": catalogue.get("success", False),
            "stage": "free_sports_catalogue",
            "request_sent": catalogue.get("request_sent", False),
            "active_soccer_competitions": catalogue.get("results", 0),
            "quota": catalogue.get("quota"),
            "error": catalogue.get("error"),
        }
    except Exception as exc:  # diagnostics must never prevent service startup
        results["the_odds_api"] = {
            "success": False,
            "stage": "diagnostics_exception",
            "error": f"{type(exc).__name__}: {exc}",
        }

    results["sportradar"] = {
        "source": "Sportradar Soccer API v4",
        "status": (
            "CONFIGURED"
            if os.getenv("SPORTRADAR_API_KEY", "").strip()
            else "NOT_CONFIGURED"
        ),
        "network_probe": False,
    }
    results["statz_xg"] = {
        "source": "StatZ",
        "status": "UNAVAILABLE",
        "raw_observations_verified": False,
        "reason": (
            "No verified raw team-match xG/xGA feed is configured. "
            "Forecasts must use goals-only inputs and must not substitute another provider."
        ),
    }

    try:
        from tools.prediction_journal_test import run_prediction_journal_storage_test

        results["journal_storage"] = await run_prediction_journal_storage_test()
    except Exception as exc:  # diagnostics must never prevent service startup
        results["journal_storage"] = {
            "success": False,
            "stage": "diagnostics_exception",
            "error": f"{type(exc).__name__}: {exc}",
        }

    print(
        "MYANALYTICS_STARTUP_DIAGNOSTICS "
        + json.dumps(results, ensure_ascii=False, sort_keys=True, default=str)
    )
    return results
