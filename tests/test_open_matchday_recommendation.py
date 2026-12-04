from __future__ import annotations

import pytest

import tools.recommendation as recommendation


def _open_entry() -> dict:
    form = {
        "available": True,
        "matches_played": 10,
        "average_goals_scored": 1.65,
        "average_goals_conceded": 1.05,
        "matches": [],
    }
    return {
        "fixture": {
            "id": "open-matchday:39:2026-12-06:Arsenal:Chelsea",
            "date": "2026-12-06T15:00:00",
            "league": {"id": 39, "name": "Premier League", "season": 2026},
            "teams": {
                "home": {"name": "Arsenal"},
                "away": {"name": "Chelsea"},
            },
        },
        "home_form": form,
        "away_form": form,
        "home_venue_form": form,
        "away_venue_form": form,
        "model_home_form": form,
        "model_away_form": form,
        "opponent_strengths": {},
    }


def _provider_response() -> dict:
    return {
        "success": True,
        "retrieved_at": "2026-12-06T14:50:00+00:00",
        "quota": {"remaining": 491, "used": 9, "last_cost": 2},
        "data": [{
            "id": "odds-event-1",
            "sport_key": "soccer_epl",
            "commence_time": "2026-12-06T15:00:00Z",
            "home_team": "Arsenal",
            "away_team": "Chelsea",
            "bookmakers": [{
                "key": "book_a",
                "title": "Book A",
                "last_update": "2026-12-06T14:45:00Z",
                "markets": [
                    {"key": "h2h", "outcomes": [
                        {"name": "Arsenal", "price": 2.1},
                        {"name": "Chelsea", "price": 3.4},
                        {"name": "Draw", "price": 3.5},
                    ]},
                    {"key": "totals", "outcomes": [
                        {"name": "Over", "price": 1.9, "point": 2.5},
                        {"name": "Under", "price": 1.95, "point": 2.5},
                    ]},
                ],
            }],
        }],
    }


def test_open_matchday_event_matches_exact_teams_and_date():
    result = recommendation.match_odds_api_event_to_open_matchday_fixture(
        _provider_response()["data"][0], _open_entry()["fixture"]
    )
    assert result["status"] == "MATCHED"
    assert result["fixture_id"].startswith("open-matchday:")


def test_open_matchday_event_rejects_team_or_date_mismatch():
    event = _provider_response()["data"][0]
    event["home_team"] = "Arsenal FC"
    assert recommendation.match_odds_api_event_to_open_matchday_fixture(
        event, _open_entry()["fixture"]
    )["status"] == "NOT_FOUND"

    event = _provider_response()["data"][0]
    event["commence_time"] = "2026-12-10T15:00:00Z"
    assert recommendation.match_odds_api_event_to_open_matchday_fixture(
        event, _open_entry()["fixture"]
    )["status"] == "DATE_MISMATCH"


@pytest.mark.asyncio
async def test_open_matchday_forecast_uses_live_odds_without_api_football(monkeypatch):
    async def fake_odds(sport_key, *, regions, markets, bookmakers=None):
        assert sport_key == "soccer_epl"
        assert regions == "eu"
        assert markets == "h2h,totals"
        return _provider_response()

    monkeypatch.setattr(recommendation, "get_the_odds_api_soccer_odds", fake_odds)
    result = await recommendation.predict_open_matchday_entry(_open_entry())

    assert result["success"] is True
    assert result["data_source"] == "open-matchday"
    assert result["odds_source"].startswith("The Odds API")
    assert result["odds_available"] is True
    assert result["odds_provider_match"]["status"] == "MATCHED"
    assert result["odds_provider_quota"]["remaining"] == 491
    assert result["available_odds"]
    assert result["model_validated"] is False
    assert result["journal_recorded"] is False
    assert result["match_analysis"]["xg"]["available"] is False


@pytest.mark.asyncio
async def test_open_matchday_forecast_keeps_model_when_odds_event_is_missing(monkeypatch):
    async def fake_odds(sport_key, *, regions, markets, bookmakers=None):
        return {
            "success": True,
            "retrieved_at": "2026-12-06T14:50:00+00:00",
            "quota": {"remaining": 493, "used": 7, "last_cost": 2},
            "data": [],
        }

    monkeypatch.setattr(recommendation, "get_the_odds_api_soccer_odds", fake_odds)
    result = await recommendation.predict_open_matchday_entry(_open_entry())

    assert result["success"] is True
    assert result["odds_available"] is False
    assert result["available_odds"] == []
    assert result["odds_provider_match"]["status"] == "NOT_FOUND"
    assert result["model_validated"] is False


@pytest.mark.asyncio
async def test_open_matchday_forecast_reuses_supplied_odds_response(monkeypatch):
    async def unexpected_odds(*args, **kwargs):
        raise AssertionError("A supplied odds response must avoid a second provider request.")

    monkeypatch.setattr(recommendation, "get_the_odds_api_soccer_odds", unexpected_odds)
    result = await recommendation.predict_open_matchday_entry(
        _open_entry(), odds_response=_provider_response()
    )

    assert result["success"] is True
    assert result["odds_available"] is True
    assert result["odds_provider_match"]["status"] == "MATCHED"
    assert result["journal_recorded"] is False


@pytest.mark.asyncio
async def test_open_matchday_user_prediction_is_saved_when_requested(monkeypatch):
    calls = []

    def fake_record(reports, *, data_source, mode):
        calls.append((reports, data_source, mode))
        return {"enabled": True, "recorded": 1, "captured_at": "2026-12-06T15:00:00Z"}

    async def fake_odds(sport_key, *, regions, markets, bookmakers=None):
        return _provider_response()

    monkeypatch.setattr(recommendation, "record_scan_reports", fake_record)
    monkeypatch.setattr(recommendation, "get_the_odds_api_soccer_odds", fake_odds)
    result = await recommendation.predict_open_matchday_entry(
        _open_entry(), record_to_journal=True
    )

    assert result["journal_recorded"] is True
    assert result["journal_write_status"]["recorded"] == 1
    assert len(calls) == 1
    assert calls[0][1:] == ("open-matchday", "PREMATCH")
    assert calls[0][0][0]["model_validated"] is False
    assert calls[0][0][0]["fixture"]["id"].startswith("open-matchday:")
