"""Tests for the Sportradar-native match analyzer."""
import pytest

from tools import analyzer


def _entry():
    form = {
        "available": True, "matches_played": 5,
        "goals_scored": 7, "goals_conceded": 4,
        "average_goals_scored": 1.4, "average_goals_conceded": 0.8,
        "matches": [],
    }
    return {
        "fixture": {
            "id": "sr:sport_event:123",
            "date": "2026-12-12T20:00:00+00:00",
            "league": {"id": 39, "name": "Premier League"},
            "teams": {"home": {"name": "Home FC"}, "away": {"name": "Away FC"}},
        },
        "home_form": form, "away_form": form,
        "home_venue_form": form, "away_venue_form": form,
        "model_home_form": form, "model_away_form": form,
        "history_data_quality": {"home_history_available": True, "away_history_available": True},
    }


@pytest.mark.asyncio
async def test_analyze_match_rejects_api_football_numeric_fixture_ids():
    result = await analyzer.analyze_match("123")
    assert result["success"] is False
    assert result["status"] == "SOURCE_MIGRATION_REQUIRED"


@pytest.mark.asyncio
async def test_analyze_match_uses_sportradar_summary_and_competitor_form(monkeypatch):
    async def fake_summary(event_id):
        assert event_id == "sr:sport_event:123"
        return {
            "success": True,
            "data": {
                "event": {"id": event_id, "start_time": "2026-12-12T20:00:00+00:00"},
                "competition": {"name": "Premier League"},
                "team_statistics": {"available": False, "reason": "pre-match"},
            },
        }

    async def fake_scan(league_id, start_date, end_date, max_fixtures):
        assert (league_id, start_date, end_date, max_fixtures) == (39, "2026-12-12", "2026-12-12", 100)
        return {"success": True, "data": {"fixtures": [_entry()], "data_limitations": ["mocked"]}}

    monkeypatch.setattr(analyzer, "get_sportradar_match_summary", fake_summary)
    monkeypatch.setattr(analyzer, "fetch_sportradar_scan", fake_scan)
    monkeypatch.setattr(analyzer, "forecast_from_recent_form", lambda *_args: {
        "available": True, "model": "poisson", "candidates": [],
        "market_probabilities": {"home_win": 0.5},
    })

    result = await analyzer.analyze_match("sr:sport_event:123")
    assert result["success"] is True
    assert result["data_source"] == "sportradar"
    assert result["fixture"]["id"] == "sr:sport_event:123"
    assert result["forecast"]["available"] is True
    assert result["xg_provider"]["provider"] == "StatZ"
    assert result["xg_provider"]["available"] is False


@pytest.mark.asyncio
async def test_analyze_match_fails_closed_when_event_is_not_in_upcoming_schedule(monkeypatch):
    async def fake_summary(event_id):
        return {
            "success": True,
            "data": {
                "event": {"id": event_id, "start_time": "2026-12-12T20:00:00+00:00"},
                "competition": {"name": "Premier League"},
            },
        }

    async def fake_scan(*_args):
        return {"success": True, "data": {"fixtures": []}}

    monkeypatch.setattr(analyzer, "get_sportradar_match_summary", fake_summary)
    monkeypatch.setattr(analyzer, "fetch_sportradar_scan", fake_scan)
    result = await analyzer.analyze_match("sr:sport_event:123")
    assert result["success"] is False
    assert result["status"] == "NOT_FOUND_OR_NOT_UPCOMING"


@pytest.mark.asyncio
async def test_analyze_match_propagates_sportradar_not_configured(monkeypatch):
    async def fake_summary(_event_id):
        return {"success": False, "status": "NOT_CONFIGURED", "error": "missing key"}

    monkeypatch.setattr(analyzer, "get_sportradar_match_summary", fake_summary)
    result = await analyzer.analyze_match("sr:sport_event:123")
    assert result["success"] is False
    assert result["status"] == "NOT_CONFIGURED"
