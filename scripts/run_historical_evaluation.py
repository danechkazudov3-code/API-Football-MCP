"""Run a two-season, chronological calibration/holdout evaluation.

2024/25 is used only to fit one-parameter temperature scalers. 2025/26 is a
strictly later holdout. Public Football-Data.co.uk odds are historical market
references, not PARI prices. The report evaluates probabilities, not ROI.
"""
from __future__ import annotations

import asyncio
import json
import math
import random
import sys
from pathlib import Path
from typing import Any

ROOT_DIR = Path(__file__).resolve().parents[1]
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from tools.backtesting import _calibration_bins, run_walk_forward_backtest
from tools.football_data_provider import DIVISIONS, fetch_football_data_fixtures
from tools.poisson_model import build_score_matrix, derive_market_probabilities


SEASONS = {
    2023: ("2023-08-01", "2024-06-30"),
    2024: ("2024-08-01", "2025-06-30"),
    2025: ("2025-08-01", "2026-06-30"),
}
OUTCOME_KEYS = ("home_win", "draw", "away_win")


def _safe_probability(value: float) -> float:
    return min(1.0 - 1e-9, max(1e-9, float(value)))


def _temperature_scale_1x2(
    probabilities: dict[str, float],
    temperature: float,
) -> dict[str, float]:
    if not math.isfinite(temperature) or temperature <= 0:
        raise ValueError("temperature must be finite and positive.")
    logits = {
        key: math.log(_safe_probability(probabilities[key])) / temperature
        for key in OUTCOME_KEYS
    }
    maximum = max(logits.values())
    weights = {key: math.exp(value - maximum) for key, value in logits.items()}
    total = sum(weights.values())
    return {key: weights[key] / total for key in OUTCOME_KEYS}


def _temperature_scale_binary(probability: float, temperature: float) -> float:
    if not math.isfinite(temperature) or temperature <= 0:
        raise ValueError("temperature must be finite and positive.")
    p = _safe_probability(probability)
    logit = math.log(p / (1.0 - p)) / temperature
    if logit >= 0:
        return 1.0 / (1.0 + math.exp(-logit))
    exp_value = math.exp(logit)
    return exp_value / (1.0 + exp_value)


def _fit_temperature_1x2(predictions: list[dict[str, Any]]) -> float:
    if not predictions:
        raise ValueError("At least one training prediction is required.")
    best_temperature, best_loss = 1.0, math.inf
    for step in range(50, 251):
        temperature = step / 100.0
        loss = 0.0
        for row in predictions:
            scaled = _temperature_scale_1x2(row["probabilities"], temperature)
            loss -= math.log(_safe_probability(scaled[row["actual_result"]]))
        loss /= len(predictions)
        if loss < best_loss:
            best_temperature, best_loss = temperature, loss
    return best_temperature


def _fit_temperature_over25(predictions: list[dict[str, Any]]) -> float:
    if not predictions:
        raise ValueError("At least one training prediction is required.")
    best_temperature, best_loss = 1.0, math.inf
    for step in range(50, 251):
        temperature = step / 100.0
        loss = 0.0
        for row in predictions:
            probability = _temperature_scale_binary(
                row["probabilities"]["over_2_5"], temperature
            )
            target = bool(row["actual_over_2_5"])
            loss -= math.log(_safe_probability(probability if target else 1.0 - probability))
        loss /= len(predictions)
        if loss < best_loss:
            best_temperature, best_loss = temperature, loss
    return best_temperature


def _fit_market_blend_weight(
    training: list[dict[str, Any]],
    temperature_1x2: float,
) -> dict[str, Any]:
    usable = [row for row in training if row.get("market_probabilities")]
    if not usable:
        raise ValueError("No same-match market probabilities available for blend fitting.")
    best_weight, best_loss = 0.0, math.inf
    for step in range(101):
        model_weight = step / 100.0
        loss = 0.0
        for row in usable:
            model = _temperature_scale_1x2(row["probabilities"], temperature_1x2)
            market = row["market_probabilities"]
            blended = {
                "home_win": model_weight * model["home_win"] + (1.0 - model_weight) * market["home"],
                "draw": model_weight * model["draw"] + (1.0 - model_weight) * market["draw"],
                "away_win": model_weight * model["away_win"] + (1.0 - model_weight) * market["away"],
            }
            loss -= math.log(_safe_probability(blended[row["actual_result"]]))
        loss /= len(usable)
        if loss < best_loss:
            best_weight, best_loss = model_weight, loss
    return {
        "model_weight": best_weight,
        "market_weight": 1.0 - best_weight,
        "training_matches": len(usable),
        "training_log_loss": best_loss,
        "fit_metric": "multiclass_log_loss",
        "fit_scope": "2023/24–2024/25 only; no 2025/26 outcomes used for fitting",
    }


