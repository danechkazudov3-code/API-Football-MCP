"""Run a reproducible, non-commercial 2025/26 walk-forward evaluation.

Downloads public Football-Data.co.uk historical CSVs, evaluates only completed
fixtures in chronological order, and writes a compact JSON report. Historical
prices are from Football-Data.co.uk and are not represented as PARI odds.
"""
from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path
from typing import Any

ROOT_DIR = Path(__file__).resolve().parents[1]
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from tools.backtesting import run_walk_forward_backtest
from tools.football_data_provider import DIVISIONS, fetch_football_data_fixtures


SEASON = 2025
FROM_DATE = "2025-08-01"
TO_DATE = "2026-06-30"


def _summary(report: dict[str, Any]) -> dict[str, Any]:
    predictions = report.get("predictions") or []
    extreme_over25_misses = sorted(
        (
            row for row in predictions
            if row.get("actual_over_2_5")
            and (row.get("probabilities") or {}).get("over_2_5", 1.0) < 0.15
        ),
        key=lambda row: (row.get("probabilities") or {}).get("over_2_5", 1.0),
    )[:10]
    return {
        "success": report.get("success"),
        "status": report.get("status"),
        "fixtures_received": report.get("fixtures_received"),
        "fixtures_evaluated": report.get("fixtures_evaluated"),
        "metrics": report.get("metrics"),
        "calibration": report.get("calibration"),
        "extreme_over25_underestimates": [
            {
                "date": row.get("date"),
                "league_id": row.get("league_id"),
                "home_team": row.get("home_team"),
                "away_team": row.get("away_team"),
                "actual_score": row.get("actual_score"),
                "predicted_over_2_5": (row.get("probabilities") or {}).get("over_2_5"),
                "lambda_home": (row.get("goal_rates") or {}).get("lambda_home"),
                "lambda_away": (row.get("goal_rates") or {}).get("lambda_away"),
                "season_rates_available": row.get("season_rates_available"),
                "model_method": row.get("model_method"),
            }
            for row in extreme_over25_misses
        ],
        "odds_coverage": report.get("odds_coverage"),
        "odds_coverage_total": report.get("odds_coverage_total"),
        "odds_coverage_rate": report.get("odds_coverage_rate"),
        "market_comparison": report.get("market_comparison"),
        "profitability_evaluated": report.get("profitability_evaluated"),
        "warning": report.get("warning"),
    }


async def main() -> None:
    league_ids = sorted(DIVISIONS)
    results = await asyncio.gather(*(
        fetch_football_data_fixtures(
            league_id=league_id,
            season=SEASON,
            from_date=FROM_DATE,
            to_date=TO_DATE,
        )
        for league_id in league_ids
    ))

    all_fixtures = []
    league_summaries: dict[str, Any] = {}
    failures = []
    for league_id, result in zip(league_ids, results):
        league_name = str(league_id)
        if not result.get("success"):
            failures.append({"league_id": league_id, "error": result.get("error")})
            league_summaries[str(league_id)] = {
                "success": False,
                "error": result.get("error"),
                "url": result.get("url"),
            }
            continue
        fixtures = result.get("data") or []
        all_fixtures.extend(fixtures)
        league_report = run_walk_forward_backtest(fixtures)
        league_summaries[str(league_id)] = {
            "success": True,
            "league": (fixtures[0].get("league") or {}).get("name") if fixtures else league_name,
            "csv_rows": result.get("csv_rows"),
            "fixtures_count": len(fixtures),
            "historical_odds_available": result.get("odds_available", 0),
            "report": _summary(league_report),
            "source": result.get("source"),
            "url": result.get("url"),
        }

    overall = run_walk_forward_backtest(all_fixtures) if all_fixtures else {
        "success": False,
        "status": "NO_DATA",
        "fixtures_received": 0,
        "fixtures_evaluated": 0,
        "profitability_evaluated": False,
    }
    output = {
        "evaluation": "chronological_walk_forward",
        "season_start_year": SEASON,
        "date_range": {"from": FROM_DATE, "to": TO_DATE},
        "data_provider": "Football-Data.co.uk",
        "model": {
            "family": "Poisson",
            "variant": "opponent_adjusted_time_weighted_poisson_v3",
            "validation_status": "experimental_unvalidated",
        },
        "odds_policy": (
            "Historical same-source 1X2 prices only; source and timing are preserved. "
            "These are not PARI prices and are not used to claim betting profitability."
        ),
        "league_summaries": league_summaries,
        "overall": _summary(overall),
        "download_failures": failures,
        "profitability_evaluated": False,
        "interpretation": (
            "Probability-quality diagnostics only. No ROI, CLV, staking result, "
            "or VALUE_BET validation is claimed."
        ),
    }
    Path("historical_backtest_report.json").write_text(
        json.dumps(output, ensure_ascii=False, indent=2, default=str),
        encoding="utf-8",
    )
    print(json.dumps(output, ensure_ascii=False, indent=2, default=str))
    if not all_fixtures or not overall.get("fixtures_evaluated"):
        raise SystemExit("No usable historical sample was produced.")
    if len(failures) == len(league_ids):
        raise SystemExit("All historical data downloads failed.")


if __name__ == "__main__":
    asyncio.run(main())
