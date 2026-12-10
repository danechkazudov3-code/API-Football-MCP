from __future__ import annotations

import pytest

import scripts.daily_prediction_collector as collector


def test_recordable_forecast_requires_valid_model_probability():
    assert collector.is_recordable_forecast({
        "success": True,
        "forecast": {"available": True},
        "candidates": [{"model_probability": 0.62}],
    })
    assert not collector.is_recordable_forecast({
        "success": False,
        "forecast": {"available": True},
        "candidates": [{"model_probability": 0.62}],
    })
    assert not collector.is_recordable_forecast({
        "success": True,
        "forecast": {"available": False},
        "candidates": [{"model_probability": 0.62}],
    })
    assert not collector.is_recordable_forecast({
        "success": True,
        "forecast": {"available": True},
        "candidates": [{"model_probability": None}],
    })
    assert not collector.is_recordable_forecast({
        "success": True,
        "forecast": {"available": True},
        "candidates": [{"model_probability": 1.0}],
    })


@pytest.mark.asyncio
async def test_collector_requires_persistent_postgres_before_fetching(monkeypatch):
    monkeypatch.setenv("THE_ODDS_API_KEY", "test-key")
    monkeypatch.delenv("PREDICTION_JOURNAL_DATABASE_URL", raising=False)

    async def should_not_run(*args, **kwargs):
        raise AssertionError("External data must not be fetched without persistent storage.")

    monkeypatch.setattr(collector, "fetch_open_matchday_scan", should_not_run)
    result = await collector.collect_daily_predictions()

    assert result["success"] is False
    assert result["stage"] == "configuration"
    assert "PREDICTION_JOURNAL_DATABASE_URL" in result["error"]


@pytest.mark.asyncio
async def test_daily_collector_reuses_one_odds_request_per_league_and_records_valid_forecasts(monkeypatch):
    monkeypatch.delenv("GITHUB_RUN_ID", raising=False)
    monkeypatch.setenv("THE_ODDS_API_KEY", "test-key")
    monkeypatch.setenv("PREDICTION_JOURNAL_DATABASE_URL", "postgresql://test/test")
    monkeypatch.setattr(collector, "LEAGUES", {39: ("ENG_1", "Premier League")})
    monkeypatch.setattr(collector, "_THE_ODDS_API_SPORTS_BY_LEAGUE_ID", {39: "soccer_epl"})

    fixture = {
        "fixture": {
            "id": "open-matchday:39:2026-12-09:Arsenal:Chelsea",
            "date": "2026-12-09T19:00:00",
            "league": {"id": 39, "name": "Premier League", "season": 2026},
            "teams": {"home": {"name": "Arsenal"}, "away": {"name": "Chelsea"}},
        }
    }
    odds_calls = []
    writes = []

    async def fake_fixtures(*args):
        return {"success": True, "fixtures": [fixture]}

    async def fake_odds(sport_key, **kwargs):
        odds_calls.append((sport_key, kwargs))
        return {"success": True, "data": [], "quota": {"last_cost": 2}}

    async def fake_prediction(entry, **kwargs):
        assert kwargs["odds_response"]["success"] is True
        return {
            "success": True,
            "fixture": entry["fixture"],
            "forecast": {"available": True},
            "candidates": [{"model_probability": 0.61, "fair_odds": 1.639, "status": "NO_BET"}],
            "model_validated": False,
        }

    def fake_record(reports, **kwargs):
        writes.append((reports, kwargs))
        return {"enabled": True, "recorded": len(reports)}

    monkeypatch.setattr(collector, "fetch_open_matchday_scan", fake_fixtures)
    monkeypatch.setattr(collector, "get_the_odds_api_soccer_odds", fake_odds)
    monkeypatch.setattr(collector, "predict_open_matchday_entry", fake_prediction)
    monkeypatch.setattr(collector, "record_scan_reports", fake_record)

    result = await collector.collect_daily_predictions(
        scan_date=__import__("datetime").date(2026, 12, 8),
        days_ahead=2,
        max_fixtures_per_league=5,
    )

    assert result["success"] is True
    assert result["status"] == "COLLECTION_RECORDED"
    assert result["forecasts_ready"] == 1
    assert result["provider_requests"] == 1
    assert result["provider_credits_reported"] == 2
    assert [call[0] for call in odds_calls] == ["soccer_epl"]
    assert len(writes) == 1
    assert writes[0][1]["idempotency_key"] == "daily:2026-12-08:2026-12-09"



def test_collection_idempotency_key_uses_stable_github_run_id(monkeypatch):
    from datetime import date

    monkeypatch.setenv("GITHUB_RUN_ID", "47992929939")
    key = collector._collection_idempotency_key(date(2026, 12, 8), date(2026, 12, 9))

    assert key == "daily:2026-12-08:2026-12-09:run:47992929939"


def test_collection_idempotency_key_keeps_local_date_window_fallback(monkeypatch):
    from datetime import date

    monkeypatch.delenv("GITHUB_RUN_ID", raising=False)
    key = collector._collection_idempotency_key(date(2026, 12, 8), date(2026, 12, 9))

    assert key == "daily:2026-12-08:2026-12-09"



