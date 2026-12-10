"""Tests for prediction pricing and candidate selection."""

from tools.prediction import evaluate_candidate, select_primary_candidate


def test_candidate_without_probability_is_visible_but_not_priced():
    result = evaluate_candidate({"market": "Totals", "selection": "Over 2.5", "odds": 2.1})
    assert result["status"] == "INSUFFICIENT_DATA"
    assert result["fair_odds"] is None
    assert result["expected_value"] is None


def test_fair_odds_are_preserved_when_bookmaker_odds_are_missing():
    result = evaluate_candidate({
        "market": "Both teams to score", "selection": "Yes",
        "model_probability": 0.522061, "odds": None,
    })
    assert result["status"] == "INSUFFICIENT_DATA"
    assert result["fair_odds"] == 1.9155
    assert result["implied_probability"] is None
    assert result["expected_value"] is None
    assert result["edge"] is None


def test_positive_ev_without_validated_model_is_lean():
    result = evaluate_candidate({
        "market": "1X2", "selection": "Home", "odds": 2.2,
        "model_probability": 0.50, "no_vig_probability": 0.45,
    })
    assert result["expected_value"] == 0.1
    assert result["edge"] == 0.05
    assert result["status"] == "LEAN"


def test_negative_ev_is_no_bet_but_candidate_remains_available():
    result = evaluate_candidate({
        "market": "1X2", "selection": "Away", "odds": 1.7,
        "model_probability": 0.50,
    })
    assert result["status"] == "NO_BET"
    assert result["selection"] == "Away"


def test_value_requires_validated_model_and_conservative_edge():
    candidate = {
        "market": "Totals", "selection": "Over 2.5", "odds": 2.2,
        "model_probability": 0.52, "probability_lower_bound": 0.49,
        "no_vig_probability": 0.45,
    }
    result = evaluate_candidate(candidate, model_validated=True, min_expected_value=0.05)
    assert result["status"] == "VALUE_BET"


def test_validated_candidate_with_positive_point_ev_but_low_conservative_ev_is_no_bet():
    result = evaluate_candidate({
        "market": "1X2", "selection": "Home", "odds": 2.0,
        "model_probability": 0.52, "probability_lower_bound": 0.50,
        "no_vig_probability": 0.45,
    }, model_validated=True, min_expected_value=0.03)
    assert result["expected_value"] == 0.04
    assert result["conservative_expected_value"] == 0.0
    assert result["status"] == "NO_BET"


def test_validated_candidate_with_insufficient_conservative_edge_is_no_bet():
    result = evaluate_candidate({
        "market": "1X2", "selection": "Home", "odds": 2.2,
        "model_probability": 0.60, "probability_lower_bound": 0.50,
        "no_vig_probability": 0.50,
    }, model_validated=True)
    assert result["conservative_edge"] == 0.0
    assert result["status"] == "NO_BET"


def test_unvalidated_or_missing_uncertainty_never_becomes_value():
    candidate = {
        "market": "BTTS", "selection": "Yes", "odds": 2.0,
        "model_probability": 0.60, "no_vig_probability": 0.50,
    }
    result = evaluate_candidate(candidate, model_validated=True)
    assert result["status"] == "LEAN"


def test_selector_does_not_hide_no_bet_candidates():
    candidates = [
        {"status": "NO_BET", "selection": "Home"},
        {"status": "LEAN", "selection": "Over 2.5"},
        {"status": "NO_BET", "selection": "BTTS"},
    ]
    assert select_primary_candidate(candidates)["selection"] == "Over 2.5"


def test_selector_returns_none_for_empty_input():
    assert select_primary_candidate([]) is None


def test_edge_is_model_probability_minus_no_vig_market_probability():
    result = evaluate_candidate({
        "market": "1X2", "selection": "Home", "odds": 2.2,
        "model_probability": 0.50, "no_vig_probability": 0.46,
    })
    assert result["edge"] == 0.04


def test_edge_is_unavailable_when_bookmaker_market_is_incomplete():
    result = evaluate_candidate({
        "market": "1X2", "selection": "Home", "odds": 2.2,
        "model_probability": 0.50, "no_vig_probability": None,
    })
    assert result["edge"] is None


def test_positive_ev_without_no_vig_edge_is_insufficient_data():
    result = evaluate_candidate({
        "market": "1X2", "selection": "Home", "odds": 2.2,
        "model_probability": 0.60,
    })
    assert result["expected_value"] > 0
    assert result["edge"] is None
    assert result["status"] == "INSUFFICIENT_DATA"


def test_positive_ev_with_non_positive_edge_is_no_bet():
    result = evaluate_candidate({
        "market": "1X2", "selection": "Home", "odds": 2.2,
        "model_probability": 0.50, "no_vig_probability": 0.51,
    })
    assert result["expected_value"] > 0
    assert result["edge"] < 0
    assert result["status"] == "NO_BET"



