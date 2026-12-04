import pytest

from scripts.run_historical_evaluation import (
    _evaluate_predictions,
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
