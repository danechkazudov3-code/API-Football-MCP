"""Read-only, chronological PitchAPI xG-vs-goals evaluation for UCL 2025/26.

Downloads finished competition fixtures and shot-level xG from PitchAPI, then
compares goals-driven and xG-driven walk-forward probabilities on the exact
same xG-covered fixture sample. No odds or prediction-journal writes occur.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import math
import os
import random
import sys
from pathlib import Path
from statistics import mean
from typing import Any

PROJECT_ROOT = str(Path(__file__).resolve().parents[1])
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

from tools.backtesting import run_walk_forward_backtest
from tools.pitchapi_provider import (
    _extract_xg_from_shots,
    _get_json,
    _league_rows,
    _match_rows,
    _normalize_name,
)


def _season_labels(league: dict[str, Any]) -> set[str]:
    labels: set[str] = set()
    for item in league.get("seasons") or []:
        if isinstance(item, dict):
            value = item.get("season") or item.get("name") or item.get("label") or item.get("year")
        else:
            value = item
        if value is not None:
            labels.add(str(value).strip())
    return labels


def _build_fixture(
    match: dict[str, Any],
    xg: dict[str, Any],
    league_id: Any,
    team_id_map: dict[str, int] | None = None,
) -> dict[str, Any] | None:
    home = match.get("home_team") or {}
    away = match.get("away_team") or {}
    try:
        raw_home_id = str(home.get("id") or "").strip()
        raw_away_id = str(away.get("id") or "").strip()
        if team_id_map is None:
            home_id, away_id = int(raw_home_id), int(raw_away_id)
        else:
            home_id, away_id = team_id_map[raw_home_id], team_id_map[raw_away_id]
        home_goals = int(match.get("score_home"))
        away_goals = int(match.get("score_away"))
        xg_home = float(xg["home_xg"])
        xg_away = float(xg["away_xg"])
    except (TypeError, ValueError, KeyError):
        return None
    if not all(math.isfinite(value) for value in (xg_home, xg_away)):
        return None
    if not (0.0 <= xg_home <= 10.0 and 0.0 <= xg_away <= 10.0):
        return None
    fixture_id = match.get("id")
    date_value = match.get("time_utc") or match.get("date")
    if fixture_id is None or not date_value or not home.get("name") or not away.get("name"):
        return None
    return {
        "fixture": {
            "id": str(fixture_id),
            "date": str(date_value),
            "status": {"short": "FT"},
        },
        "teams": {
            "home": {"id": home_id, "name": str(home["name"])},
            "away": {"id": away_id, "name": str(away["name"])},
        },
        "goals": {"home": home_goals, "away": away_goals},
        "league": {"id": str(league_id)},
        "xg_home": xg_home,
        "xg_away": xg_away,
        "xg_quality": {
            "shots": int(xg.get("shots") or 0),
            "shots_without_xg": int(xg.get("shots_without_xg") or 0),
            "own_goals_excluded": int(xg.get("own_goals_excluded") or 0),
        },
    }


def _score_prediction(row: dict[str, Any]) -> dict[str, float]:
    probabilities = row["probabilities"]
    actual = row["actual_result"]
    keys = ("home_win", "draw", "away_win")
    brier = sum((probabilities[key] - float(key == actual)) ** 2 for key in keys)
    log_loss = -math.log(max(1e-12, min(1.0, probabilities[actual])))
    over_actual = float(bool(row["actual_over_2_5"]))
    over_brier = (probabilities["over_2_5"] - over_actual) ** 2
    return {"brier": brier, "log_loss": log_loss, "over_2_5_brier": over_brier}


def _metric_summary(predictions: list[dict[str, Any]]) -> dict[str, Any]:
    if not predictions:
        return {"sample_size": 0, "1x2_brier_score": None, "1x2_log_loss": None, "over_2_5_brier_score": None}
    scores = [_score_prediction(row) for row in predictions]
    return {
        "sample_size": len(scores),
        "1x2_brier_score": mean(item["brier"] for item in scores),
        "1x2_log_loss": mean(item["log_loss"] for item in scores),
        "over_2_5_brier_score": mean(item["over_2_5_brier"] for item in scores),
    }


def _paired_bootstrap(
    goals_predictions: list[dict[str, Any]],
    xg_predictions: list[dict[str, Any]],
    *,
    iterations: int = 2000,
    seed: int = 20261209,
    comparison_label: str = "xg",
) -> dict[str, Any]:
    goals_by_id = {str(row.get("fixture_id")): row for row in goals_predictions}
    xg_by_id = {str(row.get("fixture_id")): row for row in xg_predictions}
    common = sorted(set(goals_by_id) & set(xg_by_id))
    if not common:
        return {"sample_size": 0, "warning": "No common forecast fixtures."}

    deltas: dict[str, list[float]] = {"brier": [], "log_loss": [], "over_2_5_brier": []}
    for fixture_id in common:
        g = _score_prediction(goals_by_id[fixture_id])
        x = _score_prediction(xg_by_id[fixture_id])
        for key in deltas:
            deltas[key].append(x[key] - g[key])

    rng = random.Random(seed)
    result: dict[str, Any] = {"sample_size": len(common), "iterations": iterations, "seed": seed}
    for key, values in deltas.items():
        samples = [
            mean(rng.choice(values) for _ in values)
            for _ in range(iterations)
        ]
        samples.sort()
        result[key] = {
            f"{comparison_label}_minus_goals_mean": mean(values),
            "paired_bootstrap_95ci": {
                "lower": samples[int(0.025 * (iterations - 1))],
                "upper": samples[int(0.975 * (iterations - 1))],
            },
            "interpretation": f"Negative values favour the {comparison_label} model.",
        }
    return result


async def run_evaluation(season: str = "2025/2026", league_name: str = "Champions League") -> dict[str, Any]:
    if not os.getenv("PITCHAPI_API_KEY", "").strip():
        return {
            "success": False, "status": "MISSING_API_KEY", "provider": "PitchAPI",
            "error": "PITCHAPI_API_KEY is not configured in GitHub Actions.",
            "forecast_generated": False, "journal_write_performed": False,
        }

    league_result = await _get_json("/leagues", ttl_seconds=21600)
    if not league_result.get("success"):
        return {
            "success": False, "status": league_result.get("status", "LEAGUE_REQUEST_FAILED"),
            "provider": "PitchAPI", "error": league_result.get("error"),
            "forecast_generated": False, "journal_write_performed": False,
        }

    matches_leagues = [
        row for row in _league_rows(league_result.get("data"))
        if _normalize_name(str(row.get("name") or "")) == _normalize_name(league_name)
    ]
    if len(matches_leagues) != 1:
        return {
            "success": False, "status": "LEAGUE_MATCH_NOT_UNIQUE", "provider": "PitchAPI",
            "matching_leagues": [
                {"id": row.get("id"), "name": row.get("name"), "country_code": row.get("country_code")}
                for row in matches_leagues
            ],
            "forecast_generated": False, "journal_write_performed": False,
        }

    league = matches_leagues[0]
    league_id = league.get("id")
    available_seasons = _season_labels(league)

    # Season labels vary between API catalogue versions. Request the exact
    # season explicitly and let the matches endpoint confirm availability.
    matches_result = await _get_json(
        f"/leagues/{league_id}/matches",
        params={"season": season},
        ttl_seconds=86400,
    )
    if not matches_result.get("success"):
        return {
            "success": False, "status": matches_result.get("status", "MATCH_REQUEST_FAILED"),
            "provider": "PitchAPI", "league": league_name, "season": season,
            "error": matches_result.get("error"),
            "forecast_generated": False, "journal_write_performed": False,
        }

    finished = [
        row for row in _match_rows(matches_result.get("data"))
        if row.get("score_home") is not None and row.get("score_away") is not None
        and row.get("id") is not None
    ]
    semaphore = asyncio.Semaphore(8)

    async def load_match_xg(match: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any] | None, str | None]:
        match_id = str(match["id"])
        async with semaphore:
            result = await _get_json(f"/matches/{match_id}/shots", ttl_seconds=86400)
        if not result.get("success"):
            return match, None, str(result.get("status") or "SHOT_REQUEST_FAILED")
        home_id = str((match.get("home_team") or {}).get("id") or "")
        away_id = str((match.get("away_team") or {}).get("id") or "")
        if not home_id or not away_id:
            return match, None, "TEAM_ID_MISSING"
        stats = _extract_xg_from_shots(result.get("data") or {}, home_id, away_id)
        return match, stats, None if stats else "NO_SHOT_XG"

    shot_results = await asyncio.gather(*(load_match_xg(row) for row in finished))
    raw_team_ids = sorted({
        str((team or {}).get("id") or "").strip()
        for match in finished
        for team in (match.get("home_team") or {}, match.get("away_team") or {})
        if str((team or {}).get("id") or "").strip()
    })
    # PitchAPI uses opaque string IDs; the walk-forward engine expects integers.
    # Map each provider ID once, consistently across the complete season.
    team_id_map = {raw_id: index + 1 for index, raw_id in enumerate(raw_team_ids)}
    covered: list[dict[str, Any]] = []
    missing_reasons: dict[str, int] = {}
    total_shots = 0
    shots_without_xg = 0
    own_goals_excluded = 0
    for match, stats, error in shot_results:
        if not stats:
            reason = error or "UNKNOWN"
            missing_reasons[reason] = missing_reasons.get(reason, 0) + 1
            continue
        fixture = _build_fixture(match, stats, league_id, team_id_map=team_id_map)
        if fixture is None:
            missing_reasons["INVALID_MATCH_OR_XG"] = missing_reasons.get("INVALID_MATCH_OR_XG", 0) + 1
            continue
        covered.append(fixture)
        total_shots += int(stats.get("shots") or 0)
        shots_without_xg += int(stats.get("shots_without_xg") or 0)
        own_goals_excluded += int(stats.get("own_goals_excluded") or 0)

    covered.sort(key=lambda item: (item["fixture"]["date"], item["fixture"]["id"]))
    goals_report = run_walk_forward_backtest(
        covered, min_history=5, history_window=10, history_feature="goals"
    )
    xg_report = run_walk_forward_backtest(
        covered, min_history=5, history_window=10, history_feature="xg"
    )
    blend_report = run_walk_forward_backtest(
        covered, min_history=5, history_window=10, history_feature="xg_blend"
    )
    goals_predictions = goals_report.get("predictions") or []
    xg_predictions = xg_report.get("predictions") or []
    blend_predictions = blend_report.get("predictions") or []
    paired = _paired_bootstrap(goals_predictions, xg_predictions, comparison_label="xg")
    paired_blend = _paired_bootstrap(
        goals_predictions, blend_predictions, comparison_label="xg_blend"
    )
    common_ids = {
        str(row.get("fixture_id")) for row in goals_predictions
    } & {
        str(row.get("fixture_id")) for row in blend_predictions
    }

    return {
        "success": True,
        "status": "EVALUATED_XG_VS_GOALS" if common_ids else "INSUFFICIENT_SAMPLE",
        "provider": "PitchAPI",
        "league": {"id": league_id, "name": league.get("name"), "country_code": league.get("country_code")},
        "season": season,
        "available_seasons_reported_by_catalogue": sorted(available_seasons),
        "fixtures_finished": len(finished),
        "fixtures_with_complete_shot_xg": len(covered),
        "provider_teams_mapped": len(team_id_map),
        "xg_fixture_coverage_rate": round(len(covered) / len(finished), 4) if finished else 0.0,
        "shot_data_quality": {
            "shots_with_xg": total_shots,
            "shots_without_xg": shots_without_xg,
            "own_goals_excluded": own_goals_excluded,
            "matches_missing_xg_by_reason": missing_reasons,
        },
        "goals_driven_metrics_same_xg_covered_sample": _metric_summary(goals_predictions),
        "xg_driven_metrics_same_xg_covered_sample": _metric_summary(xg_predictions),
        "production_70_30_blend_metrics_same_xg_covered_sample": _metric_summary(blend_predictions),
        "paired_xg_minus_goals": paired,
        "paired_production_blend_minus_goals": paired_blend,
        "fixtures_evaluated_goals": len(goals_predictions),
        "fixtures_evaluated_xg": len(xg_predictions),
        "fixtures_evaluated_production_blend": len(blend_predictions),
        "common_forecast_fixtures": len(common_ids),
        "methodology": {
            "walk_forward": True,
            "minimum_prior_matches_per_team": 5,
            "history_window": 10,
            "same_fixture_sample": True,
            "same_day_results_added_after_all_daily_forecasts": True,
            "xg_history_feature": "shot-level xG/xGA from strictly prior fixtures only",
            "comparison": "Compares xG-only, actual-goals-only, and the production 70/30 recent xG/goals blend. The blend keeps season venue rates and opponent-strength indices based on actual goals, uses same-venue xG coverage, and applies the production four-match half-life before blending.",
            "market_odds_available": False,
            "profitability_evaluated": False,
            "model_validated": False,
        },
        "limitations": [
            "Single competition and single historical season; sample size may be too small for stable inference.",
            "PitchAPI historical coverage is limited to seasons exposed by its current API catalogue.",
            "No historical bookmaker odds are supplied by this dataset; market superiority, ROI and CLV are not evaluated.",
            "The 70/30 blend walk-forward uses the production recent-form blend and goals-based season rates, but the dataset is one competition and one season; results remain exploratory and are not sufficient to tune the blend weight.",
            "The result is exploratory and cannot enable VALUE_BET or establish profitability.",
        ],
        "forecast_generated": False,
        "journal_write_performed": False,
        "model_validated": False,
    }


async def _main(season: str, league_name: str) -> int:
    report = await run_evaluation(season=season, league_name=league_name)
    output_path = Path("pitchapi_xg_historical_report.json")
    output_path.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
    print(json.dumps(report, indent=2, ensure_ascii=False))
    return 0 if report.get("success") else 1


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--season", default="2025/2026")
    parser.add_argument("--league", default="Champions League")
    args = parser.parse_args()
    raise SystemExit(asyncio.run(_main(args.season, args.league)))