def test_non_finite_odds_are_rejected():
    import math

    for odds in (math.nan, math.inf, -math.inf):
        result = evaluate_candidate({
            "market": "1X2", "selection": "Home", "odds": odds,
            "model_probability": 0.6, "no_vig_probability": 0.5,
        })
        assert result["status"] == "INSUFFICIENT_DATA"
        assert result["fair_odds"] == 1.6667
        assert result["expected_value"] is None


def test_non_finite_model_probability_is_rejected():
    import math

    for probability in (math.nan, math.inf, -math.inf):
        result = evaluate_candidate({
            "market": "1X2", "selection": "Home", "odds": 2.0,
            "model_probability": probability, "no_vig_probability": 0.5,
        })
        assert result["status"] == "INSUFFICIENT_DATA"
        assert result["expected_value"] is None


def test_non_finite_no_vig_probability_does_not_create_edge():
    import math

    result = evaluate_candidate({
        "market": "1X2", "selection": "Home", "odds": 2.2,
        "model_probability": 0.6, "no_vig_probability": math.nan,
    })
    assert result["edge"] is None
    assert result["status"] == "INSUFFICIENT_DATA"


def test_non_finite_uncertainty_bound_never_creates_value_bet():
    import math

    result = evaluate_candidate({
        "market": "1X2", "selection": "Home", "odds": 2.2,
        "model_probability": 0.6, "no_vig_probability": 0.5,
        "probability_lower_bound": math.nan,
    }, model_validated=True)
    assert result["status"] == "LEAN"
    assert "conservative_expected_value" not in result


def test_potential_outlier_quote_remains_visible_with_explicit_warning():
    result = evaluate_candidate({
        "market": "1X2", "selection": "Away", "odds": 6.2,
        "model_probability": 0.34, "no_vig_probability": 0.16,
        "quote_quality": "POTENTIAL_OUTLIER",
        "comparison_bookmakers": 4,
        "median_market_odds": 4.8,
        "odds_vs_median_pct": 29.17,
    })

    assert result["status"] == "LEAN"
    assert result["odds"] == 6.2
    assert result["expected_value"] == 1.108
    assert result["quote_quality_warning"] is True
    assert result["quote_quality_warning_details"] == {
        "comparison_bookmakers": 4,
        "median_market_odds": 4.8,
        "odds_vs_median_pct": 29.17,
    }
    assert any("Potential bookmaker price outlier" in reason for reason in result["reasons"])



def test_large_model_market_disagreement_is_explicitly_flagged():
    result = evaluate_candidate({
        "market": "1X2", "selection": "Away", "odds": 4.1,
        "model_probability": 0.391758, "no_vig_probability": 0.243687,
    })

    assert result["status"] == "LEAN"
    assert result["expected_value"] == 0.606208
    assert result["model_market_disagreement_warning"] is True
    assert result["model_market_disagreement_percentage_points"] == 14.81
    assert any("Large model/market disagreement" in reason for reason in result["reasons"])



def test_fresh_quote_can_remain_lean_when_model_is_unvalidated():
    result = evaluate_candidate({
        "market": "1X2", "selection": "Home", "odds": 2.2,
        "model_probability": 0.60, "no_vig_probability": 0.50,
        "odds_observed_at": "2026-12-09T12:00:00Z",
        "provider_updated_at": "2026-12-09T11:55:00Z",
    }, require_quote_freshness=True)
    assert result["quote_freshness_status"] == "FRESH"
    assert result["quote_age_seconds"] == 300
    assert result["status"] == "LEAN"


def test_stale_quote_is_no_bet_but_price_and_ev_remain_visible():
    result = evaluate_candidate({
        "market": "1X2", "selection": "Home", "odds": 2.2,
        "model_probability": 0.60, "no_vig_probability": 0.50,
        "odds_observed_at": "2026-12-09T12:00:00Z",
        "provider_updated_at": "2026-12-09T11:40:00Z",
    }, require_quote_freshness=True, max_quote_age_seconds=900)
    assert result["quote_freshness_status"] == "STALE"
    assert result["quote_age_seconds"] == 1200
    assert result["expected_value"] == 0.32
    assert result["odds"] == 2.2
    assert result["status"] == "NO_BET"
    assert any("Stale bookmaker price" in reason for reason in result["reasons"])


def test_unknown_quote_freshness_cannot_be_lean_or_value_bet():
    result = evaluate_candidate({
        "market": "1X2", "selection": "Home", "odds": 2.2,
        "model_probability": 0.60, "no_vig_probability": 0.50,
        "odds_observed_at": "2026-12-09T12:00:00Z",
    }, require_quote_freshness=True)
    assert result["quote_freshness_status"] == "UNKNOWN"
    assert result["expected_value"] == 0.32
    assert result["status"] == "INSUFFICIENT_DATA"
