"""Unit tests for the aggregated match analyzer."""
import sys
import pytest
from tests.conftest import mock_httpx_response

sys.argv = ["test"]
from server import register_tools
register_tools()
from tools.analyzer import analyze_match, _summarize_team_form, _summarize_head_to_head


def _fixture(fixture_id=9001):
    return {
        "fixture": {"id": fixture_id, "date": "2026-11-10T20:00:00+00:00",
                    "status": {"short": "NS", "long": "Not Started"},
                    "venue": {"name": "Test Stadium"}},
        "league": {"id": 39, "name": "Premier League"},
        "teams": {"home": {"id": 10, "name": "Home FC"},
                  "away": {"id": 20, "name": "Away FC"}},
        "goals": {"home": None, "away": None}, "score": {},
    }


def _played_fixture(team_id, opponent_id, date, team_goals, opponent_goals, home=True):
    home_team = {"id": team_id, "name": "Test FC"} if home else {"id": opponent_id, "name": "Opponent"}
    away_team = {"id": opponent_id, "name": "Opponent"} if home else {"id": team_id, "name": "Test FC"}
    home_goals, away_goals = (team_goals, opponent_goals) if home else (opponent_goals, team_goals)
    return {"fixture": {"date": date, "status": {"short": "FT"}},
            "teams": {"home": home_team, "away": away_team},
            "goals": {"home": home_goals, "away": away_goals}}


def _team_stats():
    return {"league": {"id": 39}, "goals": {
        "for": {"average": {"home": "1.8", "away": "1.2"}},
        "against": {"average": {"home": "0.8", "away": "1.3"}},
    }}


def _standings():
    return {"league": {"standings": [[
        {"all": {"played": 10, "goals": {"for": 20}}},
        {"all": {"played": 10, "goals": {"for": 10}}},
    ]]}}


def test_summarize_team_form_counts_results_and_orders_matches():
    result = {"success": True, "data": [
        _played_fixture(10, 99, "2026-11-03", 2, 0),
        _played_fixture(10, 98, "2026-11-01", 1, 1),
        _played_fixture(10, 97, "2026-11-02", 0, 1),
        {"fixture": {"date": "2026-11-04", "status": {"short": "NS"}},
         "teams": {"home": {"id": 10}, "away": {"id": 96}},
         "goals": {"home": None, "away": None}},
    ]}
    summary = _summarize_team_form(10, "Test FC", result)
    assert summary["available"] is True
    assert summary["matches_played"] == 3
    assert summary["form"] == "DLW"
    assert (summary["wins"], summary["draws"], summary["losses"]) == (1, 1, 1)
    assert (summary["goals_scored"], summary["goals_conceded"]) == (3, 2)
    assert [match["date"] for match in summary["matches"]] == ["2026-11-01", "2026-11-02", "2026-11-03"]
    assert summary["venue_splits"]["home"]["available"] is True
    assert summary["venue_splits"]["home"]["matches"][0]["opponent_id"] == 98
    assert summary["venue_splits"]["home"]["matches"][0]["scored"] == 1
    assert summary["venue_splits"]["away"]["matches_played"] == 0


def test_head_to_head_counts_results_for_current_home_and_away_teams():
    result = {"success": True, "data": [
        _played_fixture(20, 10, "2026-10-01", 1, 2, home=True),
        _played_fixture(10, 20, "2026-09-01", 0, 1, home=True),
    ]}
    summary = _summarize_head_to_head(result, home_team_id=10, away_team_id=20)
    assert summary["current_home_team_wins"] == 1
    assert summary["current_away_team_wins"] == 1
    assert summary["draws"] == 0


@pytest.mark.asyncio
async def test_analyze_match_rejects_invalid_fixture_id(mock_api):
    result = await analyze_match(0)
    assert result["success"] is False
    assert "fixture_id" in result["error"]
    mock_api.assert_not_called()


@pytest.mark.asyncio
async def test_analyze_match_fixture_not_found(mock_api):
    mock_api.return_value = mock_httpx_response(data=[])
    result = await analyze_match(9001)
    assert result["success"] is False
    assert "Fixture not found" in result["error"]


@pytest.mark.asyncio
async def test_analyze_match_uses_league_and_venue_adjustments(mock_api):
    home_matches = [_played_fixture(10, 11, "2026-11-01", 2, 0),
                    _played_fixture(10, 12, "2026-11-05", 1, 1)]
    away_matches = [_played_fixture(20, 21, "2026-11-02", 0, 1, home=False),
                    _played_fixture(20, 22, "2026-11-06", 2, 1, home=False)]
    mock_api.side_effect = [
        mock_httpx_response(data=[_fixture()]),
        mock_httpx_response(data=home_matches),
        mock_httpx_response(data=away_matches),
        mock_httpx_response(data=[]),  # H2H
        mock_httpx_response(data=[]),  # injuries
        mock_httpx_response(data=[_team_stats()]),
        mock_httpx_response(data=[_team_stats()]),
        mock_httpx_response(data=[_standings()]),
    ]
    result = await analyze_match(9001)
    assert result["success"] is True
    assert result["analysis_status"] == "LEAGUE_ADJUSTED"
    assert result["fixture"]["id"] == 9001
    assert result["recent_form"]["home"]["form"] == "WD"
    assert result["recent_form"]["away"]["form"] == "LW"
    assert result["forecast"]["goal_rates"]["method"] == "venue_season_rates_blended_with_opponent_adjusted_recent_form"
    assert result["head_to_head"]["available"] is False
    assert result["injuries"]["available"] is True
    assert mock_api.await_count == 8


