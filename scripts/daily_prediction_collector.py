"""Daily, quota-bounded pre-match collection for the free MyAnalytics stack.

Requires THE_ODDS_API_KEY and PREDICTION_JOURNAL_DATABASE_URL. The collector
uses Open-Matchday for daily fixtures/form, The Odds API for bookmaker prices,
and writes only forecasts with usable model probabilities to Neon.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import math
import os
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

# Running this file by path sets sys.path[0] to scripts/, not the repository root.
# Add the project root so imports from the top-level tools package work in CI.
PROJECT_ROOT = str(Path(__file__).resolve().parents[1])
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

from tools.open_matchday_provider import LEAGUES, fetch_open_matchday_scan
from tools.prediction_journal import record_scan_reports
from tools.recommendation import (
    _THE_ODDS_API_SPORTS_BY_LEAGUE_ID,
    predict_open_matchday_entry,
)
from tools.the_odds_api_provider import get_the_odds_api_soccer_odds


def _valid_probability(value: Any) -> bool:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return False
    return math.isfinite(number) and 0.0 < number < 1.0


def _collection_idempotency_key(start: date, end: date) -> str:
    """Deduplicate retries of one Actions run, while allowing later price snapshots.

    GitHub keeps GITHUB_RUN_ID stable across reruns of the same workflow run and
    assigns a new ID to a deliberate new collection. Local runs retain the
    date-window key because they have no workflow execution identity.
    """
    run_id = os.getenv("GITHUB_RUN_ID", "").strip()
    base = f"daily:{start.isoformat()}:{end.isoformat()}"
    return f"{base}:run:{run_id}" if run_id else base


def is_recordable_forecast(report: dict[str, Any]) -> bool:
    """Reject failed/insufficient forecasts; never create empty or synthetic snapshots."""
    if not report.get("success"):
        return False
    forecast = report.get("forecast") or {}
    if not forecast.get("available"):
        return False
    candidates = report.get("candidates") or forecast.get("candidates") or []
    return any(
        isinstance(candidate, dict)
        and _valid_probability(candidate.get("model_probability"))
        for candidate in candidates
    )


async def collect_daily_predictions(
    *,
    scan_date: date | None = None,
    days_ahead: int = 2,
    max_fixtures_per_league: int = 5,
) -> dict[str, Any]:
    """Collect one Odds API request per configured competition with upcoming fixtures."""
    if not os.getenv("THE_ODDS_API_KEY", "").strip():
        return {"success": False, "stage": "configuration", "error": "THE_ODDS_API_KEY is not configured."}
    if not os.getenv("PREDICTION_JOURNAL_DATABASE_URL", "").strip():
        return {
            "success": False, "stage": "configuration",
            "error": "PREDICTION_JOURNAL_DATABASE_URL is required; scheduled collection must write to managed PostgreSQL.",
        }
    if not 1 <= days_ahead <= 7:
        return {"success": False, "stage": "configuration", "error": "days_ahead must be between 1 and 7."}
    if not 1 <= max_fixtures_per_league <= 10:
        return {"success": False, "stage": "configuration", "error": "max_fixtures_per_league must be between 1 and 10."}

    start = scan_date or datetime.now(timezone.utc).date()
    end = start + timedelta(days=days_ahead - 1)
    reports: list[dict[str, Any]] = []
    league_summaries: list[dict[str, Any]] = []
    provider_requests = 0
    provider_credits = 0
    provider_errors = 0
    fixture_count = 0
    xg_status_counts: dict[str, int] = {}
    xg_used_forecasts = 0

    # Sequential league processing keeps provider calls predictable and bounded.
    for league_id, (_, league_name) in LEAGUES.items():
        # The Champions League has up to nine fixtures on a matchday; include
        # all of them while preserving the configured cap for domestic leagues.
        league_fixture_limit = 20 if league_id == 2 else max_fixtures_per_league
        fixture_result = await fetch_open_matchday_scan(
            league_id, start.isoformat(), end.isoformat(), league_fixture_limit
        )
        if not fixture_result.get("success"):
            league_summaries.append({
                "league": league_name, "fixtures": 0, "recordable_forecasts": 0,
                "status": "FIXTURE_SOURCE_ERROR",
            })
            continue

        entries = fixture_result.get("fixtures") or []
        fixture_count += len(entries)
        if not entries:
            league_summaries.append({
                "league": league_name, "fixtures": 0, "recordable_forecasts": 0,
                "status": "NO_UPCOMING_FIXTURES",
            })
            continue

        sport_key = _THE_ODDS_API_SPORTS_BY_LEAGUE_ID.get(league_id)
        if not sport_key:
            provider_response = {
                "success": False, "error": "No The Odds API competition mapping is configured."
            }
        else:
            provider_requests += 1
            provider_response = await get_the_odds_api_soccer_odds(
                sport_key, regions="eu", markets="h2h,totals"
            )
            quota = provider_response.get("quota") or {}
            provider_credits += int(quota.get("last_cost") or 0)
            if not provider_response.get("success"):
                provider_errors += 1

        saved_for_league = 0
        for entry in entries:
            prediction = await predict_open_matchday_entry(
                entry, odds_response=provider_response, record_to_journal=False
            )
            if not is_recordable_forecast(prediction):
                continue
            report = dict(prediction)
            xg_info = report.get("xg_provider") or {}
            xg_status = str(xg_info.get("status") or "NOT_REPORTED")
            xg_status_counts[xg_status] = xg_status_counts.get(xg_status, 0) + 1
            if bool((report.get("forecast") or {}).get("goal_rates", {}).get("xg_form_used")):
                xg_used_forecasts += 1
            report["data_source"] = "open-matchday"
            report["model_validated"] = False
            report["automatic_collection"] = {
                "scan_date": start.isoformat(),
                "league_id": league_id,
                "league_name": league_name,
                "odds_provider": "The Odds API",
                "odds_provider_status": (
                    "SUCCESS" if provider_response.get("success") else "UNAVAILABLE"
                ),
            }
            reports.append(report)
            saved_for_league += 1

        league_summaries.append({
            "league": league_name,
            "fixtures": len(entries),
            "recordable_forecasts": saved_for_league,
            "odds_provider_status": "SUCCESS" if provider_response.get("success") else "UNAVAILABLE",
            "odds_provider_error": (
                None if provider_response.get("success") else provider_response.get("error")
            ),
        })

    if not reports:
        any_fixture_source_success = any(
            item.get("status") != "FIXTURE_SOURCE_ERROR" for item in league_summaries
        )
        return {
            "success": any_fixture_source_success and provider_errors == 0,
            "status": (
                "NO_RECORDABLE_FORECASTS_WITH_PROVIDER_ERRORS"
                if provider_errors else "NO_RECORDABLE_FORECASTS"
            ),
            "scan_window": {"from": start.isoformat(), "to": end.isoformat()},
            "fixtures_seen": fixture_count,
            "forecasts_ready": 0,
            "journal_recorded": 0,
            "provider_requests": provider_requests,
            "provider_credits_reported": provider_credits,
            "provider_errors": provider_errors,
            "xg_provider_summary": {"status_counts": xg_status_counts, "forecasts_using_xg": xg_used_forecasts},
            "leagues": league_summaries,
            "reason": "No fixture had a usable model forecast; no journal rows were created.",
        }

    idempotency_key = _collection_idempotency_key(start, end)
    journal = record_scan_reports(
        reports,
        data_source="open-matchday+the-odds-api",
        mode="PREMATCH",
        idempotency_key=idempotency_key,
    )
    if not journal.get("enabled") or (
        journal.get("recorded", 0) == 0 and not journal.get("duplicate")
    ):
        return {
            "success": False, "status": "JOURNAL_WRITE_FAILED",
            "scan_window": {"from": start.isoformat(), "to": end.isoformat()},
            "fixtures_seen": fixture_count, "forecasts_ready": len(reports),
            "journal": journal,
            "provider_requests": provider_requests,
            "provider_credits_reported": provider_credits,
            "leagues": league_summaries,
        }

    collection_status = (
        "DUPLICATE_RUN_SKIPPED" if journal.get("duplicate") else "COLLECTION_RECORDED"
    )
    if provider_errors:
        collection_status = (
            "DUPLICATE_RUN_SKIPPED_WITH_PROVIDER_ERRORS"
            if journal.get("duplicate") else "COLLECTION_RECORDED_WITH_PROVIDER_ERRORS"
        )

    return {
        # Forecasts are still journaled when odds fail, but CI must surface the
        # provider outage instead of reporting a fully successful collection.
        "success": provider_errors == 0,
        "status": collection_status,
        "scan_window": {"from": start.isoformat(), "to": end.isoformat()},
        "fixtures_seen": fixture_count,
        "forecasts_ready": len(reports),
        "journal_recorded": journal.get("recorded", 0),
        "journal_duplicate": bool(journal.get("duplicate")),
        "provider_requests": provider_requests,
        "provider_credits_reported": provider_credits,
        "provider_errors": provider_errors,
        "xg_provider_summary": {"status_counts": xg_status_counts, "forecasts_using_xg": xg_used_forecasts},
        "leagues": league_summaries,
        "model_validated": False,
        "warning": "Experimental forecasts only; this collector does not enable VALUE_BET or claim profitability.",
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Collect daily experimental football forecasts and bookmaker odds.")
    parser.add_argument("--date", dest="scan_date", help="UTC scan date in YYYY-MM-DD format; defaults to today.")
    parser.add_argument("--days-ahead", type=int, default=2)
    parser.add_argument("--max-fixtures-per-league", type=int, default=5)
    args = parser.parse_args()
    try:
        scan_date = date.fromisoformat(args.scan_date) if args.scan_date else None
    except ValueError:
        print(json.dumps({"success": False, "error": "--date must use YYYY-MM-DD format."}))
        return 2

    result = asyncio.run(collect_daily_predictions(
        scan_date=scan_date,
        days_ahead=args.days_ahead,
        max_fixtures_per_league=args.max_fixtures_per_league,
    ))
    print(json.dumps(result, ensure_ascii=False, default=str))
    return 0 if result.get("success") else 1


if __name__ == "__main__":
    sys.exit(main())
