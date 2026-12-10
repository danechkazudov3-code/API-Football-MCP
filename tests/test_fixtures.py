"""Tests that legacy API-Football fixture tools fail closed without network calls."""
import pytest

from tools.fixtures import (
    get_fixtures, get_rounds, get_head_to_head, get_fixture_statistics,
    get_fixture_events, get_fixture_lineups, get_fixture_player_stats,
)


@pytest.mark.asyncio
@pytest.mark.parametrize("call", [
    lambda: get_fixtures(date="2026-12-12"),
    lambda: get_rounds(league=39, season=2026),
    lambda: get_head_to_head(h2h="33-34"),
    lambda: get_fixture_statistics(fixture=1035050),
    lambda: get_fixture_events(fixture=1035050),
    lambda: get_fixture_lineups(fixture=1035050),
    lambda: get_fixture_player_stats(fixture=1035050),
])
async def test_legacy_fixture_tools_are_disabled(call, mock_api):
    result = await call()
    assert result["success"] is False
    assert result["status"] == "SOURCE_NOT_APPROVED"
    assert result["replacement_tools"]
    mock_api.assert_not_called()