@pytest.mark.asyncio
async def test_analyze_match_falls_back_when_season_stats_are_unavailable(mock_api):
    mock_api.side_effect = [
        mock_httpx_response(data=[_fixture()]),
        mock_httpx_response(data=[_played_fixture(10, 11, "2026-11-01", 2, 0)]),
        mock_httpx_response(data=[_played_fixture(20, 21, "2026-11-02", 0, 1, home=False)]),
        mock_httpx_response(data=[]),  # H2H
        mock_httpx_response(data=[]),  # injuries
        mock_httpx_response(errors={"team": "stats unavailable"}),
        mock_httpx_response(errors={"team": "stats unavailable"}),
        mock_httpx_response(errors={"league": "standings unavailable"}),
    ]
    result = await analyze_match(9001)
    assert result["success"] is True
    assert result["analysis_status"] == "DATA_COLLECTION_WITH_FORM"
    assert result["forecast"]["goal_rates"]["method"] == "opponent_adjusted_time_weighted_recent_form_fallback"


@pytest.mark.asyncio
async def test_analyze_match_uses_venue_matched_pre_kickoff_pitchapi_xg(mock_api, monkeypatch):
    import tools.analyzer as analyzer

    fixture = _fixture()
    fixture["league"] = {"id": 2, "name": "UEFA Champions League", "season": 2026}
    home_matches = [
        _played_fixture(10, 11 + index, f"2026-11-{day:02d}", 1, 0)
        for index, day in enumerate((1, 3, 5, 7, 9))
    ]
    away_matches = [
        _played_fixture(20, 21 + index, f"2026-11-{day:02d}", 0, 1, home=False)
        for index, day in enumerate((2, 4, 6, 8, 9))
    ]
    mock_api.side_effect = [
        mock_httpx_response(data=[fixture]),
        mock_httpx_response(data=home_matches),
        mock_httpx_response(data=away_matches),
        mock_httpx_response(data=[]),
        mock_httpx_response(data=[]),
        mock_httpx_response(data=[_team_stats()]),
        mock_httpx_response(data=[_team_stats()]),
        mock_httpx_response(data=[_standings()]),
    ]

    async def fake_xg_provider(league_name, home_team, away_team, *, history_matches):
        assert league_name == "Champions League"
        assert (home_team, away_team) == ("Home FC", "Away FC")
        assert history_matches == 5
        return {
            "success": True,
            "status": "OK",
            "provider": "PitchAPI",
            "teams": {
                "home": {
                    "source": "PitchAPI",
                    "recent_matches": [
                        {"date": f"2026-11-{day:02d}", "venue": "home",
                         "xg_for": 2.0, "xg_against": 0.5}
                        for day in (1, 3, 5, 7, 9)
                    ] + [
                        {"date": "2026-11-08", "venue": "away",
                         "xg_for": 9.0, "xg_against": 9.0}
                    ],
                },
                "away": {
                    "source": "PitchAPI",
                    "recent_matches": [
                        {"date": f"2026-11-{day:02d}", "venue": "away",
                         "xg_for": 0.6, "xg_against": 1.8}
                        for day in (2, 4, 6, 8, 9)
                    ] + [
                        {"date": "2026-11-07", "venue": "home",
                         "xg_for": 9.0, "xg_against": 9.0}
                    ],
                },
            },
        }

    monkeypatch.setenv("PITCHAPI_API_KEY", "test-key")
    monkeypatch.setattr(analyzer, "_fetch_team_xg_form", fake_xg_provider)

    result = await analyze_match(9001)

    assert result["success"] is True
    assert result["xg_provider"]["provider"] == "PitchAPI"
    assert result["xg_provider"]["available"] is True
    assert result["xg_provider"]["used_for_model"] is True
    assert result["forecast"]["goal_rates"]["xg_form_used"] is True
    assert result["forecast"]["goal_rates"]["xg_matches_home"] == 5
    assert result["forecast"]["goal_rates"]["xg_matches_away"] == 5
    assert result["forecast"]["goal_rates"]["xg_venue_filter_home"] == "home"
    assert result["forecast"]["goal_rates"]["xg_venue_filter_away"] == "away"
    assert result["forecast"]["goal_rates"]["xg_blend_weight"] == 0.70
