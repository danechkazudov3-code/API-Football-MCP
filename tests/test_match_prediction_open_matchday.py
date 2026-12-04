from __future__ import annotations

import pytest

import tools.match_prediction as match_prediction


def _entry():
    return {
        "fixture": {
            "id": "open-matchday:39:2026-12-06:Arsenal:Chelsea",
            "date": "2026-12-06T15:00:00",
            "league": {"id": 39, "name": "Premier League"},
            "teams": {
                "home": {"name": "Arsenal"},
                "away": {"name": "Chelsea"},
            },
        }
    }


@pytest.mark.asyncio
async def test_predict_match_by_names_falls_back_to_open_matchday(monkeypatch):
    async def failed_api(endpoint, params):
        return {"success": False, "error": "Free plan does not include 2026 season."}

    async def open_scan(league_id, start_date, end_date, max_fixtures):
        assert league_id is None
        assert start_date == "2026-12-06"
        assert end_date == "2026-12-06"
        return {"success": True, "fixtures": [_entry()]}

    async def fake_prediction(entry, *, record_to_journal=False):
        assert record_to_journal is True
        return {
            "success": True,
            "status": "INSUFFICIENT_DATA",
            "odds_source": None,
            "odds_available": False,
            "model_validated": False,
            "warning": "Experimental forecast only.",
        }

    monkeypatch.setattr(match_prediction, "api_request", failed_api)
    monkeypatch.setattr(match_prediction, "fetch_open_matchday_scan", open_scan)
    monkeypatch.setattr(match_prediction, "predict_open_matchday_entry", fake_prediction)

    result = await match_prediction.predict_match_by_names(
        "Arsenal", "Chelsea", "2026-12-06"
    )

    assert result["success"] is True
    assert result["match_resolution"]["source"] == "Open-Matchday"
    assert result["data_source"] == "open-matchday"
    assert result["prediction"]["model_validated"] is False


@pytest.mark.asyncio
async def test_open_matchday_fallback_does_not_guess_between_multiple_matches(monkeypatch):
    async def failed_api(endpoint, params):
        return {"success": False, "error": "API-Football unavailable."}

    async def open_scan(league_id, start_date, end_date, max_fixtures):
        return {"success": True, "fixtures": [_entry(), _entry()]}

    monkeypatch.setattr(match_prediction, "api_request", failed_api)
    monkeypatch.setattr(match_prediction, "fetch_open_matchday_scan", open_scan)

    result = await match_prediction.predict_match_by_names(
        "Arsenal", "Chelsea", "2026-12-06"
    )

    assert result["success"] is True
    assert result["status"] == "INSUFFICIENT_DATA"
    assert result["stage"] == "open_matchday_fixture_resolution"
    assert "No fixture was selected automatically" in result["reason"]