def _apply_market_blend(
    predictions: list[dict[str, Any]],
    *,
    model_weight: float,
    temperature_1x2: float,
    temperature_over25: float,
) -> list[dict[str, Any]]:
    blended_rows = []
    for row in predictions:
        market = row.get("market_probabilities")
        if not market:
            continue
        model = _temperature_scale_1x2(row["probabilities"], temperature_1x2)
        updated = dict(row)
        updated["probabilities"] = {
            "home_win": model_weight * model["home_win"] + (1.0 - model_weight) * market["home"],
            "draw": model_weight * model["draw"] + (1.0 - model_weight) * market["draw"],
            "away_win": model_weight * model["away_win"] + (1.0 - model_weight) * market["away"],
            "over_2_5": _temperature_scale_binary(
                row["probabilities"]["over_2_5"], temperature_over25
            ),
        }
        updated["model_method"] = "temperature_calibrated_poisson_market_blend"
        blended_rows.append(updated)
    return blended_rows


def _poisson_probability(rate: float, goals: int) -> float:
    return math.exp(-rate + goals * math.log(rate) - math.lgamma(goals + 1))


def _dixon_coles_tau(
    home_goals: int,
    away_goals: int,
    lambda_home: float,
    lambda_away: float,
    rho: float,
) -> float:
    if home_goals == 0 and away_goals == 0:
        return 1.0 - lambda_home * lambda_away * rho
    if home_goals == 0 and away_goals == 1:
        return 1.0 + lambda_home * rho
    if home_goals == 1 and away_goals == 0:
        return 1.0 + lambda_away * rho
    if home_goals == 1 and away_goals == 1:
        return 1.0 - rho
    return 1.0


def _fit_dixon_coles_rho(predictions: list[dict[str, Any]]) -> dict[str, Any]:
    usable = []
    for row in predictions:
        rates = row.get("goal_rates") or {}
        score = row.get("actual_score")
        if not rates.get("lambda_home") or not rates.get("lambda_away") or not score:
            continue
        lambda_home = float(rates["lambda_home"])
        lambda_away = float(rates["lambda_away"])
        if not (0 < lambda_home <= 4.5 and 0 < lambda_away <= 4.5):
            continue
        usable.append((lambda_home, lambda_away, int(score[0]), int(score[1])))
    if not usable:
        raise ValueError("No valid training goal rates available for Dixon-Coles fitting.")

    best_rho, best_loss = 0.0, math.inf
    for step in range(151):
        rho = -step / 1000.0
        loss = 0.0
        for lambda_home, lambda_away, home_goals, away_goals in usable:
            tau = _dixon_coles_tau(
                home_goals, away_goals, lambda_home, lambda_away, rho
            )
            likelihood = (
                _poisson_probability(lambda_home, home_goals)
                * _poisson_probability(lambda_away, away_goals)
                * tau
            )
            loss -= math.log(_safe_probability(likelihood))
        loss /= len(usable)
        if loss < best_loss:
            best_rho, best_loss = rho, loss
    return {
        "rho": best_rho,
        "training_matches": len(usable),
        "negative_log_likelihood": best_loss,
        "search_range": [-0.15, 0.0],
        "at_search_boundary": best_rho in (-0.15, 0.0),
    }


def _apply_dixon_coles(
    predictions: list[dict[str, Any]],
    rho: float,
) -> list[dict[str, Any]]:
    adjusted = []
    for row in predictions:
        rates = row.get("goal_rates") or {}
        matrix = build_score_matrix(
            float(rates["lambda_home"]),
            float(rates["lambda_away"]),
            dixon_coles_rho=rho,
        )
        updated = dict(row)
        updated["probabilities"] = derive_market_probabilities(matrix)
        updated["model_method"] = "opponent_adjusted_time_weighted_dixon_coles_v1"
        adjusted.append(updated)
    return adjusted


