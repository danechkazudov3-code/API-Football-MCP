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

@pytest.mark.asyncio
async def test_scan_builds_recent_form_from_sportradar_competitor_summaries(monkeypatch):
    from tools import sportradar_provider as provider

    daily_payload = {
        "schedules": [{
            "sport_event": {
                "id": "sr:sport_event:100",
                "start_time": "2026-12-12T20:00:00+00:00",
                "competitors": [
                    {"id": "sr:competitor:1", "name": "Home FC", "qualifier": "home"},
                    {"id": "sr:competitor:2", "name": "Away FC", "qualifier": "away"},
                ],
                "sport_event_context": {
                    "competition": {"id": "sr:competition:17", "name": "Premier League"},
                    "season": {"year": "26/27"},
                },
            },
            "sport_event_status": {"status": "not_started"},
        }]
    }

    def old_match(home_id, home_name, away_id, away_name, score_home, score_away):
        return {
            "sport_event": {
                "id": f"sr:sport_event:{home_id}{away_id}",
                "start_time": "2026-11-01T15:00:00+00:00",
                "competitors": [
                    {"id": home_id, "name": home_name, "qualifier": "home"},
                    {"id": away_id, "name": away_name, "qualifier": "away"},
                ],
                "sport_event_context": {"competition": {"name": "Premier League"}},
            },
            "sport_event_status": {
                "status": "ended", "home_score": score_home, "away_score": score_away,
            },
            "statistics": {"competitors": [
                {"qualifier": "home", "statistics": {"shots_total": 10, "shots_on_target": 4}},
                {"qualifier": "away", "statistics": {"shots_total": 7, "shots_on_target": 2}},
            ]},
        }

    async def fake_get_json(path, params=None):
        if path.startswith("schedules/"):
            return {"success": True, "status": "OK", "data": daily_payload}
        if path == "competitors/sr:competitor:1/summaries.json":
            return {"success": True, "status": "OK", "data": {
                "summaries": [old_match("sr:competitor:1", "Home FC", "sr:competitor:3", "Other FC", 2, 0)]
            }}
        if path == "competitors/sr:competitor:2/summaries.json":
            return {"success": True, "status": "OK", "data": {
                "summaries": [old_match("sr:competitor:4", "Other FC 2", "sr:competitor:2", "Away FC", 1, 1)]
            }}
        raise AssertionError(path)

    monkeypatch.setenv("SPORTRADAR_API_KEY", "test-key")
    monkeypatch.setattr(provider, "_get_json", fake_get_json)
    result = await provider.fetch_sportradar_scan(39, "2026-12-12", "2026-12-12", 10)
    data = result["data"]
    assert result["success"] is True
    assert data["fixtures_found_in_window"] == 1
    fixture = data["fixtures"][0]
    assert fixture["source"] == "Sportradar Soccer API v4"
    assert fixture["home_form"]["goals_scored"] == 2
    assert fixture["away_form"]["goals_scored"] == 1
    assert fixture["home_form"]["statistics"]["shots"]["average_for"] == 10.0


@pytest.mark.asyncio
async def test_scan_does_not_fallback_when_sportradar_key_is_configured_but_feed_fails(monkeypatch):
    from tools import sportradar_provider as provider

    monkeypatch.setenv("SPORTRADAR_API_KEY", "test-key")

    async def failed(path, params=None):
        return {"success": False, "status": "RATE_LIMITED", "error": "quota"}

    monkeypatch.setattr(provider, "_get_json", failed)
    result = await provider.fetch_sportradar_scan(39, "2026-12-12", "2026-12-12", 10)
    assert result["success"] is False
    assert result["status"] == "RATE_LIMITED"

def test_sportradar_history_uses_normal_time_score_when_available():
    row = {
        "sport_event": {
            "id": "sr:sport_event:999",
            "start_time": "2026-11-01T15:00:00+00:00",
            "competitors": [
                {"id": "sr:competitor:1", "name": "Home FC", "qualifier": "home"},
                {"id": "sr:competitor:2", "name": "Away FC", "qualifier": "away"},
            ],
        },
        "sport_event_status": {
            "status": "ended", "home_score": 3, "away_score": 2,
            "home_normaltime_score": 1, "away_normaltime_score": 1,
        },
    }
    from tools import sportradar_provider as provider
    result = provider._result_row_from_summary(row)
    assert result is not None
    assert result["ft_home"] == "1"
    assert result["ft_away"] == "1"
    assert result["score_basis"] == "normal_time"



