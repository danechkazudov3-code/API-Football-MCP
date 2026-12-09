import pytest

from tools.open_matchday_provider import LEAGUES, _form


def test_open_matchday_maps_major_european_leagues():
    assert LEAGUES[140][0] == "ESP_1_la-liga"
    assert LEAGUES[39][0] == "ENG_1_premier-league"
    assert LEAGUES[135][0] == "ITA_1_serie-a"
    assert LEAGUES[78][0] == "GER_1_bundesliga"
    assert LEAGUES[61][0] == "FRA_1_ligue-1"
    assert LEAGUES[2] == ("UEFA_1_champions-league", "UEFA Champions League")


def test_open_matchday_form_uses_only_completed_matches_and_limits_to_ten():
    rows = [
        {"date": f"2026-08-{day:02d}", "home": "Club A", "away": "Club B",
         "ft_home": str(day % 3), "ft_away": "0"}
        for day in range(1, 13)
    ]
    rows.append({"date": "2026-08-13", "home": "Club A", "away": "Club C",
                 "ft_home": "", "ft_away": ""})
    form = _form("Club A", rows)
    assert form["matches_played"] == 10
    assert len(form["matches"]) == 10
    assert form["average_goals_scored"] is not None
    assert form["wins"] + form["draws"] + form["losses"] == 10



def test_open_matchday_form_summarizes_partial_match_statistics_without_zero_filling():
    rows = [
        {
            "date": "2026-08-01", "home": "Club A", "away": "Club B",
            "ft_home": "2", "ft_away": "1",
            "home_shots": "12", "away_shots": "7",
            "home_target": "5", "away_target": "3",
            "home_fouls": "10", "away_fouls": "14",
            "home_corners": "6", "away_corners": "2",
            "home_yellow": "2", "away_yellow": "3",
            "home_red": "0", "away_red": "0",
        },
        {
            "date": "2026-08-08", "home": "Club C", "away": "Club A",
            "ft_home": "0", "ft_away": "1",
            "home_shots": "", "away_shots": "",
            "home_target": "", "away_target": "",
            "home_fouls": "", "away_fouls": "",
            "home_corners": "4", "away_corners": "5",
            "home_yellow": "", "away_yellow": "",
            "home_red": "", "away_red": "",
        },
    ]

    form = _form("Club A", rows)
    assert form["statistics"]["shots"] == {
        "available": True, "matches_sampled": 1,
        "average_for": 12.0, "average_against": 7.0,
    }
    assert form["statistics"]["corners"] == {
        "available": True, "matches_sampled": 2,
        "average_for": 5.5, "average_against": 3.0,
    }
    assert form["statistics"]["shots_on_target"]["matches_sampled"] == 1
    assert form["statistics_note"].startswith("Averages use only matches")



def test_form_records_venue_scope_used_by_model():
    rows = [
        {"date": "2026-10-01", "home": "Club A", "away": "Club B", "ft_home": "2", "ft_away": "1"},
        {"date": "2026-10-08", "home": "Club C", "away": "Club A", "ft_home": "0", "ft_away": "1"},
        {"date": "2026-10-15", "home": "Club A", "away": "Club D", "ft_home": "1", "ft_away": "0"},
    ]
    home_only = _form("Club A", rows, "home")
    all_venues = _form("Club A", rows)
    assert home_only["venue_filter"] == "home"
    assert home_only["venue_specific"] is True
    assert all_venues["venue_filter"] is None
    assert all_venues["venue_specific"] is False


def test_form_preserves_opponent_identity_and_goal_counts_for_model():
    rows = [{
        "date": "2026-10-01", "home": "Club A", "away": "Club B",
        "ft_home": "2", "ft_away": "1",
    }]
    form = _form("Club A", rows)
    assert form["matches"][0]["opponent_id"] == "Club B"
    assert form["matches"][0]["scored"] == 2
    assert form["matches"][0]["conceded"] == 1


def test_opponent_strengths_use_only_supplied_completed_results():
    from tools.open_matchday_provider import _opponent_strengths
    strengths = _opponent_strengths([
        {"home": "Strong", "away": "Weak", "ft_home": "3", "ft_away": "0"},
        {"home": "Strong", "away": "Average", "ft_home": "2", "ft_away": "1"},
    ])
    assert set(strengths) == {"Strong", "Weak", "Average"}
    assert strengths["Strong"]["attack_index"] > strengths["Weak"]["attack_index"]



def test_open_matchday_fixture_kickoff_uses_documented_fixed_cet_offset():
    from tools.open_matchday_provider import _fixture_kickoff

    assert _fixture_kickoff("2026-12-09", "20:00") == "2026-12-09T20:00:00+01:00"


@pytest.mark.asyncio
async def test_open_matchday_loads_champions_league_fixtures_and_recent_results(monkeypatch):
    from tools import open_matchday_provider as provider

    fixture_rows = [{
        "gw": "6", "date": "2026-12-08", "time": "21:00",
        "home": "Barcelona", "away": "Man City",
    }]
    result_rows = [
        {"date": "2026-11-25", "home": "Sabah", "away": "Barcelona", "ft_home": "1", "ft_away": "4"},
        {"date": "2026-11-24", "home": "Man City", "away": "Napoli", "ft_home": "2", "ft_away": "2"},
        {"date": "2026-11-04", "home": "Barcelona", "away": "Aston Villa", "ft_home": "3", "ft_away": "0"},
        {"date": "2026-11-04", "home": "Leipzig", "away": "Man City", "ft_home": "2", "ft_away": "3"},
    ]

    async def fake_csv_rows(url):
        if "fixtures_2627.csv" in url:
            return fixture_rows
        if "results_2627.csv" in url:
            return result_rows
        raise AssertionError(f"Unexpected Open-Matchday URL: {url}")

    monkeypatch.setattr(provider, "_csv_rows", fake_csv_rows)

    result = await provider.fetch_open_matchday_scan(
        2, "2026-12-08", "2026-12-08", 10
    )

    assert result["success"] is True
    assert result["league"] == "UEFA Champions League"
    assert len(result["fixtures"]) == 1
    entry = result["fixtures"][0]
    assert entry["fixture"]["teams"]["home"]["name"] == "Barcelona"
    assert entry["fixture"]["teams"]["away"]["name"] == "Man City"
    assert entry["home_form"]["matches_played"] == 2
    assert entry["away_form"]["matches_played"] == 2
    assert entry["home_form"]["goals_scored"] == 7
    assert entry["away_form"]["goals_scored"] == 5
