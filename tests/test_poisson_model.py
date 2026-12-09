import pytest
from tools.poisson_model import (
    build_score_matrix, derive_market_probabilities, estimate_goal_rates,
    forecast_from_recent_form, extract_team_rates, extract_league_goal_baseline,
    extract_standings_team_strengths, adjust_recent_form_for_opponents, adjust_recent_xg_form,
)


def _form(scored, conceded, count=5):
    return {"available": True, "average_goals_scored": scored,
            "average_goals_conceded": conceded, "matches_played": count}


def test_recent_form_fallback_is_shrunk_and_home_adjusted():
    result = estimate_goal_rates(_form(2.0, 1.0), _form(1.0, 2.0))
    assert result["available"] is True
    assert result["method"] == "opponent_adjusted_time_weighted_recent_form_fallback"
    assert result["lambda_home"] > result["lambda_away"]
    assert result["home_advantage"] == 1.08


def test_league_normalized_rates_use_venue_splits_and_opponent_defence():
    home = {"available": True, "scored_home": 2.0, "scored_away": 1.0,
            "conceded_home": 0.8, "conceded_away": 1.4}
    away = {"available": True, "scored_home": 1.4, "scored_away": 1.2,
            "conceded_home": 1.1, "conceded_away": 1.6}
    result = estimate_goal_rates(
        {**_form(1.5, 1.0), "venue_specific": True},
        {**_form(1.2, 1.4), "venue_specific": True},
        home_team_rates=home, away_team_rates=away,
        league_baseline=1.35, home_advantage=1.08,
    )
    assert result["available"] is True
    assert result["method"] == "venue_season_rates_blended_with_opponent_adjusted_recent_form"
    season_home = 2.0 * 1.6 / 1.35
    recent_home = (1.5 + 1.4) / 2
    season_away = 1.2 * 0.8 / 1.35
    recent_away = (1.2 + 1.0) / 2
    assert result["lambda_home"] == pytest.approx(0.825 * season_home + 0.175 * recent_home, abs=1e-4)
    assert result["lambda_away"] == pytest.approx(0.825 * season_away + 0.175 * recent_away, abs=1e-4)
    assert result["recent_form_weight"] == pytest.approx(0.175)
    assert result["lambda_home_season"] == pytest.approx(season_home, abs=5e-5)
    assert result["lambda_away_season"] == pytest.approx(season_away, abs=5e-5)
    assert result["season_venue_rates_home_advantage_applied"] is False
    assert result["recent_home_advantage_factor"] == pytest.approx(1.0)


def test_recent_form_home_advantage_respects_venue_specific_inputs():
    all_venue = estimate_goal_rates(_form(1.5, 1.0), _form(1.2, 1.4), home_advantage=1.08)
    venue_split = estimate_goal_rates(
        {**_form(1.5, 1.0), "venue_specific": True},
        {**_form(1.2, 1.4), "venue_specific": True},
        home_advantage=1.08,
    )
    mixed = estimate_goal_rates(
        {**_form(1.5, 1.0), "venue_specific": True},
        _form(1.2, 1.4),
        home_advantage=1.08,
    )

    assert all_venue["recent_home_advantage_factor"] == pytest.approx(1.08)
    assert venue_split["recent_home_advantage_factor"] == pytest.approx(1.0)
    assert mixed["recent_home_advantage_factor"] == pytest.approx(1.08 ** 0.5)
    assert all_venue["lambda_home"] > venue_split["lambda_home"]
    assert all_venue["lambda_away"] < venue_split["lambda_away"]


def test_extract_team_rates_from_api_football_shape():
    result = extract_team_rates({"success": True, "data": [{
        "goals": {
            "for": {"average": {"home": "1.8", "away": "1.2"}},
            "against": {"average": {"home": "0.7", "away": "1.4"}},
        }
    }]})
    assert result == {"available": True, "scored_home": 1.8, "scored_away": 1.2,
                      "conceded_home": 0.7, "conceded_away": 1.4}


def test_extract_league_goal_baseline_from_standings():
    result = extract_league_goal_baseline({"success": True, "data": [{
        "league": {"standings": [[
            {"all": {"played": 10, "goals": {"for": 20}}},
            {"all": {"played": 10, "goals": {"for": 10}}},
        ]]}
    }]})
    assert result["available"] is True
    assert result["goals_per_team_match"] == pytest.approx(1.5)


