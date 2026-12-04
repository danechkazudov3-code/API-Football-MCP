import pytest

from scripts.run_historical_evaluation import (
    _apply_dixon_coles,
    _paired_bootstrap_mean_ci,
    _apply_market_blend,
    _dixon_coles_tau,
    _evaluate_predictions,
    _fit_dixon_coles_rho,
    _fit_market_blend_weight,
    _fit_temperature_1x2,
    _fit_temperature_over25,
    _temperature_scale_1x2,
    _temperature_scale_binary,
)


def test_multiclass_temperature_scaling_preserves_simplex_and_softens_confidence():
    probabilities = {"home_win": 0.8, "draw": 0.1, "away_win": 0.1}

    unchanged = _temperature_scale_1x2(probabilities, 1.0)
    softened = _temperature_scale_1x2(probabilities, 2.0)

    assert unchanged == pytest.approx(probabilities)
    assert sum(softened.values()) == pytest.approx(1.0)
    assert softened["home_win"] < probabilities["home_win"]
    assert softened["draw"] > probabilities["draw"]


def test_binary_temperature_scaling_moves_probability_toward_half():
    assert _temperature_scale_binary(0.8, 1.0) == pytest.approx(0.8)
    assert _temperature_scale_binary(0.8, 2.0) == pytest.approx(2 / 3)
    assert _temperature_scale_binary(0.8, 2.0) < 0.8


def test_temperature_fit_uses_only_training_outcomes():
    predictions = [
        {
            "probabilities": {
                "home_win": 0.8, "draw": 0.1, "away_win": 0.1,
                "over_2_5": 0.9,
            },
            "actual_result": "draw",
            "actual_over_2_5": False,
        }
        for _ in range(20)
    ]

    assert _fit_temperature_1x2(predictions) > 1.0
    assert _fit_temperature_over25(predictions) > 1.0


def test_evaluate_predictions_compares_same_match_market_without_roi_claim():
    predictions = [{
        "probabilities": {
            "home_win": 0.5, "draw": 0.3, "away_win": 0.2,
            "over_2_5": 0.6,
        },
        "actual_result": "home_win",
        "actual_over_2_5": True,
        "market_probabilities": {"home": 0.4, "draw": 0.3, "away": 0.3},
        "historical_odds_source": "Football-Data.co.uk avg_closing odds",
        "historical_odds_timing": "closing",
    }]

    report = _evaluate_predictions(predictions)

    assert report["sample_size"] == 1
    assert report["metrics"]["1x2_accuracy"] == 1.0
    assert report["market_comparison"]["matches_compared"] == 1
    assert report["market_comparison"]["market_no_vig_brier"] == pytest.approx(0.54)
    assert report["market_comparison"]["odds_source_counts"] == {
        "Football-Data.co.uk avg_closing odds": 1
    }
    assert report["odds_coverage_rate"] == 1.0



def test_dixon_coles_tau_adjusts_only_the_four_low_score_cells():
    args = (1.4, 1.1, -0.08)
    assert _dixon_coles_tau(0, 0, *args) > 1.0
    assert _dixon_coles_tau(0, 1, *args) < 1.0
    assert _dixon_coles_tau(1, 0, *args) < 1.0
    assert _dixon_coles_tau(1, 1, *args) > 1.0
    assert _dixon_coles_tau(2, 1, *args) == 1.0


def test_dixon_coles_rho_is_fitted_from_training_results_only():
    training = [
        {
            "goal_rates": {"lambda_home": 1.4, "lambda_away": 1.1},
            "actual_score": [0, 0],
        }
        for _ in range(10)
    ]

    fit = _fit_dixon_coles_rho(training)

    assert fit["training_matches"] == 10
    assert -0.15 <= fit["rho"] <= 0.0
    assert fit["rho"] < 0.0


def test_dixon_coles_probabilities_are_rebuilt_from_goal_rates():
    row = {
        "goal_rates": {"lambda_home": 1.4, "lambda_away": 1.1},
        "probabilities": {
            "home_win": 0.4, "draw": 0.3, "away_win": 0.3,
            "over_2_5": 0.5,
        },
        "actual_result": "home_win",
        "actual_over_2_5": True,
    }

    adjusted = _apply_dixon_coles([row], -0.05)[0]

    assert adjusted["model_method"] == "opponent_adjusted_time_weighted_dixon_coles_v1"
    assert sum(adjusted["probabilities"][key] for key in ("home_win", "draw", "away_win")) == pytest.approx(1.0)
    assert adjusted["probabilities"] != row["probabilities"]



