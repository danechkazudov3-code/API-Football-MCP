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


def build_champions_league_entries(
    odds_response: dict[str, Any], start: date, end: date,
) -> list[dict[str, Any]]:
    """Build fixture shells from dated UEFA Champions League odds events.

    The Odds API supplies upcoming event identity and prices, not team form.
    Empty form objects deliberately force INSUFFICIENT_DATA until a verified
    Champions League results/statistics source is integrated.
    """
    if not odds_response.get("success"):
        return []
    entries: list[dict[str, Any]] = []
    for event in odds_response.get("data") or []:
        if not isinstance(event, dict):
            continue
        kickoff = event.get("commence_time")
        try:
            parsed = datetime.fromisoformat(str(kickoff).replace("Z", "+00:00"))
            if parsed.tzinfo is None:
                parsed = parsed.replace(tzinfo=timezone.utc)
            kickoff_date = parsed.astimezone(timezone.utc).date()
        except (TypeError, ValueError):
            continue
        if not start <= kickoff_date <= end:
            continue
        home, away = event.get("home_team"), event.get("away_team")
        event_id = event.get("id")
        if not all(isinstance(value, str) and value.strip() for value in (home, away, event_id)):
            continue
        fixture = {
            "id": f"the-odds-api:ucl:{event_id}",
            "date": kickoff,
            "league": {"id": 2, "name": "UEFA Champions League", "season": start.year},
            "teams": {"home": {"name": home}, "away": {"name": away}},
        }
        empty_form = {"available": False, "matches_played": 0}
        entries.append({
            "fixture": fixture,
            "home_form": dict(empty_form),
            "away_form": dict(empty_form),
            "home_venue_form": dict(empty_form),
            "away_venue_form": dict(empty_form),
        })
    return entries


async def collect_daily_predictions(
    *,
    scan_date: date | None = None,
    days_ahead: int = 2,
    max_fixtures_per_league: int = 5,
) -> dict[str, Any]:
    """Collect at most one Odds API request per active domestic league per run."""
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

    # Sequential league processing keeps provider calls predictable and bounded.
    for league_id, (_, league_name) in LEAGUES.items():
        fixture_result = await fetch_open_matchday_scan(
            league_id, start.isoformat(), end.isoformat(), max_fixtures_per_league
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
        })

    # UEFA Champions League: The Odds API is currently the verified source for
    # event identity and market prices. It does not provide recent team form,
    # so these reports are quote-only and are intentionally not journaled.
    ucl_response = await get_the_odds_api_soccer_odds(
        "soccer_uefa_champs_league", regions="eu", markets="h2h,totals"
    )
    provider_requests += 1
    ucl_quota = ucl_response.get("quota") or {}
    provider_credits += int(ucl_quota.get("last_cost") or 0)
    if not ucl_response.get("success"):
        provider_errors += 1
    ucl_entries = build_champions_league_entries(ucl_response, start, end)
    ucl_matches: list[dict[str, Any]] = []
    for entry in ucl_entries:
        report = await predict_open_matchday_entry(
            entry, odds_response=ucl_response, record_to_journal=False
        )
        ucl_matches.append({
            "fixture": report.get("fixture"),
            "status": report.get("status", "INSUFFICIENT_DATA"),
            "forecast_available": bool((report.get("forecast") or {}).get("available")),
            "odds_available": bool(report.get("odds_available")),
            "odds_source": report.get("odds_source"),
            "available_odds": report.get("available_odds") or [],
            "data_limitation": (
                "Verified recent Champions League team form is not integrated; "
                "no model probability or fair odds are generated."
            ),
            "journal_recorded": False,
        })
    champions_league_summary = {
        "source": "The Odds API",
        "fixtures_seen": len(ucl_entries),
        "quote_only_matches": sum(bool(item["odds_available"]) for item in ucl_matches),
        "model_forecasts": sum(bool(item["forecast_available"]) for item in ucl_matches),
        "journal_recorded": 0,
        "status": "QUOTE_ONLY_INSUFFICIENT_FORM" if ucl_entries else (
            "PROVIDER_UNAVAILABLE" if not ucl_response.get("success") else "NO_FIXTURES_IN_WINDOW"
        ),
        "matches": ucl_matches,
    }
    league_summaries.append({
        "league": "UEFA Champions League",
        "fixtures": len(ucl_entries),
        "recordable_forecasts": 0,
        "odds_provider_status": "SUCCESS" if ucl_response.get("success") else "UNAVAILABLE",
        "collection_mode": "QUOTE_ONLY_NO_VERIFIED_FORM",
    })

    if not reports:
        any_fixture_source_success = any(
            item.get("status") != "FIXTURE_SOURCE_ERROR" for item in league_summaries
        )
        return {
            "success": any_fixture_source_success,
            "status": "NO_RECORDABLE_FORECASTS",
            "scan_window": {"from": start.isoformat(), "to": end.isoformat()},
            "fixtures_seen": fixture_count,
            "forecasts_ready": 0,
            "journal_recorded": 0,
            "provider_requests": provider_requests,
            "provider_credits_reported": provider_credits,
            "provider_errors": provider_errors,
            "leagues": league_summaries,
            "reason": "No fixture had a usable model forecast; no journal rows were created.",
            "champions_league": champions_league_summary,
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

    return {
        "success": True,
        "status": "DUPLICATE_RUN_SKIPPED" if journal.get("duplicate") else "COLLECTION_RECORDED",
        "scan_window": {"from": start.isoformat(), "to": end.isoformat()},
        "fixtures_seen": fixture_count,
        "forecasts_ready": len(reports),
        "journal_recorded": journal.get("recorded", 0),
        "journal_duplicate": bool(journal.get("duplicate")),
        "provider_requests": provider_requests,
        "provider_credits_reported": provider_credits,
        "provider_errors": provider_errors,
        "leagues": league_summaries,
        "model_validated": False,
        "champions_league": champions_league_summary,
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
