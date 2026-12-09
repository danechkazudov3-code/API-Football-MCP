import pytest

from tools.backtesting import _no_vig_total_2_5, run_walk_forward_backtest


def _match(fid, day, home, away, hg, ag, historical_odds=None):
    return {
        "fixture": {"id": fid, "date": f"2025-01-{day:02d}T15:00:00+00:00",
                    "status": {"short": "FT"}},
        "league": {"id": 39},
        "teams": {"home": {"id": home}, "away": {"id": away}},
        "goals": {"home": hg, "away": ag},
        "historical_odds": historical_odds,
    }


def test_walk_forward_backtest_uses_only_prior_fixtures():
    fixtures = [
        _match(1, 1, 1, 2, 2, 0),
        _match(2, 2, 3, 4, 1, 1),
        _match(3, 3, 1, 3, 1, 0),
        _match(4, 4, 2, 4, 0, 2),
        _match(5, 5, 1, 4, 2, 1),
        _match(6, 6, 2, 3, 1, 1),
        _match(7, 7, 1, 2, 1, 0),
    ]
    report = run_walk_forward_backtest(fixtures, min_history=2, history_window=5)
    assert report["success"] is True
    assert report["chronological_walk_forward"] is True
    assert report["fixtures_evaluated"] >= 1
    assert report["predictions"][-1]["fixture_id"] == 7
    assert 0 <= report["metrics"]["1x2_brier_score"] <= 2
    assert report["profitability_evaluated"] is False
    assert report["calibration"]["sample_size"] == report["fixtures_evaluated"]
    assert set(report["calibration"]["1x2_one_vs_rest"]) == {"home_win", "draw", "away_win"}
    assert report["calibration"]["over_2_5"]["count"] == report["fixtures_evaluated"]


def test_backtest_does_not_fabricate_metrics_without_enough_history():
    report = run_walk_forward_backtest([_match(1, 1, 1, 2, 1, 0)], min_history=5)
    assert report["status"] == "INSUFFICIENT_SAMPLE"
    assert report["fixtures_evaluated"] == 0


def test_backtest_rejects_invalid_history_settings():
    import pytest
    with pytest.raises(ValueError):
        run_walk_forward_backtest([], min_history=6, history_window=5)



def test_same_day_results_do_not_leak_into_other_same_day_forecasts(monkeypatch):
    import tools.backtesting as backtesting

    observed_home_matches = []
    observed_venue_flags = []

    def fake_forecast(home_form, away_form, *, home_team_rates=None, away_team_rates=None, league_baseline, home_advantage):
        observed_home_matches.append(home_form.get("matches", []))
        observed_venue_flags.append((home_form.get("venue_specific"), away_form.get("venue_specific")))
        return {
            "available": True,
            "market_probabilities": {
                "home_win": 0.4, "draw": 0.3, "away_win": 0.3,
                "over_2_5": 0.5, "under_2_5": 0.5,
                "btts_yes": 0.5, "btts_no": 0.5,
            },
        }

    monkeypatch.setattr(backtesting, "forecast_from_recent_form", fake_forecast)
    fixtures = [
        _match(1, 1, 1, 2, 4, 0),  # Prior history for team 1.
        _match(4, 1, 3, 4, 1, 0),  # Prior history for teams 3 and 4.
        _match(2, 2, 1, 3, 0, 3),
        _match(3, 2, 1, 4, 2, 0),
    ]

    report = backtesting.run_walk_forward_backtest(
        fixtures, min_history=1, history_window=5
    )

    assert report["fixtures_evaluated"] == 2
    # Both forecasts on day 2 must see only the day-1 result; no same-day result leaks.
    assert len(observed_home_matches) == 2
    assert all(len(rows) == 1 for rows in observed_home_matches)
    assert all(rows[0]["date"].startswith("2025-01-01") for rows in observed_home_matches)
    assert observed_venue_flags == [(False, False), (False, False)]


def test_season_team_rates_require_three_prior_matches_at_each_venue():
    from tools.backtesting import _season_team_rates

    history = [
        {"venue": "home", "scored": 2, "conceded": 1},
        {"venue": "home", "scored": 0, "conceded": 2},
        {"venue": "home", "scored": 1, "conceded": 1},
        {"venue": "away", "scored": 1, "conceded": 1},
        {"venue": "away", "scored": 3, "conceded": 0},
        {"venue": "away", "scored": 0, "conceded": 2},
    ]
    rates = _season_team_rates(history, league_baseline=1.35)
    assert rates["available"] is True
    assert rates["scored_home"] == pytest.approx(1.21875)
    assert rates["conceded_home"] == pytest.approx(1.34375)
    assert rates["scored_away"] == pytest.approx(1.34375)
    assert rates["conceded_away"] == pytest.approx(1.21875)
    assert rates["prior_matches"] == 5.0
    assert _season_team_rates(history[:4])["available"] is False


