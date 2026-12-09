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

from tools.backtesting import (
    _form,
    _historical_opponent_strengths,
    _fixture_parts,
    run_walk_forward_backtest,
)
from tools.poisson_model import (
    adjust_recent_form_for_opponents,
    adjust_recent_xg_form,
    forecast_from_recent_form,
)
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
            "xg_minus_goals_mean": mean(values),
            "paired_bootstrap_95ci": {
                "lower": samples[int(0.025 * (iterations - 1))],
                "upper": samples[int(0.975 * (iterations - 1))],
            },
            "interpretation": "Negative values favour the xG-driven model.",
        }
    return result


def _live_style_walk_forward(fixtures: list[dict[str, Any]]) -> dict[str, Any]:
    """Mirror the live Open-Matchday goals + optional PitchAPI 70/30 xG path."""
    from itertools import groupby

    ordered = sorted(
        (item for item in fixtures if _fixture_parts(item)),
        key=lambda item: _fixture_parts(item)[0],
    )
    team_history: dict[tuple[str, int], list[dict[str, Any]]] = {}
    league_history: dict[str, list[tuple[float, float]]] = {}
    goals_predictions: list[dict[str, Any]] = []
    blend_predictions: list[dict[str, Any]] = []
    xg_used_count = 0

    for _match_day, day_iter in groupby(
        ordered, key=lambda item: _fixture_parts(item)[0][:10]
    ):
        day_items = list(day_iter)
        day_results = []
        for item in day_items:
            parts = _fixture_parts(item)
            if parts is None:
                continue
            date_value, home_id, away_id, home_goals, away_goals = parts
            league_id = str((item.get("league") or {}).get("id", "unknown"))
            home_key, away_key = (league_id, home_id), (league_id, away_id)
            home_hist = team_history.get(home_key, [])
            away_hist = team_history.get(away_key, [])
            league_hist = league_history.get(league_id, [])

            if len(home_hist) >= 5 and len(away_hist) >= 5 and league_hist:
                league_baseline = sum(h + a for h, a in league_hist) / (2 * len(league_hist))
                strengths = _historical_opponent_strengths(
                    team_history, league_id, league_baseline
                )

                # Match the live Open-Matchday selector: keep the latest ten
                # all-venue games and latest ten games at the relevant venue.
                home_all = home_hist[-10:]
                away_all = away_hist[-10:]
                home_venue_rows = [row for row in home_hist if row.get("venue") == "home"][-10:]
                away_venue_rows = [row for row in away_hist if row.get("venue") == "away"][-10:]
                home_venue_specific = len(home_venue_rows) >= 3
                away_venue_specific = len(away_venue_rows) >= 3
                home_source = home_venue_rows if home_venue_specific else home_all
                away_source = away_venue_rows if away_venue_specific else away_all

                home_form = _form(home_source, "home", 10)
                away_form = _form(away_source, "away", 10)
                home_form.update({
                    "venue_specific": home_venue_specific,
                    "venue_filter": "home" if home_venue_specific else None,
                })
                away_form.update({
                    "venue_specific": away_venue_specific,
                    "venue_filter": "away" if away_venue_specific else None,
                })
                home_form = adjust_recent_form_for_opponents(home_form, strengths)
                away_form = adjust_recent_form_for_opponents(away_form, strengths)

                goals_forecast = forecast_from_recent_form(home_form, away_form)
                # Production PitchAPI asks for the last five matches across
                # venues, then filters xG to the same scope as the goals form.
                home_xg = adjust_recent_xg_form({
                    "source": "PitchAPI",
                    "recent_matches": [
                        {
                            "date": row.get("date"), "venue": row.get("venue"),
                            "xg_for": row.get("xg_for"), "xg_against": row.get("xg_against"),
                        }
                        for row in home_hist[-5:]
                    ],
                }, venue=home_form.get("venue_filter"))
                away_xg = adjust_recent_xg_form({
                    "source": "PitchAPI",
                    "recent_matches": [
                        {
                            "date": row.get("date"), "venue": row.get("venue"),
                            "xg_for": row.get("xg_for"), "xg_against": row.get("xg_against"),
                        }
                        for row in away_hist[-5:]
                    ],
                }, venue=away_form.get("venue_filter"))
                blend_home_form = {**home_form, **home_xg}
                blend_away_form = {**away_form, **away_xg}
                blend_forecast = forecast_from_recent_form(
                    blend_home_form, blend_away_form
                )

                actual_result = (
                    "home_win" if home_goals > away_goals
                    else "away_win" if home_goals < away_goals
                    else "draw"
                )
                common = {
                    "fixture_id": str((item.get("fixture") or {}).get("id")),
                    "date": date_value,
                    "actual_result": actual_result,
                    "actual_over_2_5": home_goals + away_goals >= 3,
                }
                if goals_forecast.get("available"):
                    goals_predictions.append({
                        **common,
                        "probabilities": goals_forecast["market_probabilities"],
                    })
                if blend_forecast.get("available"):
                    blend_predictions.append({
                        **common,
                        "probabilities": blend_forecast["market_probabilities"],
                        "xg_matches_home": blend_forecast.get("goal_rates", {}).get("xg_matches_home"),
                        "xg_matches_away": blend_forecast.get("goal_rates", {}).get("xg_matches_away"),
                        "xg_venue_filter_home": blend_forecast.get("goal_rates", {}).get("xg_venue_filter_home"),
                        "xg_venue_filter_away": blend_forecast.get("goal_rates", {}).get("xg_venue_filter_away"),
                    })
                    if blend_forecast.get("goal_rates", {}).get("xg_form_used"):
                        xg_used_count += 1

            day_results.append((league_id, home_id, away_id, home_goals, away_goals, item))

        # No same-day result or xG is available to any forecast from that day.
        for league_id, home_id, away_id, home_goals, away_goals, item in day_results:
            xg_home = float(item["xg_home"])
            xg_away = float(item["xg_away"])
            team_history.setdefault((league_id, home_id), []).append({
                "date": _fixture_parts(item)[0],
                "scored": home_goals, "conceded": away_goals,
                "opponent_id": away_id, "venue": "home",
                "xg_for": xg_home, "xg_against": xg_away,
            })
            team_history.setdefault((league_id, away_id), []).append({
                "date": _fixture_parts(item)[0],
                "scored": away_goals, "conceded": home_goals,
                "opponent_id": home_id, "venue": "away",
                "xg_for": xg_away, "xg_against": xg_home,
            })
            league_history.setdefault(league_id, []).append((home_goals, away_goals))

    return {
        "goals_predictions": goals_predictions,
        "production_blend_predictions": blend_predictions,
        "xg_used_forecasts": xg_used_count,
    }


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
    goals_predictions = goals_report.get("predictions") or []
    xg_predictions = xg_report.get("predictions") or []
    paired = _paired_bootstrap(goals_predictions, xg_predictions)
    live_style = _live_style_walk_forward(covered)
    live_goals = live_style["goals_predictions"]
    production_blend = live_style["production_blend_predictions"]
    paired_blend = _paired_bootstrap(live_goals, production_blend)
    live_common_ids = {
        str(row.get("fixture_id")) for row in live_goals
    } & {
        str(row.get("fixture_id")) for row in production_blend
    }
    common_ids = {
        str(row.get("fixture_id")) for row in goals_predictions
    } & {
        str(row.get("fixture_id")) for row in xg_predictions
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
        "paired_xg_minus_goals": paired,
        "production_live_70_30_blend_metrics": _metric_summary(production_blend),
        "production_live_goals_only_metrics": _metric_summary(live_goals),
        "paired_production_blend_minus_goals": paired_blend,
        "production_blend_xg_used_forecasts": live_style["xg_used_forecasts"],
        "production_blend_common_forecast_fixtures": len(live_common_ids),
        "fixtures_evaluated_goals": len(goals_predictions),
        "fixtures_evaluated_xg": len(xg_predictions),
        "common_forecast_fixtures": len(common_ids),
        "historical_backtest_forecasts_generated": len(xg_predictions),
        "production_blend_backtest_forecasts_generated": len(production_blend),
        "live_forecast_generated": False,
        "methodology": {
            "walk_forward": True,
            "minimum_prior_matches_per_team": 5,
            "history_window": 10,
            "same_fixture_sample": True,
            "same_day_results_added_after_all_daily_forecasts": True,
            "xg_history_feature": "shot-level xG/xGA from strictly prior fixtures only",
            "comparison": "Includes an xG-only alternative comparison and a separate walk-forward replay of the production Open-Matchday 70/30 xG/goals blend with venue-matched xG scope.",
            "market_odds_available": False,
            "profitability_evaluated": False,
            "model_validated": False,
        },
        "limitations": [
            "Single competition and single historical season; sample size may be too small for stable inference.",
            "PitchAPI historical coverage is limited to seasons exposed by its current API catalogue.",
            "No historical bookmaker odds are supplied by this dataset; market superiority, ROI and CLV are not evaluated.",
            "The 70/30 replay mirrors the current Open-Matchday selector and xG venue filter, but remains a single-season UCL sample and is not an independent profitability validation.",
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