def test_market_blend_weight_uses_only_training_predictions():
    training = [
        {
            "probabilities": {
                "home_win": 0.1, "draw": 0.8, "away_win": 0.1,
                "over_2_5": 0.5,
            },
            "market_probabilities": {"home": 0.8, "draw": 0.1, "away": 0.1},
            "actual_result": "home_win",
        }
        for _ in range(10)
    ]

    fit = _fit_market_blend_weight(training, temperature_1x2=1.0)

    assert fit["model_weight"] == 0.0
    assert fit["market_weight"] == 1.0
    assert fit["training_matches"] == 10


def test_market_blend_weight_can_select_model_when_it_adds_signal():
    training = [
        {
            "probabilities": {
                "home_win": 0.8, "draw": 0.1, "away_win": 0.1,
                "over_2_5": 0.5,
            },
            "market_probabilities": {"home": 0.1, "draw": 0.8, "away": 0.1},
            "actual_result": "home_win",
        }
        for _ in range(10)
    ]

    fit = _fit_market_blend_weight(training, temperature_1x2=1.0)

    assert fit["model_weight"] == 1.0
    assert fit["market_weight"] == 0.0


def test_market_blend_preserves_probability_simplex_and_calibrates_total():
    row = {
        "probabilities": {
            "home_win": 0.8, "draw": 0.1, "away_win": 0.1,
            "over_2_5": 0.8,
        },
        "market_probabilities": {"home": 0.4, "draw": 0.3, "away": 0.3},
        "actual_result": "home_win",
        "actual_over_2_5": True,
    }

    blended = _apply_market_blend(
        [row], model_weight=0.25, temperature_1x2=1.0, temperature_over25=2.0
    )[0]["probabilities"]

    assert blended["home_win"] == pytest.approx(0.5)
    assert blended["draw"] == pytest.approx(0.25)
    assert blended["away_win"] == pytest.approx(0.25)
    assert sum(blended[key] for key in ("home_win", "draw", "away_win")) == pytest.approx(1.0)
    assert blended["over_2_5"] == pytest.approx(2 / 3)



def test_paired_bootstrap_ci_is_deterministic_and_reflects_constant_difference():
    differences = [0.1] * 25

    first = _paired_bootstrap_mean_ci(differences, iterations=500)
    second = _paired_bootstrap_mean_ci(differences, iterations=500)

    assert first == second
    assert first["sample_size"] == 25
    assert first["lower"] == pytest.approx(0.1)
    assert first["upper"] == pytest.approx(0.1)
    assert first["confidence_level"] == 0.95


def test_paired_bootstrap_ci_handles_one_match_and_empty_samples():
    one = _paired_bootstrap_mean_ci([0.25])
    empty = _paired_bootstrap_mean_ci([])

    assert one["lower"] == pytest.approx(0.25)
    assert one["upper"] == pytest.approx(0.25)
    assert empty["sample_size"] == 0
    assert empty["lower"] is None
    assert empty["upper"] is None


def test_paired_bootstrap_ci_rejects_invalid_values_and_settings():
    with pytest.raises(ValueError):
        _paired_bootstrap_mean_ci([float("nan")])
    with pytest.raises(ValueError):
        _paired_bootstrap_mean_ci([0.1], confidence=1.0)
    with pytest.raises(ValueError):
        _paired_bootstrap_mean_ci([0.1], iterations=0)



def test_evaluate_predictions_compares_over_under_market_with_paired_uncertainty():
    predictions = [{
        "probabilities": {
            "home_win": 0.5, "draw": 0.3, "away_win": 0.2,
            "over_2_5": 0.6,
        },
        "actual_result": "home_win",
        "actual_over_2_5": True,
        "market_probabilities": None,
        "market_total_probabilities": {
            "over_2_5": 0.5, "under_2_5": 0.5,
        },
        "historical_total_odds_source": "Football-Data.co.uk avg_closing total-goals odds",
        "historical_total_odds_timing": "closing",
    }]

    report = _evaluate_predictions(predictions)

    comparison = report["market_total_comparison"]
    assert comparison["matches_compared"] == 1
    assert comparison["model_minus_market_log_loss"] < 0
    assert comparison["model_minus_market_brier"] < 0
    assert comparison["model_minus_market_log_loss_paired_bootstrap_95ci"]["sample_size"] == 1
    assert comparison["odds_source_counts"] == {
        "Football-Data.co.uk avg_closing total-goals odds": 1
    }
    assert report["total_odds_coverage"] == 1


def test_evaluate_predictions_does_not_invent_total_market_comparison_without_odds():
    predictions = [{
        "probabilities": {
            "home_win": 0.5, "draw": 0.3, "away_win": 0.2,
            "over_2_5": 0.6,
        },
        "actual_result": "home_win",
        "actual_over_2_5": True,
        "market_probabilities": None,
    }]

    report = _evaluate_predictions(predictions)

    assert report["market_total_comparison"] is None
    assert report["total_odds_coverage"] == 0