def test_zero_venue_rates_are_shrunk_toward_the_league_prior():
    from tools.backtesting import _season_team_rates

    history = [
        {"venue": venue, "scored": 0, "conceded": 0}
        for venue in ("home", "away")
        for _ in range(3)
    ]
    rates = _season_team_rates(history, league_baseline=1.4)

    assert rates["available"] is True
    assert rates["scored_home"] == pytest.approx(0.875)
    assert rates["conceded_home"] == pytest.approx(0.875)
    assert rates["scored_away"] == pytest.approx(0.875)
    assert rates["conceded_away"] == pytest.approx(0.875)


def test_backtest_compares_model_with_same_match_no_vig_market():
    fixtures = [
        _match(1, 1, 1, 2, 1, 0),
        _match(2, 2, 1, 2, 2, 1, {
            "home": 2.0, "draw": 3.0, "away": 4.0,
            "source": "Football-Data.co.uk avg_closing odds",
            "odds_timing": "closing",
        }),
    ]
    report = run_walk_forward_backtest(fixtures, min_history=1)
    comparison = report["market_comparison"]
    assert comparison["matches_compared"] == 1
    assert comparison["odds_coverage"] == "1/1"
    assert comparison["odds_source_counts"] == {
        "Football-Data.co.uk avg_closing odds": 1
    }
    assert comparison["odds_timing_counts"] == {"closing": 1}
    assert report["odds_coverage_rate"] == 1.0
    assert comparison["market_no_vig_log_loss"] > 0


def test_backtest_venue_split_is_selected_from_last_n_matches_only(monkeypatch):
    import tools.backtesting as backtesting

    captured = []
    venue_flags = []

    def fake_forecast(home_form, away_form, **kwargs):
        captured.append([row["date"][:10] for row in home_form.get("matches", [])])
        venue_flags.append((home_form.get("venue_specific"), away_form.get("venue_specific")))
        return {
            "available": True,
            "market_probabilities": {
                "home_win": 0.4, "draw": 0.3, "away_win": 0.3,
                "over_2_5": 0.5, "under_2_5": 0.5,
                "btts_yes": 0.5, "btts_no": 0.5,
            },
        }

    monkeypatch.setattr(backtesting, "forecast_from_recent_form", fake_forecast)
    fixtures = [
        _match(1, 1, 1, 2, 1, 0),
        _match(2, 2, 3, 1, 0, 1),
        _match(3, 3, 1, 4, 2, 0),
        _match(4, 4, 5, 1, 1, 0),
        _match(5, 5, 1, 6, 1, 1),
        _match(6, 1, 7, 8, 1, 0),
        _match(7, 2, 9, 7, 0, 1),
        _match(8, 3, 7, 10, 2, 1),
        _match(9, 6, 1, 7, 1, 0),
    ]
    report = backtesting.run_walk_forward_backtest(
        fixtures, min_history=3, history_window=5
    )
    assert report["fixtures_evaluated"] == 1
    assert captured == [["2025-01-01", "2025-01-03", "2025-01-05"]]
    assert venue_flags == [(True, False)]



def test_calibration_bins_include_probability_one_and_report_weighted_gap():
    from tools.backtesting import _calibration_bins

    report = _calibration_bins(
        [0.1, 0.2, 0.8, 1.0],
        [0, 0, 1, 1],
        bin_count=2,
    )

    assert report["count"] == 4
    assert report["expected_calibration_error"] == 0.125
    assert [item["count"] for item in report["bins"]] == [2, 2]
    assert report["bins"][-1]["upper_bound"] == 1.0


def test_calibration_bins_reject_invalid_values_and_empty_samples():
    import pytest
    from tools.backtesting import _calibration_bins

    report = _calibration_bins([float("nan"), 1.2, 0.5], [0, 1, 0.5])
    assert report == {
        "count": 0,
        "expected_calibration_error": None,
        "bins": [],
    }
    with pytest.raises(ValueError):
        _calibration_bins([0.5], [0, 1])



@pytest.mark.asyncio
async def test_backtest_allows_full_season_for_football_data(monkeypatch):
    import pytest
    import tools.backtesting as backtesting

    async def fake_fetch(**kwargs):
        assert kwargs["from_date"] == "2025-08-01"
        assert kwargs["to_date"] == "2026-05-31"
        return {"success": True, "source": "football-data.co.uk", "data": []}

    monkeypatch.setattr(backtesting, "fetch_football_data_fixtures", fake_fetch)
    report = await backtesting.backtest_league(
        league_id=39, season=2025, from_date="2025-08-01",
        to_date="2026-05-31", source="football_data",
    )

    assert report["success"] is True
    assert report["status"] == "INSUFFICIENT_SAMPLE"
    assert report["date_range"] == {"from": "2025-08-01", "to": "2026-05-31"}


