"""Opt-in, one-shot production diagnostics with bounded external usage."""
from __future__ import annotations

import json
from typing import Any


async def run_startup_diagnostics() -> dict[str, Any]:
    """Run provider and isolated journal checks only when explicitly enabled.

    The Odds API check makes at most one EU h2h + totals request (normally two credits).
    The journal check writes only a TEST row in journal_test_records.
    """
    results: dict[str, Any] = {}

    try:
        from tools.the_odds_api_provider import run_startup_smoke_test

        odds_summary = await run_startup_smoke_test(include_events=True)
        events = odds_summary.pop("_events", [])
        results["the_odds_api"] = odds_summary
        if odds_summary.get("success") and events:
            from api_client import api_request, current_season
            from tools.recommendation import match_odds_api_event_to_fixture

            fixtures_response = await api_request(
                "/fixtures",
                {"league": 39, "season": current_season(), "next": 20, "timezone": "UTC"},
            )
            if fixtures_response.get("success"):
                fixtures = []
                for row in fixtures_response.get("data") or []:
                    fixture_data = row.get("fixture") or {}
                    fixtures.append({
                        "id": fixture_data.get("id"),
                        "date": fixture_data.get("date"),
                        "teams": row.get("teams") or {},
                    })
                matched_ids = []
                time_mismatches = 0
                ambiguous = 0
                for event in events:
                    matches = [
                        match_odds_api_event_to_fixture(event, fixture)
                        for fixture in fixtures
                    ]
                    exact = [item for item in matches if item.get("status") == "MATCHED"]
                    if len(exact) == 1:
                        matched_ids.append(exact[0].get("fixture_id"))
                    elif len(exact) > 1:
                        ambiguous += 1
                    elif any(item.get("status") == "TIME_MISMATCH" for item in matches):
                        time_mismatches += 1
                results["fixture_mapping"] = {
                    "success": True,
                    "api_football_fixtures": len(fixtures),
                    "odds_api_events": len(events),
                    "matched_events": len(matched_ids),
                    "unmatched_events": len(events) - len(matched_ids) - ambiguous,
                    "ambiguous_events": ambiguous,
                    "time_mismatch_events": time_mismatches,
                    "sample_fixture_ids": matched_ids[:10],
                    "policy": "exact normalized home/away names and kickoff within 15 minutes",
                    "rate_limit_remaining": fixtures_response.get("rate_limit_remaining"),
                }
            else:
                results["fixture_mapping"] = {
                    "success": False,
                    "stage": "api_football_fixtures",
                    "error": fixtures_response.get("error", "API-Football fixture request failed."),
                }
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
