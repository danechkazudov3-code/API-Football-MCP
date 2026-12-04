"""Tests for odds tools."""

import pytest
from tests.conftest import mock_httpx_response

import sys
sys.argv = ["test"]
from server import mcp, register_tools
register_tools()

from tools.odds import get_odds, get_live_odds, get_odds_mapping, get_bookmakers, get_bet_types


@pytest.mark.asyncio
async def test_get_odds_with_bet_filter(mock_api):
    mock_api.return_value = mock_httpx_response(data=[
        {
            "fixture": {"id": 1001, "date": "2025-01-01T20:00:00+00:00"},
            "league": {"id": 39, "name": "Premier League"},
            "update": "2025-01-01T18:00:00+00:00",
            "bookmakers": [
                {
                    "id": 8,
                    "name": "Bet365",
                    "bets": [
                        {
                            "id": 1,
                            "name": "Match Winner",
                            "values": [
                                {"value": "Home", "odd": "1.50"},
                                {"value": "Draw", "odd": "3.80"},
                                {"value": "Away", "odd": "6.00"},
                            ],
                        }
                    ],
                }
            ],
        },
    ])
    result = await get_odds(fixture=1001, bet=1)
    assert result["success"] is True
    assert result["data"][0]["fixture_id"] == 1001
    assert result["data"][0]["odds"][0]["bet_name"] == "Match Winner"
    assert result["data"][0]["odds"][0]["bookmakers"][0]["name"] == "Bet365"
    # No bookmaker filter means API-Football returns all available providers.
    assert "bookmaker" not in mock_api.await_args.kwargs["params"]


@pytest.mark.asyncio
async def test_get_odds_can_explicitly_filter_bookmaker(mock_api):
    mock_api.return_value = mock_httpx_response(data=[])
    await get_odds(fixture=1001, bookmaker=8, bet=5)
    assert mock_api.await_args.kwargs["params"]["bookmaker"] == 8


@pytest.mark.asyncio
async def test_get_odds_without_bet_returns_summary(mock_api):
    """Without bet filter, returns a summary of available bet types."""
    mock_api.return_value = mock_httpx_response(data=[
        {
            "fixture": {"id": 1001, "date": "2025-01-01T20:00:00+00:00"},
            "league": {"id": 39, "name": "Premier League"},
            "update": "2025-01-01T18:00:00+00:00",
            "bookmakers": [
                {
                    "id": 8,
                    "name": "Bet365",
                    "bets": [
                        {"id": 1, "name": "Match Winner", "values": [{"value": "Home", "odd": "1.50"}]},
                        {"id": 5, "name": "Goals Over/Under", "values": [{"value": "Over 2.5", "odd": "1.80"}]},
                        {"id": 8, "name": "Both Teams Score", "values": [{"value": "Yes", "odd": "1.70"}]},
                    ],
                }
            ],
        },
    ])
    result = await get_odds(fixture=1001)
    assert result["success"] is True
    bets = result["data"][0]["available_bets"]
    assert len(bets) == 3
    assert bets[0] == {"id": 1, "name": "Match Winner"}
    assert "hint" in result["data"][0]


@pytest.mark.asyncio
async def test_get_odds_simplifies_response(mock_api):
    """Verify the simplifier groups odds by bet type for the requested bet."""
    mock_api.return_value = mock_httpx_response(data=[
        {
            "fixture": {"id": 1001, "date": "2025-01-01T20:00:00+00:00"},
            "league": {"id": 39, "name": "Premier League"},
            "update": "2025-01-01T18:00:00+00:00",
            "bookmakers": [
                {
                    "id": 8, "name": "Bet365",
                    "bets": [
                        {"id": 1, "name": "Match Winner", "values": [{"value": "Home", "odd": "1.50"}]},
                    ],
                },
            ],
        },
    ])
    result = await get_odds(fixture=1001, bet=1)
    assert result["success"] is True
    odds = result["data"][0]["odds"]
    assert len(odds) == 1
    assert odds[0]["bet_id"] == 1
    assert odds[0]["bet_name"] == "Match Winner"


@pytest.mark.asyncio
async def test_get_odds_requires_filter():
    result = await get_odds()
    assert result["success"] is False
    assert "required" in result["error"].lower()


@pytest.mark.asyncio
async def test_get_live_odds_preserves_all_bookmakers(mock_api):
    mock_api.return_value = mock_httpx_response(data=[{
        "fixture": {"id": 1001, "status": {"long": "Second Half", "elapsed": 67}},
        "league": {"id": 39, "name": "Premier League"},
        "bookmakers": [
            {"id": 8, "name": "Book A", "bets": [
                {"id": 1, "name": "Match Winner", "values": [{"value": "Home", "odd": "1.85"}]}
            ]},
            {"id": 9, "name": "Book B", "bets": [
                {"id": 1, "name": "Match Winner", "values": [{"value": "Home", "odd": "1.92"}]}
            ]},
        ],
    }])
    result = await get_live_odds(fixture=1001)
    assert result["success"] is True
    odds = result["data"][0]["odds"]
    assert len(odds) == 2
    assert {item["bookmaker"] for item in odds} == {"Book A", "Book B"}
    assert odds[1]["bookmaker_id"] == 9


@pytest.mark.asyncio
async def test_get_odds_mapping(mock_api):
    mock_api.return_value = mock_httpx_response(data=[{"fixture": {"id": 1}}])
    result = await get_odds_mapping(page=1)
    assert result["success"] is True


@pytest.mark.asyncio
async def test_get_bookmakers(mock_api):
    mock_api.return_value = mock_httpx_response(data=[
        {"id": 8, "name": "Bet365"},
    ])
    result = await get_bookmakers()
    assert result["success"] is True


@pytest.mark.asyncio
async def test_get_bet_types(mock_api):
    mock_api.return_value = mock_httpx_response(data=[
        {"id": 1, "name": "Match Winner"},
    ])
    result = await get_bet_types()
    assert result["success"] is True