@pytest.mark.asyncio
async def test_api_football_backtest_keeps_180_day_limit(monkeypatch):
    import tools.backtesting as backtesting

    async def fail_if_called(*_args, **_kwargs):
        raise AssertionError("API must not be called for an oversized range.")

    monkeypatch.setattr(backtesting, "api_request", fail_if_called)
    result = await backtesting.backtest_league(
        league_id=39, season=2025, from_date="2025-01-01",
        to_date="2025-07-02", source="api_football",
    )

    assert result["success"] is False
    assert "180 days" in result["error"]


@pytest.mark.asyncio
async def test_backtest_rejects_unknown_source_before_fetch(monkeypatch):
    import tools.backtesting as backtesting

    async def fail_if_called(*_args, **_kwargs):
        raise AssertionError("No provider should be called for an unknown source.")

    monkeypatch.setattr(backtesting, "fetch_football_data_fixtures", fail_if_called)
    result = await backtesting.backtest_league(
        league_id=39, season=2025, from_date="2025-08-01",
        to_date="2025-08-31", source="other",
    )

    assert result["success"] is False
    assert "source must be" in result["error"]



def test_xg_walk_forward_uses_prior_xg_and_skips_missing_xg(monkeypatch):
    import tools.backtesting as backtesting

    captured = []

    monkeypatch.setattr(
        backtesting,
        "adjust_recent_form_for_opponents",
        lambda form, _strengths: form,
    )

    def fake_forecast(home_form, away_form, **kwargs):
        captured.append({
            "home_xg_for": home_form["average_goals_scored"],
            "away_xg_for": away_form["average_goals_scored"],
            "league_xg_baseline": kwargs["league_baseline"],
        })
        return {
            "available": True,
            "market_probabilities": {
                "home_win": 0.4, "draw": 0.3, "away_win": 0.3,
                "over_2_5": 0.5, "under_2_5": 0.5,
                "btts_yes": 0.5, "btts_no": 0.5,
            },
        }

    monkeypatch.setattr(backtesting, "forecast_from_recent_form", fake_forecast)
    fixtures = [
        {
            **_match(1, 1, 1, 2, 4, 0),
            "xg_home": 0.5, "xg_away": 1.0,
        },
        {
            **_match(2, 1, 3, 4, 0, 3),
            "xg_home": 1.5, "xg_away": 0.4,
        },
        {
            **_match(3, 2, 1, 3, 2, 1),
            "xg_home": 2.2, "xg_away": 0.9,
        },
        _match(4, 3, 1, 4, 1, 0),  # No xG: must not enter the history.
    ]

    report = backtesting.run_walk_forward_backtest(
        fixtures, min_history=1, history_window=5, history_feature="xg"
    )

    assert report["history_feature"] == "xg"
    assert report["fixtures_skipped_missing_feature"] == 1
    assert report["fixtures_evaluated"] == 1
    assert captured[0]["home_xg_for"] == pytest.approx(0.5)
    assert captured[0]["away_xg_for"] == pytest.approx(1.5)
    assert captured[0]["league_xg_baseline"] == pytest.approx(0.85)
    assert report["predictions"][0]["actual_score"] == [2, 1]


