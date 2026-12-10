"""Run a two-season, chronological calibration/holdout evaluation.

2024/25 is used only to fit one-parameter temperature scalers. 2025/26 is a
strictly later holdout. Public Football-Data.co.uk odds are historical market
references. The report evaluates probabilities, not ROI.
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
        "method": "paired percentile bootstrap; resample match-level paired differences",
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
    """Write an explicit disabled report; do not download unapproved results."""
    output = {
        "status": "SOURCE_NOT_APPROVED",
        "validation_status": "UNAVAILABLE",
        "data_provider": "DISABLED",
        "required_results_source": "Sportradar",
        "required_xg_source": "StatZ",
        "reason": (
            "The former evaluation downloaded Football-Data.co.uk results and historical odds. "
            "Those results are outside the approved source architecture. No data was downloaded "
            "and no model validation was performed."
        ),
        "profitability_evaluated": False,
    }
    Path("historical_backtest_report.json").write_text(
        json.dumps(output, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(json.dumps(output, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    asyncio.run(main())
