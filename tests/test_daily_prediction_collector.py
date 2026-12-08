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
