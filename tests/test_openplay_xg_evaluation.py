from scripts.run_xg_historical_evaluation import build_xg_fixtures


def test_openplay_builder_excludes_issues_and_matches_exact_market_odds():
    match_rows = [{
        "match_id": 1001,
        "comp": "eng",
        "season": "2526",
        "date": "2025-08-15",
        "home_team": "Manchester United",
        "away_team": "Wolverhampton Wanderers",
        "home_score_90": 2,
        "away_score_90": 1,
        "competition": "Premier League",
        "in_v1_scope": True,
    }, {
        "match_id": 1002,
        "comp": "eng",
        "season": "2526",
        "date": "2025-08-16",
        "home_team": "Arsenal",
        "away_team": "Chelsea",
        "home_score_90": 1,
        "away_score_90": 1,
        "competition": "Premier League",
        "in_v1_scope": True,
    }]
    team_rows = [
        {"match_id": 1001, "comp": "eng", "season": "2526", "side": "home",
         "xg": 1.4, "xg_against": 0.8, "goals_for": 2},
        {"match_id": 1001, "comp": "eng", "season": "2526", "side": "away",
         "xg": 0.8, "xg_against": 1.4, "goals_for": 1},
        {"match_id": 1002, "comp": "eng", "season": "2526", "side": "home",
         "xg": 1.1, "xg_against": 1.1, "goals_for": 1},
        {"match_id": 1002, "comp": "eng", "season": "2526", "side": "away",
         "xg": 1.1, "xg_against": 1.1, "goals_for": 1},
    ]
    issue_rows = [{"match_id": 1002, "comp": "eng", "season": "2526", "issue": "few_events"}]
    market_fixtures = [{
        "fixture": {"date": "2025-08-15T12:00:00Z"},
        "league": {"id": 39},
        "teams": {
            "home": {"name": "Man United"},
            "away": {"name": "Wolves"},
        },
        "goals": {"home": 2, "away": 1},
        "historical_odds": {
            "home": 2.0, "draw": 3.2, "away": 4.0,
            "source": "Football-Data.co.uk avg_closing odds",
            "odds_timing": "closing",
        },
    }]

    result = build_xg_fixtures(match_rows, team_rows, issue_rows, market_fixtures)

    assert len(result["fixtures"]) == 1
    fixture = result["fixtures"][0]
    assert fixture["xg_home"] == 1.4
    assert fixture["xg_away"] == 0.8
    assert fixture["historical_odds"]["source"] == "Football-Data.co.uk avg_closing odds"
    assert result["odds_complete_1x2"] == 1
    assert result["skipped"]["known_data_issue"] == 1


def test_openplay_builder_rejects_mismatched_xga_and_scores():
    match_rows = [{
        "match_id": 2001, "comp": "eng", "season": "2526",
        "date": "2025-08-15", "home_team": "A", "away_team": "B",
        "home_score_90": 2, "away_score_90": 1,
        "competition": "Premier League", "in_v1_scope": True,
    }]
    team_rows = [
        {"match_id": 2001, "comp": "eng", "season": "2526", "side": "home",
         "xg": 1.4, "xg_against": 0.2, "goals_for": 2},
        {"match_id": 2001, "comp": "eng", "season": "2526", "side": "away",
         "xg": 0.8, "xg_against": 1.4, "goals_for": 1},
    ]

    result = build_xg_fixtures(match_rows, team_rows, [], [])

    assert result["fixtures"] == []
    assert result["skipped"]["invalid_xg"] == 1
