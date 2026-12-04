"""Opt-in, one-shot production diagnostics with bounded external usage."""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from typing import Any


async def run_startup_diagnostics() -> dict[str, Any]:
    """Run provider and isolated journal checks only when explicitly enabled.

    The Odds API check makes at most one EU h2h + totals request (normally two credits).
    Open-Matchday is checked for current fixtures/results; PitchAPI status does not
    expose its secret. The journal check writes only a TEST row in journal_test_records.
    """
    results: dict[str, Any] = {}

    try:
        from tools.the_odds_api_provider import run_startup_smoke_test

        odds_summary = await run_startup_smoke_test(include_events=True)
        events = odds_summary.pop("_events", [])
        odds_response = odds_summary.pop("_odds_response", None)
        results["the_odds_api"] = odds_summary
        if odds_summary.get("success") and events:
            from tools.open_matchday_provider import fetch_open_matchday_scan
            from tools.recommendation import match_odds_api_event_to_open_matchday_fixture

            start = datetime.now(timezone.utc).date()
            end = start + timedelta(days=7)
            open_scan = await fetch_open_matchday_scan(
                39, start.isoformat(), end.isoformat(), max_fixtures=100
            )
            if open_scan.get("success"):
                fixtures = [
                    entry.get("fixture") or {}
                    for entry in (open_scan.get("fixtures") or [])
                ]
                matched = []
                date_mismatches = 0
                ambiguous = 0
                for event in events:
                    checks = [
                        match_odds_api_event_to_open_matchday_fixture(event, fixture)
                        for fixture in fixtures
                    ]
                    exact = [item for item in checks if item.get("status") == "MATCHED"]
                    if len(exact) == 1:
                        matched.append({
                            "event_id": exact[0].get("event_id"),
                            "fixture_id": exact[0].get("fixture_id"),
                        })
                    elif len(exact) > 1:
                        ambiguous += 1
                    elif any(item.get("status") == "DATE_MISMATCH" for item in checks):
                        date_mismatches += 1
                results["open_matchday"] = {
                    "success": True,
                    "source": open_scan.get("source"),
                    "league": open_scan.get("league"),
                    "window": {"from": start.isoformat(), "to": end.isoformat()},
                    "fixtures_found": open_scan.get("fixtures_found_in_window", 0),
                    "fixtures_loaded": len(fixtures),
                    "historical_results_loaded": open_scan.get("historical_results_loaded", 0),
                    "odds_api_events": len(events),
                    "matched_events": len(matched),
                    "unmatched_events": len(events) - len(matched) - ambiguous,
                    "ambiguous_events": ambiguous,
                    "date_mismatch_events": date_mismatches,
                    "sample_matches": matched[:10],
                    "data_limitations": open_scan.get("data_limitations", []),
                }
                if matched and odds_response:
                    selected_id = matched[0].get("fixture_id")
                    selected_entry = next(
                        (
                            entry for entry in (open_scan.get("fixtures") or [])
                            if (entry.get("fixture") or {}).get("id") == selected_id
                        ),
                        None,
                    )
                    if selected_entry:
                        from tools.recommendation import predict_open_matchday_entry

                        forecast_smoke = await predict_open_matchday_entry(
                            selected_entry, odds_response=odds_response
                        )
                        results["open_matchday_forecast_smoke"] = {
                            "success": forecast_smoke.get("success"),
                            "status": forecast_smoke.get("status"),
                            "model": (forecast_smoke.get("forecast") or {}).get("model"),
                            "candidate_count": len(forecast_smoke.get("candidates") or []),
                            "primary_pick_status": (forecast_smoke.get("primary_pick") or {}).get("status"),
                            "odds_available": forecast_smoke.get("odds_available"),
                            "odds_source": forecast_smoke.get("odds_source"),
                            "provider_match": (forecast_smoke.get("odds_provider_match") or {}).get("status"),
                            "quota": forecast_smoke.get("odds_provider_quota"),
                            "journal_recorded": forecast_smoke.get("journal_recorded"),
                            "model_validated": forecast_smoke.get("model_validated"),
                        }
            else:
                results["open_matchday"] = {
                    "success": False,
                    "stage": "open_matchday_csv",
                    "error": open_scan.get("error", "Open-Matchday request failed."),
                }
    except Exception as exc:  # diagnostics must never prevent service startup
        results["the_odds_api"] = {
            "success": False,
            "stage": "diagnostics_exception",
            "error": f"{type(exc).__name__}: {exc}",
        }

    try:
        from tools.pitchapi_provider import get_pitchapi_xg_provider_status

        pitch_status = await get_pitchapi_xg_provider_status()
        results["pitchapi_xg"] = {
            "enabled": pitch_status.get("enabled", False),
            "status": pitch_status.get("status"),
            "key_configured": pitch_status.get("key_configured", False),
            "available_leagues": pitch_status.get("available_leagues"),
            "error": pitch_status.get("error"),
            "secret_values_returned": pitch_status.get("secret_values_returned", False),
        }
    except Exception as exc:  # diagnostics must never prevent service startup
        results["pitchapi_xg"] = {
            "enabled": False,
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
