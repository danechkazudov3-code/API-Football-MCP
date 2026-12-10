from __future__ import annotations

import pytest

from tools import startup_diagnostics


@pytest.mark.asyncio
async def test_startup_diagnostics_uses_only_free_catalogue_and_reports_provider_status(monkeypatch):
    async def fake_catalogue():
        return {
            "success": True,
            "request_sent": True,
            "results": 2,
            "data": [{"key": "soccer_epl"}, {"key": "soccer_uefa_champs_league"}],
            "quota": {"remaining": 489, "used": 11, "last_cost": 0},
        }

    async def fake_journal_test():
        return {"success": True, "enabled": False}

    async def forbidden_paid_smoke_test(*_args, **_kwargs):
        raise AssertionError("Startup diagnostics must not make credit-consuming odds calls.")

    from tools import the_odds_api_provider, prediction_journal_test

    monkeypatch.delenv("SPORTRADAR_API_KEY", raising=False)
    monkeypatch.setattr(
        the_odds_api_provider, "get_the_odds_api_soccer_sports", fake_catalogue
    )
    monkeypatch.setattr(
        the_odds_api_provider, "run_startup_smoke_test", forbidden_paid_smoke_test
    )
    monkeypatch.setattr(
        prediction_journal_test, "run_prediction_journal_storage_test", fake_journal_test
    )

    result = await startup_diagnostics.run_startup_diagnostics()

    assert result["the_odds_api"]["stage"] == "free_sports_catalogue"
    assert result["the_odds_api"]["quota"]["remaining"] == 489
    assert result["sportradar"]["status"] == "NOT_CONFIGURED"
    assert result["sportradar"]["network_probe"] is False
    assert result["statz_xg"]["source"] == "StatZ"
    assert result["statz_xg"]["status"] == "UNAVAILABLE"
    assert result["statz_xg"]["raw_observations_verified"] is False
    assert result["journal_storage"]["success"] is True
    assert "pitchapi_xg" not in result