def test_missing_form_and_season_data_returns_unavailable():
    result = estimate_goal_rates(_form(1.5, 1.0), {"available": False})
    assert result["available"] is False


def test_score_matrix_and_market_probabilities_are_normalized():
    matrix = build_score_matrix(1.4, 1.1)
    assert sum(map(sum, matrix["matrix"])) == pytest.approx(1.0)
    markets = derive_market_probabilities(matrix)
    assert markets["home_win"] + markets["draw"] + markets["away_win"] == pytest.approx(1.0)
    assert markets["over_2_5"] + markets["under_2_5"] == pytest.approx(1.0)
    assert markets["btts_yes"] + markets["btts_no"] == pytest.approx(1.0)


def test_dixon_coles_adjusts_only_low_score_cells_and_renormalizes():
    poisson = build_score_matrix(1.4, 1.1)
    dixon_coles = build_score_matrix(1.4, 1.1, dixon_coles_rho=-0.08)

    assert sum(map(sum, dixon_coles["matrix"])) == pytest.approx(1.0)
    assert dixon_coles["dixon_coles_rho"] == pytest.approx(-0.08)
    assert dixon_coles["matrix"][0][0] > poisson["matrix"][0][0]
    assert dixon_coles["matrix"][0][1] < poisson["matrix"][0][1]
    assert dixon_coles["matrix"][1][0] < poisson["matrix"][1][0]
    assert dixon_coles["matrix"][1][1] > poisson["matrix"][1][1]
    markets = derive_market_probabilities(dixon_coles)
    assert markets["home_win"] + markets["draw"] + markets["away_win"] == pytest.approx(1.0)


def test_dixon_coles_rejects_rho_outside_safe_negative_range():
    with pytest.raises(ValueError):
        build_score_matrix(1.4, 1.1, dixon_coles_rho=0.01)
    with pytest.raises(ValueError):
        build_score_matrix(1.4, 1.1, dixon_coles_rho=-0.16)


def test_forecast_can_use_optional_dixon_coles_without_changing_default():
    poisson = forecast_from_recent_form(_form(1.8, 1.0), _form(1.2, 1.5))
    dixon_coles = forecast_from_recent_form(
        _form(1.8, 1.0), _form(1.2, 1.5), dixon_coles_rho=-0.05
    )

    assert poisson["model"] == "opponent_adjusted_time_weighted_poisson_v3"
    assert dixon_coles["model"] == "opponent_adjusted_time_weighted_dixon_coles_v1"
    assert dixon_coles["score_matrix"]["dixon_coles_rho"] == pytest.approx(-0.05)


def test_invalid_rates_are_rejected():
    with pytest.raises(ValueError):
        build_score_matrix(0, 1.0)


def test_forecast_shows_candidates_but_does_not_claim_value():
    result = forecast_from_recent_form(_form(1.8, 1.0), _form(1.2, 1.5))
    assert result["available"] is True
    assert result["validated"] is False
    assert len(result["candidates"]) == 46
    assert result["primary_forecast"]["status"] == "WATCHLIST"
    assert result["primary_forecast"]["odds"] is None



def test_extract_standings_team_strengths_creates_attack_and_defence_indices():
    result = extract_standings_team_strengths({"success": True, "data": [{
        "league": {"standings": [[
            {"team": {"id": 10}, "all": {"played": 10, "goals": {"for": 20, "against": 10}}},
            {"team": {"id": 20}, "all": {"played": 10, "goals": {"for": 10, "against": 20}}},
        ]]}
    }]})
    assert result["available"] is True
    assert result["league_baseline"] == pytest.approx(1.5)
    assert result["teams"][10]["attack_index"] == pytest.approx(20 / 10 / 1.5)
    assert result["teams"][20]["defence_index"] == pytest.approx(20 / 10 / 1.5)