@pytest.mark.asyncio
async def test_champions_league_uses_full_fixture_cap_and_real_form_path(monkeypatch):
    from datetime import date

    monkeypatch.delenv("GITHUB_RUN_ID", raising=False)
    monkeypatch.setenv("THE_ODDS_API_KEY", "test-key")
    monkeypatch.setenv("PREDICTION_JOURNAL_DATABASE_URL", "postgresql://test/test")
    monkeypatch.setattr(collector, "LEAGUES", {2: ("UEFA_1_champions-league", "UEFA Champions League")})
    monkeypatch.setattr(collector, "_THE_ODDS_API_SPORTS_BY_LEAGUE_ID", {2: "soccer_uefa_champs_league"})
    fixture = {
        "fixture": {
            "id": "open-matchday:2:2026-12-08:Barcelona:Man City",
            "date": "2026-12-08T21:00:00+01:00",
            "league": {"id": 2, "name": "UEFA Champions League", "season": 2026},
            "teams": {"home": {"name": "Barcelona"}, "away": {"name": "Man City"}},
        },
        "home_form": {"available": True, "matches_played": 5},
        "away_form": {"available": True, "matches_played": 5},
    }
    limits = []
    writes = []

    async def fake_fixtures(league_id, start, end, limit):
        limits.append((league_id, limit))
        return {"success": True, "fixtures": [fixture]}

    async def fake_odds(sport_key, **kwargs):
        assert sport_key == "soccer_uefa_champs_league"
        return {"success": True, "data": [], "quota": {"last_cost": 2}}

    async def fake_prediction(entry, **kwargs):
        assert entry["home_form"]["matches_played"] == 5
        assert entry["away_form"]["matches_played"] == 5
        return {
            "success": True,
            "fixture": entry["fixture"],
            "forecast": {"available": True},
            "candidates": [{"model_probability": 0.55, "fair_odds": 1.818, "status": "NO_BET"}],
            "model_validated": False,
        }

    def fake_record(reports, **kwargs):
        writes.extend(reports)
        return {"enabled": True, "recorded": len(reports)}

    monkeypatch.setattr(collector, "fetch_open_matchday_scan", fake_fixtures)
    monkeypatch.setattr(collector, "get_the_odds_api_soccer_odds", fake_odds)
    monkeypatch.setattr(collector, "predict_open_matchday_entry", fake_prediction)
    monkeypatch.setattr(collector, "record_scan_reports", fake_record)

    result = await collector.collect_daily_predictions(
        scan_date=date(2026, 12, 8), days_ahead=2, max_fixtures_per_league=5
    )

    assert limits == [(2, 20)]
    assert result["fixtures_seen"] == 1
    assert result["forecasts_ready"] == 1
    assert result["provider_requests"] == 1
    assert result["journal_recorded"] == 1
    assert writes[0]["data_source"] == "open-matchday"
    assert writes[0]["model_validated"] is False


@pytest.mark.asyncio
async def test_odds_provider_failure_is_reported_after_forecasts_are_journaled(monkeypatch):
    from datetime import date

    monkeypatch.delenv("GITHUB_RUN_ID", raising=False)
    monkeypatch.setenv("THE_ODDS_API_KEY", "test-key")
    monkeypatch.setenv("PREDICTION_JOURNAL_DATABASE_URL", "postgresql://test/test")
    monkeypatch.setattr(collector, "LEAGUES", {39: ("ENG_1", "Premier League")})
    monkeypatch.setattr(collector, "_THE_ODDS_API_SPORTS_BY_LEAGUE_ID", {39: "soccer_epl"})
    fixture = {
        "fixture": {
            "id": "open-matchday:39:2026-12-10:Arsenal:Chelsea",
            "date": "2026-12-10T19:00:00+00:00",
            "league": {"id": 39, "name": "Premier League", "season": 2026},
            "teams": {"home": {"name": "Arsenal"}, "away": {"name": "Chelsea"}},
        }
    }
    writes = []

    async def fake_fixtures(*args):
        return {"success": True, "fixtures": [fixture]}

    async def fake_odds(*args, **kwargs):
        return {
            "success": False,
            "error": "The Odds API rejected the configured key (HTTP 401).",
            "request_sent": True,
        }

    async def fake_prediction(entry, **kwargs):
        return {
            "success": True,
            "fixture": entry["fixture"],
            "forecast": {"available": True},
            "candidates": [{"model_probability": 0.58, "status": "INSUFFICIENT_DATA"}],
            "model_validated": False,
        }

    def fake_record(reports, **kwargs):
        writes.extend(reports)
        return {"enabled": True, "recorded": len(reports)}

    monkeypatch.setattr(collector, "fetch_open_matchday_scan", fake_fixtures)
    monkeypatch.setattr(collector, "get_the_odds_api_soccer_odds", fake_odds)
    monkeypatch.setattr(collector, "predict_open_matchday_entry", fake_prediction)
    monkeypatch.setattr(collector, "record_scan_reports", fake_record)

    result = await collector.collect_daily_predictions(
        scan_date=date(2026, 12, 10), days_ahead=1, max_fixtures_per_league=5
    )

    assert result["success"] is False
    assert result["status"] == "COLLECTION_RECORDED_WITH_PROVIDER_ERRORS"
    assert result["provider_errors"] == 1
    assert result["journal_recorded"] == 1
    assert len(writes) == 1
    assert result["leagues"][0]["odds_provider_status"] == "UNAVAILABLE"
    assert "HTTP 401" in result["leagues"][0]["odds_provider_error"]
