"""Tests for the read-only Sportradar Soccer v4 adapter."""

import pytest

from tools import sportradar_provider as provider


@pytest.mark.asyncio
async def test_daily_schedule_fails_closed_without_key(monkeypatch):
    monkeypatch.delenv("SPORTRADAR_API_KEY", raising=False)
    result = await provider.get_sportradar_daily_schedule("2026-12-10")
    assert result["success"] is False
    assert result["status"] == "NOT_CONFIGURED"
    assert result["source"] == "Sportradar Soccer API v4"


@pytest.mark.asyncio
async def test_daily_schedule_normalizes_sides_and_competition(monkeypatch):
    async def fake_get_json(path, params=None):
        return {
            "success": True,
            "status": "OK",
            "data": {
                "schedules": [{
                    "sport_event": {
                        "id": "sr:sport_event:123",
                        "start_time": "2026-12-10T19:00:00+00:00",
                        "competitors": [
                            {"id": "sr:competitor:1", "name": "Home FC", "qualifier": "home"},
                            {"id": "sr:competitor:2", "name": "Away FC", "qualifier": "away"},
                        ],
                    },
                    "sport_event_context": {
                        "competition": {"id": "sr:competition:17", "name": "Premier League"}
                    },
                    "sport_event_status": {"status": "not_started"},
                }]
            },
        }

    monkeypatch.setattr(provider, "_get_json", fake_get_json)
    result = await provider.get_sportradar_daily_schedule("2026-12-10")
    event = result["data"]["events"][0]
    assert result["success"] is True
    assert event["event_id"] == "sr:sport_event:123"
    assert event["home"]["name"] == "Home FC"
    assert event["away"]["name"] == "Away FC"
    assert event["competition"]["name"] == "Premier League"


@pytest.mark.asyncio
async def test_match_summary_rejects_non_sportradar_id():
    result = await provider.get_sportradar_match_summary("12345")
    assert result["success"] is False
    assert result["status"] == "INVALID_EVENT_ID"


@pytest.mark.asyncio
async def test_match_summary_keeps_provider_and_team_statistics(monkeypatch):
    async def fake_get_json(path, params=None):
        return {
            "success": True,
            "status": "OK",
            "data": {
                "sport_event": {
                    "id": "sr:sport_event:123",
                    "competitors": [
                        {"id": "sr:competitor:1", "name": "Home FC", "qualifier": "home"},
                        {"id": "sr:competitor:2", "name": "Away FC", "qualifier": "away"},
                    ],
                },
                "sport_event_status": {"status": "ended", "home_score": 2, "away_score": 1},
                "sport_event_context": {"competition": {"name": "Premier League"}},
                "statistics": {"competitors": [
                    {"id": "sr:competitor:1", "name": "Home FC", "qualifier": "home",
                     "statistics": {"shots_on_target": 5}},
                    {"id": "sr:competitor:2", "name": "Away FC", "qualifier": "away",
                     "statistics": {"shots_on_target": 2}},
                ]},
            },
        }

    monkeypatch.setattr(provider, "_get_json", fake_get_json)
    result = await provider.get_sportradar_match_summary("sr:sport_event:123")
    assert result["success"] is True
    assert result["data"]["event"]["home_score"] == 2
    assert result["data"]["team_statistics"][0]["statistics"]["shots_on_target"] == 5
