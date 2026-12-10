from __future__ import annotations

import pytest

from tools import startup_diagnostics


@pytest.mark.asyncio
async def test_startup_diagnostics_reports_statz_unavailable_without_pitchapi(monkeypatch):
    async def fake_odds_smoke_test(*, include_events):
        assert include_events is True
        return {"success": False, "stage": "not_configured"}

    async def fake_journal_test():
        return {"success": True, "enabled": False}

    from tools import the_odds_api_provider, prediction_journal_test

    monkeypatch.setattr(
        the_odds_api_provider, "run_startup_smoke_test", fake_odds_smoke_test
    )
    monkeypatch.setattr(
        prediction_journal_test, "run_prediction_journal_storage_test", fake_journal_test
    )

    result = await startup_diagnostics.run_startup_diagnostics()

    assert result["statz_xg"]["source"] == "StatZ"
    assert result["statz_xg"]["status"] == "UNAVAILABLE"
    assert result["statz_xg"]["raw_observations_verified"] is False
    assert "pitchapi_xg" not in result
