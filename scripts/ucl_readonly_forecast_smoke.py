"""Read-only same-day Champions League forecast smoke test.

Fetches today's UCL fixtures, current odds and optional PitchAPI xG/xGA, then
runs the production forecast path with journal writes explicitly disabled.
No database connection or prediction journal write is performed.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any

PROJECT_ROOT = str(Path(__file__).resolve().parents[1])
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

from tools.open_matchday_provider import fetch_open_matchday_scan
from tools.recommendation import (
    _THE_ODDS_API_SPORTS_BY_LEAGUE_ID,
    predict_open_matchday_entry,
)
from tools.the_odds_api_provider import get_the_odds_api_soccer_odds


def _candidate_summary(candidate: dict[str, Any]) -> dict[str, Any]:
    fields = (
        "market", "selection", "status", "model_probability", "fair_odds",
        "odds", "bookmaker", "odds_source", "no_vig_probability",
        "expected_value", "edge", "quote_quality", "comparison_bookmakers",
        "median_market_odds", "odds_vs_median_pct", "quote_quality_warning",
        "quote_quality_warning_details", "model_market_disagreement_warning",
        "model_market_disagreement_percentage_points", "odds_observed_at", "provider_updated_at",
    )
    return {key: candidate.get(key) for key in fields if key in candidate}


async def run_readonly_ucl_check(scan_date: date) -> dict[str, Any]:
    missing = [
        name for name in ("PITCHAPI_API_KEY", "THE_ODDS_API_KEY")
        if not os.getenv(name, "").strip()
    ]
    if missing:
        return {
            "success": False,
            "status": "MISSING_SECRETS",
            "missing_secret_names": missing,
            "secret_values_returned": False,
            "journal_write_performed": False,
        }

    scan = await fetch_open_matchday_scan(
        2, scan_date.isoformat(), scan_date.isoformat(), 20
    )
    if not scan.get("success"):
        return {
            "success": False,
            "status": "FIXTURE_SOURCE_ERROR",
            "error": scan.get("error"),
            "journal_write_performed": False,
        }

    entries = scan.get("fixtures") or []
    if not entries:
        return {
            "success": False,
            "status": "NO_UCL_FIXTURES",
            "scan_date": scan_date.isoformat(),
            "journal_write_performed": False,
        }

    sport_key = _THE_ODDS_API_SPORTS_BY_LEAGUE_ID[2]
    odds_response = await get_the_odds_api_soccer_odds(
        sport_key, regions="eu", markets="h2h,totals"
    )

    results = []
    auth_failures = []
    for entry in entries:
        report = await predict_open_matchday_entry(
            entry,
            odds_response=odds_response,
            record_to_journal=False,
        )
        fixture = report.get("fixture") or {}
        teams = fixture.get("teams") or {}
        forecast = report.get("forecast") or {}
        xg = report.get("xg_provider") or {}
        analysis_xg = (report.get("match_analysis") or {}).get("xg") or {}
        xg_teams = analysis_xg.get("teams") or {}
        home_xg = xg_teams.get("home") or {}
        away_xg = xg_teams.get("away") or {}
        status = str(xg.get("status") or "UNKNOWN")
        if status in {"UNAUTHORIZED", "HTTP_401", "INVALID_KEY_FORMAT"}:
            auth_failures.append({
                "home": (teams.get("home") or {}).get("name"),
                "away": (teams.get("away") or {}).get("name"),
                "status": status,
            })

        write_status = report.get("journal_write_status") or {}
        if report.get("journal_recorded") or not write_status.get("skipped"):
            raise RuntimeError("Read-only guard failed: forecast attempted a journal write.")

        candidates = report.get("candidates") or []
        results.append({
            "match": {
                "home": (teams.get("home") or {}).get("name"),
                "away": (teams.get("away") or {}).get("name"),
                "kickoff": fixture.get("date"),
            },
            "forecast_status": report.get("status"),
            "xg_provider_status": status,
            "xg_available": bool(xg.get("available")),
            "xg_used_for_model": bool(xg.get("used_for_model")),
            "xg_coverage": {
                "home_matches_with_xg": home_xg.get("sample_size"),
                "away_matches_with_xg": away_xg.get("sample_size"),
                "home_xg_for_per_match": home_xg.get("xg_for_per_match"),
                "home_xg_against_per_match": home_xg.get("xg_against_per_match"),
                "away_xg_for_per_match": away_xg.get("xg_for_per_match"),
                "away_xg_against_per_match": away_xg.get("xg_against_per_match"),
            } if xg.get("available") else None,
            "goal_rates": forecast.get("goal_rates"),
            "market_probabilities": forecast.get("market_probabilities"),
            "candidates": [_candidate_summary(item) for item in candidates],
            "odds_available": bool(report.get("odds_available")),
            "odds_match_status": (report.get("odds_provider_match") or {}).get("status"),
            "xg_error": xg.get("error"),
            "journal_recorded": False,
            "journal_write_skipped": bool(write_status.get("skipped")),
            "model_validated": False,
        })

    result = {
        "success": not auth_failures,
        "status": "PITCHAPI_AUTH_FAILED" if auth_failures else "READ_ONLY_FORECASTS_COMPLETED",
        "scan_date_utc": scan_date.isoformat(),
        "fixtures_found": len(entries),
        "forecasts_run": len(results),
        "pitchapi_auth_failures": auth_failures,
        "odds_provider_status": "SUCCESS" if odds_response.get("success") else "UNAVAILABLE",
        "odds_quota": odds_response.get("quota"),
        "results": results,
        "journal_write_performed": False,
        "secret_values_returned": False,
        "model_validated": False,
        "warning": (
            "Experimental forecasts only. xG is used only when PitchAPI coverage "
            "meets the model threshold; no missing xG is imputed."
        ),
    }
    return result


def main() -> int:
    parser = argparse.ArgumentParser(description="Run today's UCL forecasts without journal writes.")
    parser.add_argument("--date", help="UTC date YYYY-MM-DD; defaults to today.")
    args = parser.parse_args()
    try:
        scan_date = date.fromisoformat(args.date) if args.date else datetime.now(timezone.utc).date()
    except ValueError:
        print(json.dumps({"success": False, "error": "--date must be YYYY-MM-DD"}))
        return 2

    result = asyncio.run(run_readonly_ucl_check(scan_date))
    print(json.dumps(result, ensure_ascii=False, default=str))
    return 0 if result.get("success") else 1


if __name__ == "__main__":
    raise SystemExit(main())
