from __future__ import annotations

import pytest

import tools.odds_diagnostics as diagnostics


FIXTURE = {
    "id": 987654,
    "date": "2026-12-08T20:00:00Z",
    "league": {"id": 39, "name": "Premier League"},
    "teams": {
        "home": {"name": "Arsenal"},
        "away": {"name": "Chelsea"},
    },
}


def _event():
    return {
        "id": "event-1",
        "sport_key": "soccer_epl",
        "commence_time": "2026-12-08T20:00:00Z",
        "home_team": "Arsenal",
        "away_team": "Chelsea",
        "bookmakers": [
            {
                "key": f"book_{i}",
                "title": f"Book {i}",
                "markets": [{
                    "key": "h2h",
                    "outcomes": [
                        {"name": "Arsenal", "price": price},
                        {"name": "Chelsea", "price": 3.2},
                        {"name": "Draw", "price": 3.4},
                    ],
                }],
            }
            for i, price in enumerate((2.10, 2.15, 2.20, 2.80), start=1)
        ],
    }


@pytest.mark.asyncio
async def test_inspector_returns_live_quote_quality_without_journal_write(monkeypatch):
    async def fake_api_request(endpoint, params):
        assert endpoint == "/fixtures"
        assert params == {"id": 987654}
        return {"success": True, "data": [FIXTURE]}

    async def fake_odds(sport_key, *, regions, markets, bookmakers=None):
        assert sport_key == "soccer_epl"
        assert regions == "eu"
        assert markets == "h2h,totals"
        return {
            "success": True,
            "source": "The Odds API",
            "retrieved_at": "2026-12-08T19:00:00Z",
            "quota": {"remaining": 400, "used": 100, "last_cost": 2},
            "data": [_event()],
        }

    monkeypatch.setattr(diagnostics, "api_request", fake_api_request)
    monkeypatch.setattr(diagnostics, "get_the_odds_api_soccer_odds", fake_odds)

    result = await diagnostics.inspect_fixture_odds_quality(987654)

    assert result["success"] is True
    assert result["source"] == "The Odds API"
    assert result["odds_available"] is True
    home = next(row for row in result["available_odds"] if row["selection_key"] == "home_win")
    assert home["odds"] == 2.80
    assert home["quote_quality"] == "POTENTIAL_OUTLIER"
    assert home["comparison_bookmakers"] == 4
    assert home["median_market_odds"] == pytest.approx(2.175)
    assert result["journal_recorded"] is False
    assert result["journal_write_performed"] is False
    assert result["journal_write_status"]["skipped"] is True


@pytest.mark.asyncio
async def test_inspector_reports_fixture_lookup_failure_without_journal_write(monkeypatch):
    async def fake_api_request(endpoint, params):
        return {"success": True, "data": []}

    monkeypatch.setattr(diagnostics, "api_request", fake_api_request)

    result = await diagnostics.inspect_fixture_odds_quality(987654)

    assert result["success"] is False
    assert result["stage"] == "fixture_lookup"
    assert result["journal_recorded"] is False
    assert result["journal_write_performed"] is False
