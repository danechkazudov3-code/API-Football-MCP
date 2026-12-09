import pytest

from scripts.run_pitchapi_xg_historical_evaluation import (
    _build_fixture,
    _metric_summary,
    _paired_bootstrap,
)


def _fixture_prediction(fixture_id, home_probability=0.5):
    away_probability = 0.3
    draw_probability = 1.0 - home_probability - away_probability
    return {
        "fixture_id": fixture_id,
        "probabilities": {
            "home_win": home_probability,
            "draw": draw_probability,
            "away_win": away_probability,
            "over_2_5": 0.55,
        },
        "actual_result": "home_win",
        "actual_over_2_5": True,
    }


def test_build_fixture_preserves_exact_scores_team_ids_and_shot_xg():
    match = {
        "id": "fixture-101",
        "time_utc": "2025-11-04T20:00:00Z",
        "home_team": {"id": 11, "name": "Home FC"},
        "away_team": {"id": 22, "name": "Away FC"},
        "score_home": 2,
        "score_away": 1,
    }
    stats = {
        "home_xg": 1.75, "away_xg": 0.84,
        "shots": 19, "shots_without_xg": 1, "own_goals_excluded": 0,
    }
    result = _build_fixture(match, stats, 2)
    assert result["fixture"]["id"] == "fixture-101"
    assert result["fixture"]["status"]["short"] == "FT"
    assert result["teams"]["home"]["id"] == 11
    assert result["teams"]["away"]["id"] == 22
    assert result["goals"] == {"home": 2, "away": 1}
    assert result["xg_home"] == pytest.approx(1.75)
    assert result["xg_away"] == pytest.approx(0.84)


def test_build_fixture_maps_opaque_pitchapi_team_ids_to_stable_integers():
    match = {
        "id": "fixture-103", "date": "2025-11-06",
        "home_team": {"id": "team_alpha", "name": "Home FC"},
        "away_team": {"id": "team_beta", "name": "Away FC"},
        "score_home": 1, "score_away": 2,
    }
    result = _build_fixture(
        match, {"home_xg": 0.9, "away_xg": 1.4}, 2,
        team_id_map={"team_alpha": 101, "team_beta": 202},
    )
    assert result["teams"]["home"]["id"] == 101
    assert result["teams"]["away"]["id"] == 202


def test_build_fixture_rejects_missing_or_implausible_xg():
    match = {
        "id": "fixture-102", "date": "2025-11-05",
        "home_team": {"id": 11, "name": "Home FC"},
        "away_team": {"id": 22, "name": "Away FC"},
        "score_home": 0, "score_away": 0,
    }
    assert _build_fixture(match, {"home_xg": None, "away_xg": 0.5}, 2) is None
    assert _build_fixture(match, {"home_xg": 11.0, "away_xg": 0.5}, 2) is None


def test_metric_summary_reports_probability_scores_without_profitability():
    predictions = [_fixture_prediction("a"), _fixture_prediction("b", 0.6)]
    result = _metric_summary(predictions)
    assert result["sample_size"] == 2
    assert result["1x2_brier_score"] is not None
    assert result["1x2_log_loss"] is not None
    assert result["over_2_5_brier_score"] == pytest.approx(0.2025)


def test_paired_bootstrap_is_zero_when_xg_and_goals_predictions_are_identical():
    predictions = [_fixture_prediction(str(i)) for i in range(10)]
    result = _paired_bootstrap(predictions, predictions, iterations=200, seed=7)
    assert result["sample_size"] == 10
    for metric in ("brier", "log_loss", "over_2_5_brier"):
        assert result[metric]["xg_minus_goals_mean"] == pytest.approx(0.0)
        assert result[metric]["paired_bootstrap_95ci"]["lower"] == pytest.approx(0.0)
        assert result[metric]["paired_bootstrap_95ci"]["upper"] == pytest.approx(0.0)



def test_paired_bootstrap_supports_production_blend_label():
    goals = [_fixture_prediction(str(i), 0.5) for i in range(10)]
    blend = [_fixture_prediction(str(i), 0.55) for i in range(10)]
    result = _paired_bootstrap(
        goals, blend, iterations=200, seed=9, comparison_label="xg_blend"
    )
    assert result["sample_size"] == 10
    assert "xg_blend_minus_goals_mean" in result["brier"]
    assert result["brier"]["xg_blend_minus_goals_mean"] < 0
