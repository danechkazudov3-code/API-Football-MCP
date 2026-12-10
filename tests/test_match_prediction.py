"""Tests for source-first name-based fixture resolution."""
import pytest

from tools import match_prediction


def _entry(event_id, home, away, source="Sportradar Soccer API v4"):
    return {
        "source": source,
        "fixture": {
            "id": event_id,
            "date": "2026-12-12T20:00:00+00:00",
            "league": {"id": 39, "name": "Premier League"},
            "teams": {"home": {"name": home}, "away": {"name": away}},
        },
    }


@pytest.mark.asyncio
async def test_predict_match_by_names_uses_approved_source_and_exact_resolution(monkeypatch):
    calls = []

    async def fake_source(league_id, start_date, end_date, max_fixtures):
        calls.append((league_id, start_date, end_date, max_fixtures))
        return {
            "success": True,
            "source": "Sportradar Soccer API v4",
            "fixtures": [
                _entry("sr:sport_event:1", "Deportivo Alaves", "Espanyol"),
                _entry("sr:sport_event:2", "Alaves B", "Espanyol B"),
            ],
        }

    async def fake_format(source_result, start, end, timezone_name):
        assert len(source_result["fixtures"]) == 1
        assert source_result["fixtures"][0]["fixture"]["id"] == "sr:sport_event:1"
        return {
            "all_matches": [{
                "success": True,
                "status": "NO_BET",
                "odds_available": False,
                "primary_pick": {"status": "NO_BET"},
                "odds_source": None,
            }],
            "data_source": "Sportradar Soccer API v4",
            "fallback_reason": None,
            "journal": {"enabled": True, "recorded": 1},
            "odds_provider_usage": {"quota_remaining": 0},
            "warning": "No live odds available.",
        }

    monkeypatch.setattr(match_prediction, "fetch_open_matchday_scan", fake_source)
    monkeypatch.setattr("tools.scanner._format_source_result", fake_format)
    monkeypatch.setattr(
        match_prediction, "api_request",
        lambda *_a, **_k: (_ for _ in ()).throw(AssertionError("API-Football must not resolve fixtures.")),
        raising=False,
    )

    result = await match_prediction.predict_match_by_names("Deportivo Alaves", "Espanyol", "2026-12-12")
    assert result["success"] is True
    assert result["status"] == "NO_BET"
    assert result["match_resolution"]["fixture_id"] == "sr:sport_event:1"
    assert result["match_resolution"]["source"] == "Sportradar Soccer API v4"
    assert result["odds_workflow"]["available"] is False
    assert calls == [(None, "2026-12-12", "2026-12-12", 100)]


@pytest.mark.asyncio
async def test_ambiguous_exact_fixtures_fail_closed(monkeypatch):
    async def fake_source(*_args, **_kwargs):
        return {
            "success": True, "source": "Sportradar Soccer API v4",
            "fixtures": [
                _entry("sr:sport_event:1", "Home FC", "Away FC"),
                _entry("sr:sport_event:2", "Home FC", "Away FC"),
            ],
        }

    monkeypatch.setattr(match_prediction, "fetch_open_matchday_scan", fake_source)
    result = await match_prediction.predict_match_by_names("Home FC", "Away FC", "2026-12-12")
    assert result["status"] == "INSUFFICIENT_DATA"
    assert result["stage"] == "fixture_resolution"
    assert len(result["candidate_fixtures"]) == 2


@pytest.mark.asyncio
async def test_missing_exact_fixture_does_not_use_api_football(monkeypatch):
    async def fake_source(*_args, **_kwargs):
        return {"success": True, "source": "Sportradar Soccer API v4", "fixtures": [
            _entry("sr:sport_event:1", "Home FC", "Other FC")
        ]}

    monkeypatch.setattr(match_prediction, "fetch_open_matchday_scan", fake_source)
    result = await match_prediction.predict_match_by_names("Home FC", "Away FC", "2026-12-12")
    assert result["status"] == "INSUFFICIENT_DATA"
    assert result["stage"] == "fixture_resolution"
    assert "No exact upcoming" in result["reason"]


@pytest.mark.asyncio
async def test_invalid_date_is_rejected_before_provider_call(monkeypatch):
    async def no_source(*_args, **_kwargs):
        raise AssertionError("Invalid date must be rejected before provider access.")

    monkeypatch.setattr(match_prediction, "fetch_open_matchday_scan", no_source)
    result = await match_prediction.predict_match_by_names("Home FC", "Away FC", "12-12-2026")
    assert result["success"] is False
    assert result["stage"] == "input_validation"


@pytest.mark.asyncio
async def test_primary_source_failure_is_not_silently_replaced(monkeypatch):
    async def failed_source(*_args, **_kwargs):
        return {"success": False, "source": "Sportradar", "status": "RATE_LIMITED", "error": "quota"}

    monkeypatch.setattr(match_prediction, "fetch_open_matchday_scan", failed_source)
    result = await match_prediction.predict_match_by_names("Home FC", "Away FC", "2026-12-12")
    assert result["success"] is False
    assert result["stage"] == "fixture_discovery"
    assert result["source_status"] == "RATE_LIMITED"
