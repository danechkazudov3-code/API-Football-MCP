import pytest

from tools.live_recommendation import predict_live_match_bet


@pytest.mark.asyncio
async def test_live_prediction_is_disabled_without_approved_live_sources(mock_api):
    result = await predict_live_match_bet(123456)
    assert result["success"] is False
    assert result["mode"] == "LIVE"
    assert result["status"] == "SOURCE_NOT_APPROVED"
    assert result["live_data_source"] == "UNAVAILABLE"
    mock_api.assert_not_called()
