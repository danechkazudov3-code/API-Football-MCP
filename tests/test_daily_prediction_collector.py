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
        return {"success": True, "quota": {"last_cost": 2}}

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
    assert len(odds_calls) == 1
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
