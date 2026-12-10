import pytest

from tools.backtesting import backtest_league


@pytest.mark.asyncio
async def test_backtest_is_disabled_without_approved_historical_results(mock_api):
    result = await backtest_league(
        league_id=39,
        season=2026,
        from_date="2026-08-01",
        to_date="2026-12-01",
    )
    assert result["success"] is False
    assert result["status"] == "SOURCE_NOT_APPROVED"
    assert result["historical_results_source"] == "UNAVAILABLE"
    mock_api.assert_not_called()
