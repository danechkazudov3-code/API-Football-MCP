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
            "odds_source": "API-Football; TestBookmaker preferred",
            "odds_retrieved_at": "2026-12-04T18:00:00+00:00",
            "odds_available": True,
            "primary_pick": {"bookmaker": "TestBookmaker", "odds": 1.91},
        }

    monkeypatch.setattr(match_prediction, "api_request", fake_api_request)
    monkeypatch.setattr(match_prediction, "predict_match_bet", fake_prediction)

    result = await match_prediction.predict_match_by_names("Alaves", "Espanyol", "2026-12-04")

    assert result["success"] is True
    assert result["match_resolution"]["fixture_id"] == 991
    assert result["prediction"]["primary_pick"]["bookmaker"] == "TestBookmaker"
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


@pytest.mark.asyncio
async def test_odds_are_returned_even_when_model_has_insufficient_data(monkeypatch):
    from tools import recommendation

    async def fake_analysis(_fixture_id):
        return {
            "success": True,
            "fixture": {"id": 777},
            "analysis_status": "INSUFFICIENT_DATA",
            "forecast": {"available": False, "reason": "Not enough completed matches."},
        }

    async def fake_odds(_endpoint, _params):
        return {
            "success": True,
            "retrieved_at": "2026-12-04T12:00:00+00:00",
            "data": [{
                "update": "2026-12-04T11:59:00+00:00",
                "bookmakers": [{
                    "name": "TestBookmaker",
                    "bets": [{
                        "name": "Match Winner",
                        "values": [
                            {"value": "Home", "odd": "2.10"},
                            {"value": "Draw", "odd": "3.20"},
                            {"value": "Away", "odd": "3.60"},
                        ],
                    }],
                }],
            }],
        }

    monkeypatch.setattr(recommendation, "analyze_match", fake_analysis)
    monkeypatch.setattr(recommendation, "api_request", fake_odds)

    result = await recommendation.predict_match_bet(777)
    assert result["status"] == "INSUFFICIENT_DATA"
    assert result["odds_available"] is True
    assert len(result["available_odds"]) == 3
    assert all(item["bookmaker"] == "TestBookmaker" for item in result["available_odds"])
    assert result["available_odds"][0]["odds_observed_at"] == "2026-12-04T12:00:00+00:00"



@pytest.mark.asyncio
async def test_name_to_forecast_and_journal_is_one_integrated_flow(monkeypatch):
    """Exercise name resolution -> real recommendation orchestration -> journal handoff."""
    from tools import recommendation

    api_calls = []

    async def fake_api_request(endpoint, params):
        api_calls.append((endpoint, params))
        if endpoint == "/teams" and params["search"] == "Home FC":
            return {"success": True, "data": [{"team": {"id": 101, "name": "Home FC"}}]}
        if endpoint == "/teams" and params["search"] == "Away FC":
            return {"success": True, "data": [{"team": {"id": 202, "name": "Away FC"}}]}
        if endpoint == "/fixtures":
            return {"success": True, "data": [{
                "fixture": {
                    "id": 303,
                    "date": "2026-12-12T18:00:00+00:00",
                    "status": {"short": "NS"},
                },
                "teams": {
                    "home": {"id": 101, "name": "Home FC"},
                    "away": {"id": 202, "name": "Away FC"},
                },
                "league": {"id": 39, "name": "Premier League", "country": "England"},
            }]}
        raise AssertionError((endpoint, params))

    async def fake_analysis(fixture_id):
        assert fixture_id == 303
        return {
            "success": True,
            "fixture": {
                "id": 303,
                "date": "2026-12-12T18:00:00+00:00",
                "league": {"id": 39, "name": "Premier League"},
                "teams": {
                    "home": {"id": 101, "name": "Home FC"},
                    "away": {"id": 202, "name": "Away FC"},
                },
            },
            "analysis_status": "DATA_COLLECTION_WITH_FORM",
            "data_source": "test-fixture",
            "forecast": {
                "available": True,
                "model": "experimental_poisson_baseline",
                "candidates": [{
                    "market": "1X2",
                    "selection": "Home win",
                    "model_probability": 0.60,
                }],
            },
        }

    async def fake_load_odds(_analysis):
        return {
            "best_prices": {
                "home_win": {
                    "market": "1X2",
                    "selection": "Home win",
                    "odds": 2.10,
                    "bookmaker": "ExampleBook",
                    "odds_source": "The Odds API",
                    "odds_observed_at": "2026-12-08T07:00:00+00:00",
                    "provider_updated_at": "2026-12-08T06:59:00+00:00",
                    "implied_probability": 1 / 2.10,
                    "no_vig_probability": 0.45,
                    "market_complete": True,
                },
            },
            "response": {
                "success": True,
                "retrieved_at": "2026-12-08T07:00:00+00:00",
            },
            "source": "The Odds API",
            "fallback_reason": None,
            "provider_match": {"status": "MATCHED"},
            "provider_quota": {"requests_used": 0, "test_fixture": True},
            "rate_limit_remaining": None,
        }

    journal_calls = []

    def fake_record_scan_reports(reports, **kwargs):
        journal_calls.append((reports, kwargs))
        return {"enabled": True, "recorded": 1}

    monkeypatch.setattr(match_prediction, "api_request", fake_api_request)
    monkeypatch.setattr(recommendation, "analyze_match", fake_analysis)
    monkeypatch.setattr(recommendation, "_load_fixture_odds", fake_load_odds)
    monkeypatch.setattr(recommendation, "record_scan_reports", fake_record_scan_reports)
    # Keep the actual recommendation implementation in the chain; only external I/O is mocked.
    monkeypatch.setattr(match_prediction, "predict_match_bet", recommendation.predict_match_bet)

    result = await match_prediction.predict_match_by_names("Home FC", "Away FC", "2026-12-12")

    assert result["success"] is True
    assert result["match_resolution"]["fixture_id"] == 303
    assert result["prediction"]["primary_pick"]["selection"] == "Home win"
    assert result["prediction"]["primary_pick"]["status"] == "LEAN"
    assert result["prediction"]["primary_pick"]["odds"] == 2.10
    assert result["prediction"]["odds_source"] == "The Odds API"
    assert result["prediction"]["journal_recorded"] is True
    assert result["prediction"]["journal_write_status"]["recorded"] == 1
    assert len(journal_calls) == 1
    saved_report = journal_calls[0][0][0]
    assert saved_report["fixture"]["id"] == 303
    assert saved_report["candidates"][0]["selection"] == "Home win"
    assert saved_report["candidates"][0]["model_probability"] == 0.60
    assert saved_report["candidates"][0]["odds"] == 2.10
    assert saved_report["model_validated"] is False
    assert api_calls[-1][0] == "/fixtures"