def _paired_bootstrap_mean_ci(
    differences: list[float],
    *,
    confidence: float = 0.95,
    iterations: int = 2000,
    seed: int = 20261204,
) -> dict[str, Any]:
    """Deterministic percentile CI for paired per-match metric differences."""
    if not differences:
        return {"sample_size": 0, "confidence_level": confidence, "lower": None, "upper": None}
    if not 0.0 < confidence < 1.0 or iterations < 1:
        raise ValueError("confidence must be in (0, 1) and iterations must be positive.")
    values = [float(value) for value in differences]
    if not all(math.isfinite(value) for value in values):
        raise ValueError("Bootstrap differences must all be finite.")
    if len(values) == 1:
        mean = values[0]
        return {
            "sample_size": 1, "confidence_level": confidence,
            "lower": mean, "upper": mean, "iterations": iterations,
        }

    rng = random.Random(seed)
    size = len(values)
    means = []
    for _ in range(iterations):
        total = sum(values[rng.randrange(size)] for _ in range(size))
        means.append(total / size)
    means.sort()
    tail = (1.0 - confidence) / 2.0
    lower_index = max(0, min(iterations - 1, int(math.floor(tail * (iterations - 1)))))
    upper_index = max(0, min(iterations - 1, int(math.ceil((1.0 - tail) * (iterations - 1)))))
    return {
        "sample_size": size,
        "confidence_level": confidence,
        "lower": means[lower_index],
        "upper": means[upper_index],
        "iterations": iterations,
        "method": "paired percentile bootstrap; resample match-level model-minus-market differences",
        "seed": seed,
    }


