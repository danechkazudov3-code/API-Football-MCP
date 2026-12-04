from scripts.run_xg_historical_evaluation import _model_pair_differences


def test_xg_vs_goals_comparison_includes_over_under_25_with_paired_intervals():
    xg_rows = [
        {
            "fixture_id": 1,
            "actual_result": "home_win",
            "actual_over_2_5": True,
            "probabilities": {
                "home_win": 0.6, "draw": 0.2, "away_win": 0.2,
                "over_2_5": 0.8,
            },
        },
        {
            "fixture_id": 2,
            "actual_result": "away_win",
            "actual_over_2_5": False,
            "probabilities": {
                "home_win": 0.2, "draw": 0.2, "away_win": 0.6,
                "over_2_5": 0.2,
            },
        },
    ]
    goals_rows = [
        {
            "fixture_id": 1,
            "actual_result": "home_win",
            "actual_over_2_5": True,
            "probabilities": {
                "home_win": 0.6, "draw": 0.2, "away_win": 0.2,
                "over_2_5": 0.6,
            },
        },
        {
            "fixture_id": 2,
            "actual_result": "away_win",
            "actual_over_2_5": False,
            "probabilities": {
                "home_win": 0.2, "draw": 0.2, "away_win": 0.6,
                "over_2_5": 0.4,
            },
        },
    ]

    result = _model_pair_differences(
        xg_rows,
        goals_rows,
        xg_temperature=1.0,
        goals_temperature=1.0,
        xg_over_temperature=1.0,
        goals_over_temperature=1.0,
    )

    assert result["model_minus_goals_over_2_5_log_loss"] < 0
    assert result["model_minus_goals_over_2_5_brier"] < 0
    assert result["model_minus_goals_over_2_5_log_loss_paired_bootstrap_95ci"]["sample_size"] == 2
    assert result["model_minus_goals_over_2_5_brier_paired_bootstrap_95ci"]["sample_size"] == 2
