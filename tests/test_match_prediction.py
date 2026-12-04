"""Tests for name-based fixture resolution and automatic prediction handoff."""

import pytest

from tools import match_prediction


@pytest.mark.asyncio
async def test_predict_match_by_names_resolves_unique_fixture_and_fetches_prediction(monkeypatch):
    calls = []

    async def fake_api_request(endpoint, params):
        calls.append((endpoint, params))
        if endpoint == "/teams" and params["search"] == "Alaves":
            return {"success": True, "data": [{"team": {"id": 263, "name": "Deportivo Alaves", "country": "Spain"}}]}
        if endpoint == "/teams" and params["search"] == "Espanyol":
            return {"success": True, "data": [{"team": {"id": 540, "name": "Espanyol", "country": "Spain"}}]}
        if endpoint == "/fixtures":
            return {"success": True, "data": [{
                "fixture": {"id": 991, "date": "2026-12-04T20:00:00+00:00", "status": {"short": "NS"}},
                "teams": {"home": {"id": 263, "name": "Deportivo Alaves"}, "away": {"id": 540, "name": "Espanyol"}},
                "league": {"name": "La Liga", "country": "Spain"},
            }]}
        raise AssertionError((endpoint, params))

    async def fake_prediction(fixture_id):
        assert fixture_id == 991
        return {
            "success": True,
            "status": "LEAN",
            "odds_source": "API-Football; PARI preferred",
            "odds_retrieved_at": "2026-12-04T18:00:00+00:00",
            "odds_available": True,
            "primary_pick": {"bookmaker": "PARI", "odds": 1.91},
        }

    monkeypatch.setattr(match_prediction, "api_request", fake_api_request)
    monkeypatch.setattr(match_prediction, "predict_match_bet", fake_prediction)

    result = await match_prediction.predict_match_by_names("Alaves", "Espanyol", "2026-12-04")

    assert result["success"] is True
    assert result["match_resolution"]["fixture_id"] == 991
    assert result["prediction"]["primary_pick"]["bookmaker"] == "PARI"
    assert result["odds_workflow"]["automatic"] is True
    assert calls[-1][0] == "/fixtures"


@pytest.mark.asyncio
async def test_ambiguous_team_names_fail_closed_without_fixture_or_odds(monkeypatch):
    async def fake_api_request(endpoint, params):
        if params["search"] == "United":
            return {"success": True, "data": [
                {"team": {"id": 1, "name": "Manchester United"}},
                {"team": {"id": 2, "name": "Newcastle United"}},
            ]}
        return {"success": True, "data": [{"team": {"id": 3, "name": "Chelsea"}}]}

    async def no_prediction(_fixture_id):
        raise AssertionError("Prediction must not run for ambiguous team names.")

    monkeypatch.setattr(match_prediction, "api_request", fake_api_request)
    monkeypatch.setattr(match_prediction, "predict_match_bet", no_prediction)

    result = await match_prediction.predict_match_by_names("United", "Chelsea")
    assert result["status"] == "INSUFFICIENT_DATA"
    assert result["stage"] == "team_resolution"
    assert len(result["home_team_candidates"]) == 2


@pytest.mark.asyncio
async def test_ambiguous_fixtures_fail_closed(monkeypatch):
    async def fake_api_request(endpoint, params):
        if endpoint == "/teams":
            team_id = 1 if params["search"] == "Home FC" else 2
            name = "Home FC" if team_id == 1 else "Away FC"
            return {"success": True, "data": [{"team": {"id": team_id, "name": name}}]}
        return {"success": True, "data": [
            {"fixture": {"id": 10, "date": "2026-12-05T10:00:00Z", "status": {"short": "NS"}},
             "teams": {"home": {"id": 1, "name": "Home FC"}, "away": {"id": 2, "name": "Away FC"}}},
            {"fixture": {"id": 11, "date": "2026-12-10T10:00:00Z", "status": {"short": "NS"}},
             "teams": {"home": {"id": 1, "name": "Home FC"}, "away": {"id": 2, "name": "Away FC"}}},
        ]}

    async def no_prediction(_fixture_id):
        raise AssertionError("Prediction must not run when multiple fixtures match.")

    monkeypatch.setattr(match_prediction, "api_request", fake_api_request)
    monkeypatch.setattr(match_prediction, "predict_match_bet", no_prediction)

    result = await match_prediction.predict_match_by_names("Home FC", "Away FC")
    assert result["status"] == "INSUFFICIENT_DATA"
    assert result["stage"] == "fixture_resolution"
    assert len(result["candidate_fixtures"]) == 2


@pytest.mark.asyncio
async def test_invalid_date_is_rejected(monkeypatch):
    async def no_api_request(*_args, **_kwargs):
        raise AssertionError("No API request should be made for invalid date.")

    monkeypatch.setattr(match_prediction, "api_request", no_api_request)
    result = await match_prediction.predict_match_by_names("Home FC", "Away FC", "04-12-2026")
    assert result["success"] is False
    assert result["stage"] == "input_validation"