def _evaluate_predictions(
    predictions: list[dict[str, Any]],
    *,
    temperature_1x2: float | None = None,
    temperature_over25: float | None = None,
) -> dict[str, Any]:
    if not predictions:
        return {"sample_size": 0, "metrics": None, "calibration": None, "market_comparison": None, "market_total_comparison": None, "total_odds_coverage": 0}

    evaluated = []
    brier_1x2 = []
    log_loss_1x2 = []
    correct = 0
    brier_over25 = []
    for row in predictions:
        raw = row["probabilities"]
        probs = (
            _temperature_scale_1x2(raw, temperature_1x2)
            if temperature_1x2 is not None else {key: raw[key] for key in OUTCOME_KEYS}
        )
        p_over25 = (
            _temperature_scale_binary(raw["over_2_5"], temperature_over25)
            if temperature_over25 is not None else raw["over_2_5"]
        )
        actual = row["actual_result"]
        brier_1x2.append(sum(
            (probs[key] - (1.0 if key == actual else 0.0)) ** 2
            for key in OUTCOME_KEYS
        ))
        log_loss_1x2.append(-math.log(_safe_probability(probs[actual])))
        correct += max(OUTCOME_KEYS, key=lambda key: probs[key]) == actual
        actual_over25 = bool(row["actual_over_2_5"])
        brier_over25.append((p_over25 - float(actual_over25)) ** 2)
        evaluated.append({
            "probabilities": probs,
            "over_2_5": p_over25,
            "actual_result": actual,
            "actual_over_2_5": actual_over25,
            "market_probabilities": row.get("market_probabilities"),
            "market_total_probabilities": row.get("market_total_probabilities"),
            "historical_total_odds_source": row.get("historical_total_odds_source"),
            "historical_total_odds_timing": row.get("historical_total_odds_timing"),
        })

    classwise = {
        key: _calibration_bins(
            [row["probabilities"][key] for row in evaluated],
            [int(row["actual_result"] == key) for row in evaluated],
        )
        for key in OUTCOME_KEYS
    }
    classwise_ece = [
        item["expected_calibration_error"]
        for item in classwise.values()
        if item["expected_calibration_error"] is not None
    ]
    over25_calibration = _calibration_bins(
        [row["over_2_5"] for row in evaluated],
        [int(row["actual_over_2_5"]) for row in evaluated],
    )

    market_rows = [row for row in evaluated if row["market_probabilities"]]
    market_comparison = None
    if market_rows:
        model_ll = market_ll = model_brier = market_brier = 0.0
        log_loss_differences = []
        brier_differences = []
        for row in market_rows:
            model_probs = row["probabilities"]
            market_probs = row["market_probabilities"]
            actual = row["actual_result"]
            market_key = {"home_win": "home", "draw": "draw", "away_win": "away"}[actual]
            model_match_ll = -math.log(_safe_probability(model_probs[actual]))
            market_match_ll = -math.log(_safe_probability(market_probs[market_key]))
            model_match_brier = sum(
                (model_probs[key] - (1.0 if key == actual else 0.0)) ** 2
                for key in OUTCOME_KEYS
            )
            market_match_brier = sum(
                (market_probs[outcome] - float(actual == result_key)) ** 2
                for outcome, result_key in (
                    ("home", "home_win"), ("draw", "draw"), ("away", "away_win")
                )
            )
            model_ll += model_match_ll
            market_ll += market_match_ll
            model_brier += model_match_brier
            market_brier += market_match_brier
            log_loss_differences.append(model_match_ll - market_match_ll)
            brier_differences.append(model_match_brier - market_match_brier)
        count = len(market_rows)
        model_ll /= count
        market_ll /= count
        model_brier /= count
        market_brier /= count
        market_comparison = {
            "matches_compared": count,
            "model_log_loss": model_ll,
            "market_no_vig_log_loss": market_ll,
            "model_minus_market_log_loss": model_ll - market_ll,
            "model_minus_market_log_loss_paired_bootstrap_95ci": _paired_bootstrap_mean_ci(
                log_loss_differences
            ),
            "model_brier": model_brier,
            "market_no_vig_brier": market_brier,
            "model_minus_market_brier": model_brier - market_brier,
            "model_minus_market_brier_paired_bootstrap_95ci": _paired_bootstrap_mean_ci(
                brier_differences, seed=20261205
            ),
            "interpretation": (
                "Positive model-minus-market differences favour the market. "
                "Intervals are descriptive paired bootstrap uncertainty, not a betting edge or ROI estimate."
            ),
            "odds_source_counts": _counts(
                row.get("historical_odds_source") for row in predictions if row.get("market_probabilities")
            ),
            "odds_timing_counts": _counts(
                row.get("historical_odds_timing") for row in predictions if row.get("market_probabilities")
            ),
        }


    market_total_rows = [
        row for row in evaluated if row["market_total_probabilities"]
    ]
    market_total_comparison = None
    if market_total_rows:
        model_ll = market_ll = model_brier = market_brier = 0.0
        log_loss_differences = []
        brier_differences = []
        for row in market_total_rows:
            model_over = _safe_probability(row["over_2_5"])
            market_over = _safe_probability(
                row["market_total_probabilities"]["over_2_5"]
            )
            actual_over = bool(row["actual_over_2_5"])
            model_probability = model_over if actual_over else 1.0 - model_over
            market_probability = market_over if actual_over else 1.0 - market_over
            model_match_ll = -math.log(_safe_probability(model_probability))
            market_match_ll = -math.log(_safe_probability(market_probability))
            model_match_brier = (model_over - float(actual_over)) ** 2
            market_match_brier = (market_over - float(actual_over)) ** 2
            model_ll += model_match_ll
            market_ll += market_match_ll
            model_brier += model_match_brier
            market_brier += market_match_brier
            log_loss_differences.append(model_match_ll - market_match_ll)
            brier_differences.append(model_match_brier - market_match_brier)
        total_count = len(market_total_rows)
        model_ll /= total_count
        market_ll /= total_count
        model_brier /= total_count
        market_brier /= total_count
        market_total_comparison = {
            "matches_compared": total_count,
            "model_over_2_5_log_loss": model_ll,
            "market_no_vig_over_2_5_log_loss": market_ll,
            "model_minus_market_log_loss": model_ll - market_ll,
            "model_minus_market_log_loss_paired_bootstrap_95ci": _paired_bootstrap_mean_ci(
                log_loss_differences, seed=20261208
            ),
            "model_over_2_5_brier": model_brier,
            "market_no_vig_over_2_5_brier": market_brier,
            "model_minus_market_brier": model_brier - market_brier,
            "model_minus_market_brier_paired_bootstrap_95ci": _paired_bootstrap_mean_ci(
                brier_differences, seed=20261209
            ),
            "interpretation": (
                "Positive model-minus-market differences favour the market. "
                "Intervals are descriptive paired bootstrap uncertainty, not a betting edge or ROI estimate."
            ),
            "odds_source_counts": _counts(
                row.get("historical_total_odds_source")
                for row in predictions if row.get("market_total_probabilities")
            ),
            "odds_timing_counts": _counts(
                row.get("historical_total_odds_timing")
                for row in predictions if row.get("market_total_probabilities")
            ),
        }

    count = len(evaluated)
    return {
        "sample_size": count,
        "metrics": {
            "1x2_brier_score": sum(brier_1x2) / count,
            "1x2_log_loss": sum(log_loss_1x2) / count,
            "1x2_accuracy": correct / count,
            "over_2_5_brier_score": sum(brier_over25) / count,
        },
        "calibration": {
            "1x2_one_vs_rest": classwise,
            "1x2_macro_expected_calibration_error": (
                sum(classwise_ece) / len(classwise_ece) if classwise_ece else None
            ),
            "over_2_5": over25_calibration,
            "warning": "Descriptive diagnostics only; not a validation or profitability claim.",
        },
        "market_comparison": market_comparison,
        "market_total_comparison": market_total_comparison,
        "odds_coverage": len(market_rows),
        "total_odds_coverage": len(market_total_rows),
        "odds_coverage_rate": len(market_rows) / count,
    }


