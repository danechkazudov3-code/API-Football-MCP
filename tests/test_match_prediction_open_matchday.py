"""Tests for explicitly labelled Open-Matchday temporary fallback."""
import pytest

from tools import match_prediction


def _entry():
    return {
        "source": "Open-Matchday",
        "fixture": {
            "id": "open-matchday:39:101",
            "date": "2026-12-06T18:00:00+01:00",
            "league": {"id": 39, "name": "Premier League"},
            "teams": {"home": {"name": "Home FC"}, "away": {"name": "Away FC"}},
        },
    }


@pytest.mark.asyncio
async def test_name_prediction_labels_open_matchday_temporary_fallback(monkeypatch):
    async def fake_source(league_id, start_date, end_date, max_fixtures):
        assert league_id is None
        assert start_date == "2026-12-06"
        assert end_date == "2026-12-06"
        assert max_fixtures == 100
        return {
            "success": True,
            "source": "open-matchday",
            "fallback_reason": "SPORTRADAR_API_KEY_NOT_CONFIGURED",
            "fixtures": [_entry()],
        }

    async def fake_format(source_result, start, end, timezone_name):
        assert source_result["fixtures"] == [_entry()]
        return {
            "all_matches": [{
                "success": True, "status": "INSUFFICIENT_DATA",
                "odds_available": False, "odds_source": None,
            }],
            "data_source": "open-matchday",
            "fallback_reason": "SPORTRADAR_API_KEY_NOT_CONFIGURED",
            "journal": {"enabled": False, "recorded": 0},
            "odds_provider_usage": {"quota_remaining": 0},
            "warning": "Temporary fallback.",
        }

    monkeypatch.setattr(match_prediction, "fetch_open_matchday_scan", fake_source)
    monkeypatch.setattr("tools.scanner._format_source_result", fake_format)
    result = await match_prediction.predict_match_by_names("Home FC", "Away FC", "2026-12-06")

    assert result["success"] is True
    assert result["data_source"] == "open-matchday"
    assert result["fallback_reason"] == "SPORTRADAR_API_KEY_NOT_CONFIGURED"
    assert result["match_resolution"]["source"] == "Open-Matchday"
    assert result["prediction"]["odds_available"] is False