def test_xg_blend_walk_forward_mirrors_live_recent_form_and_goal_season_rates(monkeypatch):
    import tools.backtesting as backtesting

    captured = []

    monkeypatch.setattr(
        backtesting,
        "adjust_recent_form_for_opponents",
        lambda form, _strengths: form,
    )

    def fake_forecast(home_form, away_form, **kwargs):
        captured.append({
            "home_goals": home_form["average_goals_scored"],
            "away_goals": away_form["average_goals_scored"],
            "home_xg": home_form["average_xg_for"],
            "away_xg": away_form["average_xg_for"],
            "home_xg_count": home_form["xg_matches_played"],
            "away_xg_count": away_form["xg_matches_played"],
            "home_xg_venue": home_form["xg_venue_filter"],
            "away_xg_venue": away_form["xg_venue_filter"],
            "league_goals_baseline": kwargs["league_baseline"],
            "home_season_rates": kwargs["home_team_rates"],
        })
        return {
            "available": True,
            "method": "pitchapi_xg_xga_blended_with_goals_and_venue_season_rates",
            "goal_rates": {"xg_form_used": True, "xg_blend_weight": 0.70},
            "market_probabilities": {
                "home_win": 0.4, "draw": 0.3, "away_win": 0.3,
                "over_2_5": 0.5, "under_2_5": 0.5,
                "btts_yes": 0.5, "btts_no": 0.5,
            },
        }

    monkeypatch.setattr(backtesting, "forecast_from_recent_form", fake_forecast)
    fixtures = [
        {**_match(1, 1, 1, 3, 2, 0), "xg_home": 1.0, "xg_away": 0.4},
        {**_match(2, 2, 4, 2, 0, 1), "xg_home": 0.6, "xg_away": 1.1},
        {**_match(3, 3, 1, 5, 1, 0), "xg_home": 1.5, "xg_away": 0.3},
        {**_match(4, 4, 6, 2, 1, 2), "xg_home": 0.8, "xg_away": 1.4},
        {**_match(5, 5, 1, 7, 3, 1), "xg_home": 2.0, "xg_away": 0.7},
        {**_match(6, 6, 8, 2, 0, 0), "xg_home": 0.4, "xg_away": 0.5},
        {**_match(7, 7, 1, 2, 1, 1), "xg_home": 1.2, "xg_away": 1.0},
    ]

    report = backtesting.run_walk_forward_backtest(
        fixtures, min_history=3, history_window=5, history_feature="xg_blend"
    )

    assert report["history_feature"] == "xg_blend"
    assert report["fixtures_skipped_missing_feature"] == 0
    assert report["fixtures_evaluated"] == 1
    assert captured[0]["home_goals"] == pytest.approx(2.0)
    assert captured[0]["away_goals"] == pytest.approx(1.0)
    assert captured[0]["home_xg_count"] == 3
    assert captured[0]["away_xg_count"] == 3
    assert captured[0]["home_xg_venue"] == "home"
    assert captured[0]["away_xg_venue"] == "away"
    assert captured[0]["league_goals_baseline"] == pytest.approx(11 / 12)
    assert captured[0]["home_season_rates"]["available"] is False
    assert report["predictions"][0]["goal_rates"]["xg_blend_weight"] == 0.70


def test_xg_blend_walk_forward_skips_fixtures_without_complete_xg():
    fixtures = [
        {**_match(1, 1, 1, 2, 2, 0), "xg_home": 1.0, "xg_away": 0.5},
        _match(2, 2, 1, 2, 1, 0),
    ]
    report = run_walk_forward_backtest(
        fixtures, min_history=1, history_window=3, history_feature="xg_blend"
    )
    assert report["history_feature"] == "xg_blend"
    assert report["fixtures_skipped_missing_feature"] == 1
    assert report["fixtures_evaluated"] == 0
    assert report["status"] == "INSUFFICIENT_SAMPLE"


def test_walk_forward_rejects_unknown_history_feature():
    with pytest.raises(ValueError, match="history_feature"):
        run_walk_forward_backtest([], history_feature="shots")



def test_no_vig_total_probabilities_use_complete_single_source_pair():
    probabilities = _no_vig_total_2_5({
        "totals_2_5": {"over": 2.0, "under": 4.0, "source": "bookmaker A"}
    })

    assert probabilities == pytest.approx({
        "over_2_5": 2 / 3,
        "under_2_5": 1 / 3,
    })


def test_no_vig_total_probabilities_reject_incomplete_or_invalid_pairs():
    assert _no_vig_total_2_5({"totals_2_5": {"over": 2.0}}) is None
    assert _no_vig_total_2_5({"totals_2_5": {"over": 1.0, "under": 2.0}}) is None
    assert _no_vig_total_2_5({"totals_2_5": {"over": float("inf"), "under": 2.0}}) is None


def test_backtest_exposes_no_vig_total_market_probabilities():
    fixtures = [
        _match(1, 1, 1, 2, 2, 0),
        _match(2, 2, 3, 4, 1, 1),
        _match(3, 3, 1, 3, 1, 0),
        _match(4, 4, 2, 4, 0, 2),
        _match(5, 5, 1, 4, 2, 1, {
            "home": 2.1, "draw": 3.2, "away": 3.4,
            "totals_2_5": {
                "over": 1.9, "under": 2.0,
                "source": "Football-Data.co.uk avg_closing total-goals odds",
                "odds_timing": "closing",
            },
        }),
    ]
    report = run_walk_forward_backtest(fixtures, min_history=2, history_window=5)
    row = next(item for item in report["predictions"] if item["fixture_id"] == 5)

    assert row["market_total_probabilities"] == pytest.approx({
        "over_2_5": (1 / 1.9) / ((1 / 1.9) + (1 / 2.0)),
        "under_2_5": (1 / 2.0) / ((1 / 1.9) + (1 / 2.0)),
    })
    assert row["historical_total_odds_timing"] == "closing"