def _counts(values: Any) -> dict[str, int]:
    counts: dict[str, int] = {}
    for value in values:
        key = str(value or "unknown")
        counts[key] = counts.get(key, 0) + 1
    return counts


def _assign_stable_team_ids(fixtures: list[dict[str, Any]]) -> None:
    """Unify team IDs across seasons using league + normalized team name."""
    identifiers: dict[tuple[str, str], int] = {}
    for fixture in fixtures:
        league_id = str((fixture.get("league") or {}).get("id", "unknown"))
        teams = fixture.get("teams") or {}
        for side in ("home", "away"):
            team = teams.get(side) or {}
            name = " ".join(str(team.get("name") or "").casefold().split())
            if not name:
                continue
            key = (league_id, name)
            if key not in identifiers:
                identifiers[key] = len(identifiers) + 1
            team["id"] = identifiers[key]


async def main() -> None:
    league_ids = sorted(DIVISIONS)
    requests = [
        (league_id, season, dates)
        for season, dates in SEASONS.items()
        for league_id in league_ids
    ]
    results = await asyncio.gather(*(
        fetch_football_data_fixtures(
            league_id=league_id,
            season=season,
            from_date=dates[0],
            to_date=dates[1],
        )
        for league_id, season, dates in requests
    ))

    all_fixtures: list[dict[str, Any]] = []
    dataset_summaries: dict[str, Any] = {}
    failures = []
    for (league_id, season, _dates), result in zip(requests, results):
        key = f"{league_id}:{season}"
        if not result.get("success") or not result.get("data"):
            failures.append({
                "league_id": league_id,
                "season": season,
                "error": result.get("error") or "No finished fixtures returned.",
                "url": result.get("url"),
            })
            dataset_summaries[key] = {"success": False, "error": failures[-1]["error"]}
            continue
        fixtures = result["data"]
        all_fixtures.extend(fixtures)
        dataset_summaries[key] = {
            "success": True,
            "league": (fixtures[0].get("league") or {}).get("name"),
            "fixtures": len(fixtures),
            "historical_odds_available": result.get("odds_available", 0),
            "historical_totals_odds_available": result.get("totals_odds_available", 0),
            "source": result.get("source"),
            "url": result.get("url"),
        }

    _assign_stable_team_ids(all_fixtures)
    overall = run_walk_forward_backtest(all_fixtures) if all_fixtures else {
        "success": False, "status": "NO_DATA", "fixtures_evaluated": 0,
    }
    predictions = overall.get("predictions") or []
    training = [
        row for row in predictions
        if "2023-08-01" <= str(row.get("date", ""))[:10] <= "2025-06-30"
    ]
    holdout = [
        row for row in predictions
        if "2025-08-01" <= str(row.get("date", ""))[:10] <= "2026-06-30"
    ]
    if not training or not holdout:
        raise SystemExit("Training or holdout sample is empty; refusing to fit calibration.")

    temperature_1x2 = _fit_temperature_1x2(training)
    temperature_over25 = _fit_temperature_over25(training)
    market_blend_fit = _fit_market_blend_weight(training, temperature_1x2)
    market_blend_holdout = _apply_market_blend(
        holdout,
        model_weight=market_blend_fit["model_weight"],
        temperature_1x2=temperature_1x2,
        temperature_over25=temperature_over25,
    )
    dixon_coles_fit = _fit_dixon_coles_rho(training)
    dixon_coles_training = _apply_dixon_coles(training, dixon_coles_fit["rho"])
    dixon_coles_holdout = _apply_dixon_coles(holdout, dixon_coles_fit["rho"])
    dixon_coles_temperature_1x2 = _fit_temperature_1x2(dixon_coles_training)
    dixon_coles_temperature_over25 = _fit_temperature_over25(dixon_coles_training)
    output = {
        "evaluation": "two_season_chronological_calibration_holdout",
        "training_seasons": ["2023/24", "2024/25"],
        "holdout_season": "2025/26",
        "data_provider": "Football-Data.co.uk",
        "model": {
            "family": "Poisson",
            "variant": "opponent_adjusted_time_weighted_poisson_v3",
            "validation_status": "experimental_unvalidated",
        },
        "team_identity": "Stable IDs remapped by league and normalized team name across seasons.",
        "calibration_training": {
            "method": "one-parameter temperature scaling fitted by training log loss",
            "training_sample_size": len(training),
            "temperature_1x2": temperature_1x2,
            "temperature_over_2_5": temperature_over25,
            "fit_scope": "2023/24–2024/25 only; no 2025/26 outcomes used for fitting",
        },
        "training_metrics_raw": _evaluate_predictions(training),
        "holdout_metrics_raw": _evaluate_predictions(holdout),
        "holdout_market_samples": [
            {
                "date": row.get("date"),
                "league_id": row.get("league_id"),
                "home_team": row.get("home_team"),
                "away_team": row.get("away_team"),
                "actual_score": row.get("actual_score"),
                "actual_result": row.get("actual_result"),
                "market_probabilities": row.get("market_probabilities"),
                "historical_odds": row.get("historical_odds"),
            }
            for row in holdout[:5]
            if row.get("market_probabilities")
        ],
        "dixon_coles_fit": {
            **dixon_coles_fit,
            "fit_scope": "2023/24–2024/25 only; no 2025/26 outcomes used for fitting",
            "calibration_temperature_1x2": dixon_coles_temperature_1x2,
            "calibration_temperature_over_2_5": dixon_coles_temperature_over25,
        },
        "market_blend_fit": market_blend_fit,
        "holdout_metrics_market_blend": _evaluate_predictions(market_blend_holdout),
        "holdout_metrics_dixon_coles_raw": _evaluate_predictions(dixon_coles_holdout),
        "holdout_metrics_dixon_coles_calibrated": _evaluate_predictions(
            dixon_coles_holdout,
            temperature_1x2=dixon_coles_temperature_1x2,
            temperature_over25=dixon_coles_temperature_over25,
        ),
        "holdout_metrics_calibrated": _evaluate_predictions(
            holdout,
            temperature_1x2=temperature_1x2,
            temperature_over25=temperature_over25,
        ),
        "holdout_by_league": {
            str(league_id): {
                "raw": _evaluate_predictions([
                    row for row in holdout if str(row.get("league_id")) == str(league_id)
                ]),
                "calibrated": _evaluate_predictions(
                    [row for row in holdout if str(row.get("league_id")) == str(league_id)],
                    temperature_1x2=temperature_1x2,
                    temperature_over25=temperature_over25,
                ),
                "market_blend": _evaluate_predictions([
                    row for row in market_blend_holdout if str(row.get("league_id")) == str(league_id)
                ]),
                "dixon_coles_raw": _evaluate_predictions([
                    row for row in dixon_coles_holdout if str(row.get("league_id")) == str(league_id)
                ]),
                "dixon_coles_calibrated": _evaluate_predictions(
                    [row for row in dixon_coles_holdout if str(row.get("league_id")) == str(league_id)],
                    temperature_1x2=dixon_coles_temperature_1x2,
                    temperature_over25=dixon_coles_temperature_over25,
                ),
            }
            for league_id in league_ids
        },
        "fixtures_received": len(all_fixtures),
        "predictions_generated": len(predictions),
        "training_sample_size": len(training),
        "holdout_sample_size": len(holdout),
        "data_sets": dataset_summaries,
        "download_failures": failures,
        "odds_policy": (
            "Historical same-source Football-Data.co.uk closing prices are used only "
            "as no-vig market references. They are not PARI prices."
        ),
        "profitability_evaluated": False,
        "interpretation": (
            "Calibration is fitted on 2024/25 and assessed on the later 2025/26 holdout. "
            "No ROI, CLV, staking result, or VALUE_BET validation is claimed."
        ),
    }
    Path("historical_backtest_report.json").write_text(
        json.dumps(output, ensure_ascii=False, indent=2, default=str),
        encoding="utf-8",
    )
    print(json.dumps(output, ensure_ascii=False, indent=2, default=str))
    if failures:
        raise SystemExit(f"Historical evaluation incomplete: {len(failures)} data sets failed.")
    if not overall.get("fixtures_evaluated"):
        raise SystemExit("No usable historical sample was produced.")


if __name__ == "__main__":
    asyncio.run(main())
