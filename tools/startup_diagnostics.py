"""Opt-in, one-shot production diagnostics with bounded external usage."""
from __future__ import annotations

import json
from typing import Any


async def run_startup_diagnostics() -> dict[str, Any]:
    """Run provider and isolated journal checks only when explicitly enabled.

    The Odds API check makes at most one EU h2h request (normally one credit).
    The journal check writes only a TEST row in journal_test_records.
    """
    results: dict[str, Any] = {}

    try:
        from tools.the_odds_api_provider import run_startup_smoke_test

        results["the_odds_api"] = await run_startup_smoke_test()
    except Exception as exc:  # diagnostics must never prevent service startup
        results["the_odds_api"] = {
            "success": False,
            "stage": "diagnostics_exception",
            "error": f"{type(exc).__name__}: {exc}",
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