def test_recent_form_is_recency_weighted_and_adjusted_for_opponent_strength():
    form = {
        "available": True, "matches_played": 2,
        "matches": [
            {"date": "2026-10-01", "opponent_id": 1, "scored": 2, "conceded": 1},
            {"date": "2026-10-08", "opponent_id": 2, "scored": 1, "conceded": 2},
        ],
    }
    strengths = {
        1: {"attack_index": 0.5, "defence_index": 2.0},
        2: {"attack_index": 2.0, "defence_index": 0.5},
    }
    result = adjust_recent_form_for_opponents(form, strengths)
    older_weight = 0.5 ** (1 / 4)
    expected_scored = (1.0 / 0.60 + (2.0 / 1.60) * older_weight) / (1 + older_weight)
    expected_conceded = (2.0 / 1.60 + (1.0 / 0.60) * older_weight) / (1 + older_weight)
    assert result["average_goals_scored"] == pytest.approx(expected_scored, abs=1e-4)
    assert result["average_goals_conceded"] == pytest.approx(expected_conceded, abs=1e-4)
    assert result["opponent_adjusted_matches"] == 2
    assert result["neutral_opponent_matches"] == 0



def test_recent_form_adjustment_accepts_string_opponent_keys():
    form = {
        "available": True, "matches_played": 1,
        "matches": [{"date": "2026-10-01", "opponent_id": "Club B", "scored": 2, "conceded": 1}],
    }
    result = adjust_recent_form_for_opponents(form, {
        "Club B": {"attack_index": 1.5, "defence_index": 0.5}
    })
    assert result["opponent_adjustment_available"] is True
    assert result["opponent_adjusted_matches"] == 1
    assert result["average_goals_scored"] == pytest.approx(2 / 0.60, abs=1e-4)
    assert result["average_goals_conceded"] == pytest.approx(1 / 1.5, abs=1e-4)


def test_recent_xg_form_is_time_weighted_and_missing_rows_are_ignored():
    result = adjust_recent_xg_form({
        "source": "PitchAPI",
        "recent_matches": [
            {"date": "2026-10-01", "xg_for": 0.8, "xg_against": 1.2},
            {"date": "2026-10-08", "xg_for": 1.2, "xg_against": 0.8},
            {"date": "2026-10-15", "xg_for": 1.5, "xg_against": 0.5},
            {"date": "2026-10-22", "xg_for": None, "xg_against": None},
        ],
    })
    assert result["xg_form_available"] is True
    assert result["xg_matches_played"] == 3
    assert result["average_xg_for"] == pytest.approx((1.5 + 1.2 * 0.5**0.25 + 0.8 * 0.5**0.5) / (1 + 0.5**0.25 + 0.5**0.5), abs=1e-4)
    assert result["xg_source"] == "PitchAPI"


def test_recent_xg_form_filters_to_requested_venue_before_weighting():
    rows = [
        {"date": "2026-10-01", "venue": "home", "xg_for": 1.0, "xg_against": 0.5},
        {"date": "2026-10-02", "venue": "away", "xg_for": 9.0, "xg_against": 9.0},
        {"date": "2026-10-08", "venue": "home", "xg_for": 1.5, "xg_against": 0.7},
        {"date": "2026-10-09", "venue": "away", "xg_for": 8.0, "xg_against": 8.0},
        {"date": "2026-10-15", "venue": "home", "xg_for": 2.0, "xg_against": 0.8},
    ]
    result = adjust_recent_xg_form({"source": "PitchAPI", "recent_matches": rows}, venue="home")
    assert result["xg_form_available"] is True
    assert result["xg_matches_played"] == 3
    assert result["xg_venue_filter"] == "home"
    assert result["average_xg_for"] == pytest.approx(
        (2.0 + 1.5 * 0.5**0.25 + 1.0 * 0.5**0.5)
        / (1 + 0.5**0.25 + 0.5**0.5), abs=1e-4
    )


def test_recent_xg_form_does_not_fall_back_to_other_venue_when_sample_is_small():
    rows = [
        {"date": "2026-10-01", "venue": "home", "xg_for": 1.0, "xg_against": 0.5},
        {"date": "2026-10-02", "venue": "away", "xg_for": 1.5, "xg_against": 0.7},
        {"date": "2026-10-08", "venue": "away", "xg_for": 2.0, "xg_against": 0.8},
    ]
    result = adjust_recent_xg_form({"recent_matches": rows}, venue="home")
    assert result["xg_form_available"] is False
    assert result["xg_matches_played"] == 1
    assert result["average_xg_for"] is None
    assert result["xg_venue_filter"] == "home"