@pytest.mark.asyncio
async def test_scan_applies_history_cutoff_per_fixture_kickoff(monkeypatch):
    from tools import sportradar_provider as provider

    def fixture(event_id, kickoff, away_id, away_name):
        return {
            "sport_event": {
                "id": event_id,
                "start_time": kickoff,
                "competitors": [
                    {"id": "sr:competitor:1", "name": "Home FC", "qualifier": "home"},
                    {"id": away_id, "name": away_name, "qualifier": "away"},
                ],
                "sport_event_context": {
                    "competition": {"id": "sr:competition:17", "name": "Premier League"},
                    "season": {"year": "26/27"},
                },
            },
            "sport_event_status": {"status": "not_started"},
        }

    def history(event_id, kickoff, away_id, away_name, home_score):
        return {
            "sport_event": {
                "id": event_id,
                "start_time": kickoff,
                "competitors": [
                    {"id": "sr:competitor:1", "name": "Home FC", "qualifier": "home"},
                    {"id": away_id, "name": away_name, "qualifier": "away"},
                ],
                "sport_event_context": {"competition": {"name": "Premier League"}},
            },
            "sport_event_status": {"status": "ended", "home_score": home_score, "away_score": 0},
        }

    daily = {"schedules": [
        fixture("sr:sport_event:101", "2026-12-12T20:00:00+00:00", "sr:competitor:2", "Away FC"),
        fixture("sr:sport_event:102", "2026-12-13T20:00:00+00:00", "sr:competitor:4", "Away FC 2"),
    ]}
    home_history = [
        history("sr:sport_event:90", "2026-11-01T15:00:00+00:00", "sr:competitor:3", "Other FC", 1),
        history("sr:sport_event:91", "2026-12-12T21:00:00+00:00", "sr:competitor:5", "Later FC", 3),
    ]

    async def fake_get_json(path, params=None):
        if path.startswith("schedules/"):
            return {"success": True, "status": "OK", "data": daily}
        if path == "competitors/sr:competitor:1/summaries.json":
            return {"success": True, "status": "OK", "data": {"summaries": home_history}}
        if path.startswith("competitors/"):
            return {"success": True, "status": "OK", "data": {"summaries": []}}
        raise AssertionError(path)

    monkeypatch.setenv("SPORTRADAR_API_KEY", "test-key")
    monkeypatch.setattr(provider, "_get_json", fake_get_json)
    result = await provider.fetch_sportradar_scan(39, "2026-12-12", "2026-12-13", 10)

    assert result["success"] is True
    forecasts = result["data"]["fixtures"]
    assert len(forecasts) == 2
    assert forecasts[0]["fixture"]["id"] == "sr:sport_event:101"
    assert forecasts[0]["home_form"]["goals_scored"] == 1
    assert forecasts[1]["fixture"]["id"] == "sr:sport_event:102"
    assert forecasts[1]["home_form"]["goals_scored"] == 4

@pytest.mark.asyncio
async def test_scan_applies_historical_cutoff_per_fixture_kickoff(monkeypatch):
    from tools import sportradar_provider as provider

    def scheduled(event_id, kickoff):
        return {
            "sport_event": {
                "id": event_id, "start_time": kickoff,
                "competitors": [
                    {"id": "sr:competitor:1", "name": "Home FC", "qualifier": "home"},
                    {"id": "sr:competitor:2", "name": "Away FC", "qualifier": "away"},
                ],
            },
            "sport_event_context": {
                "competition": {"id": "sr:competition:17", "name": "Premier League"},
                "season": {"year": "26/27"},
            },
            "sport_event_status": {"status": "not_started"},
        }

    schedules = {
        "schedules/2026-12-12/schedules.json": {"schedules": [scheduled("sr:sport_event:100", "2026-12-12T20:00:00+00:00")]},
        "schedules/2026-12-13/schedules.json": {"schedules": []},
        "schedules/2026-12-14/schedules.json": {"schedules": []},
        "schedules/2026-12-15/schedules.json": {"schedules": [scheduled("sr:sport_event:101", "2026-12-15T20:00:00+00:00")]},
    }

    def result(event_id, match_date, home, away, home_score, away_score):
        return {
            "sport_event": {
                "id": event_id, "start_time": match_date,
                "competitors": [
                    {"id": home[0], "name": home[1], "qualifier": "home"},
                    {"id": away[0], "name": away[1], "qualifier": "away"},
                ],
            },
            "sport_event_status": {"status": "ended", "home_score": home_score, "away_score": away_score},
        }

    async def fake_get_json(path, params=None):
        if path in schedules:
            return {"success": True, "status": "OK", "data": schedules[path]}
        if path == "competitors/sr:competitor:1/summaries.json":
            return {"success": True, "status": "OK", "data": {"summaries": [
                result("sr:sport_event:201", "2026-11-01T15:00:00+00:00",
                       ("sr:competitor:1", "Home FC"), ("sr:competitor:3", "Other FC"), 2, 0),
                result("sr:sport_event:202", "2026-12-13T15:00:00+00:00",
                       ("sr:competitor:1", "Home FC"), ("sr:competitor:4", "Other FC 2"), 1, 0),
            ]}}
        if path == "competitors/sr:competitor:2/summaries.json":
            return {"success": True, "status": "OK", "data": {"summaries": [
                result("sr:sport_event:203", "2026-11-02T15:00:00+00:00",
                       ("sr:competitor:3", "Other FC"), ("sr:competitor:2", "Away FC"), 0, 1),
                result("sr:sport_event:204", "2026-12-14T15:00:00+00:00",
                       ("sr:competitor:4", "Other FC 2"), ("sr:competitor:2", "Away FC"), 1, 1),
            ]}}
        raise AssertionError(path)

    monkeypatch.setenv("SPORTRADAR_API_KEY", "test-key")
    monkeypatch.setattr(provider, "_get_json", fake_get_json)
    result = await provider.fetch_sportradar_scan(39, "2026-12-12", "2026-12-15", 10)
    first, second = result["data"]["fixtures"]
    assert first["home_form"]["matches_played"] == 1
    assert first["away_form"]["matches_played"] == 1
    assert second["home_form"]["matches_played"] == 2
    assert second["away_form"]["matches_played"] == 2