def test_goal_rates_use_xg_xga_when_both_teams_have_sufficient_coverage():
    home = {
        **_form(1.0, 1.0),
        "xg_form_available": True, "xg_matches_played": 5,
        "average_xg_for": 2.0, "average_xg_against": 0.6,
    }
    away = {
        **_form(1.0, 1.0),
        "xg_form_available": True, "xg_matches_played": 5,
        "average_xg_for": 0.7, "average_xg_against": 1.8,
    }
    result = estimate_goal_rates(home, away)
    assert result["xg_form_used"] is True
    assert result["xg_matches_home"] == 5
    assert result["xg_matches_away"] == 5
    assert result["xg_blend_weight"] == pytest.approx(0.70)
    assert result["method"] == "pitchapi_xg_xga_blended_with_recent_goals_fallback"
    assert result["lambda_home"] > result["lambda_away"]


def test_goal_rates_fall_back_to_goals_if_xg_coverage_is_incomplete():
    home = {
        **_form(1.8, 0.9),
        "xg_form_available": True, "xg_matches_played": 5,
        "average_xg_for": 2.0, "average_xg_against": 0.6,
    }
    away = {
        **_form(1.0, 1.2),
        "xg_form_available": False, "xg_matches_played": 2,
        "average_xg_for": None, "average_xg_against": None,
    }
    result = estimate_goal_rates(home, away)
    assert result["xg_form_used"] is False
    assert result["method"] == "opponent_adjusted_time_weighted_recent_form_fallback"



def test_expanded_market_probabilities_are_consistent_and_cover_required_lines():
    matrix = build_score_matrix(1.45, 1.10)
    markets = derive_market_probabilities(matrix)

    assert markets["home_win"] + markets["draw"] + markets["away_win"] == pytest.approx(1.0)
    assert markets["double_chance_1x"] == pytest.approx(markets["home_win"] + markets["draw"])
    assert markets["double_chance_x2"] == pytest.approx(markets["draw"] + markets["away_win"])
    assert markets["double_chance_12"] == pytest.approx(markets["home_win"] + markets["away_win"])
    for line in ("1_5", "2_5", "3_5"):
        assert markets[f"over_{line}"] + markets[f"under_{line}"] == pytest.approx(1.0)
    for side in ("home", "away"):
        for line in ("0_5", "1_5", "2_5"):
            assert markets[f"{side}_team_over_{line}"] + markets[f"{side}_team_under_{line}"] == pytest.approx(1.0)
    assert markets["asian_home_minus_0_5"] == pytest.approx(markets["home_win"])
    assert markets["asian_away_minus_0_5"] == pytest.approx(markets["away_win"])
    assert markets["btts_yes"] + markets["btts_no"] == pytest.approx(1.0)



def test_european_handicap_three_way_probabilities_sum_to_one():
    markets = derive_market_probabilities(build_score_matrix(1.45, 1.10))
    for side in ("home", "away"):
        for sign in ("plus", "minus"):
            prefix = f"european_{side}_{sign}_1_0_"
            assert sum(markets[prefix + outcome] for outcome in ("win", "draw", "lose")) == pytest.approx(1.0)


def test_forecast_exposes_lambda_sensitivity_for_every_market_without_claiming_confidence_intervals():
    result = forecast_from_recent_form(_form(1.7, 1.0), _form(1.1, 1.4))
    sensitivity = result["lambda_sensitivity"]

    assert sensitivity["method"] == "deterministic_lambda_corner_stress_test"
    assert sensitivity["scenario_count"] == 5
    assert sensitivity["relative_perturbation"] == pytest.approx(0.10)
    assert "not a statistical confidence interval" in sensitivity["interpretation"]
    assert set(sensitivity["markets"]) == set(result["market_probabilities"])

    for candidate in result["candidates"]:
        key = next(
            market_key for market_key, labels in {
                "home_win": ("1X2", "Home win"),
                "draw": ("1X2", "Draw"),
                "away_win": ("1X2", "Away win"),
                "double_chance_1x": ("Double chance", "1X"),
                "double_chance_x2": ("Double chance", "X2"),
                "double_chance_12": ("Double chance", "12"),
                "btts_yes": ("Both teams to score", "Yes"),
                "btts_no": ("Both teams to score", "No"),
            }.items() if labels == (candidate["market"], candidate["selection"])
        ) if candidate["market"] in {"1X2", "Double chance", "Both teams to score"} else None
        if key is not None:
            diagnostic = candidate["lambda_sensitivity"]
            assert diagnostic["probability_min"] <= candidate["model_probability"]
            assert diagnostic["probability_max"] >= candidate["model_probability"]
            assert diagnostic["probability_range"] >= 0
