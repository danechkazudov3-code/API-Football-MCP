"""Unit tests for the read-only SStats Pari feed tools."""

from unittest.mock import AsyncMock

import httpx
import pytest

import tools.pari_provider as pari


@pytest.mark.asyncio
async def test_pari_discovery_tools_call_documented_read_only_endpoints(monkeypatch):
    request = AsyncMock(return_value={"success": True, "data": []})
    monkeypatch.setattr(pari, "_get", request)

    await pari.get_pari_countries()
    request.assert_awaited_once_with("/pari/countries")

    request.reset_mock()
    await pari.get_pari_leagues(country_id=77, limit=25, offset=10)
    request.assert_awaited_once_with(
        "/pari/leagues", {"countryId": 77, "limit": 25, "offset": 10}
    )

    request.reset_mock()
    await pari.get_pari_league(12)
    request.assert_awaited_once_with("/pari/league/12")

    request.reset_mock()
    await pari.get_pari_teams(country_id=77, limit=25, offset=10)
    request.assert_awaited_once_with(
        "/pari/teams", {"countryId": 77, "limit": 25, "offset": 10}
    )

    request.reset_mock()
    await pari.get_pari_matches(
        league_id=12, live=True, include_odds=True, limit=20, offset=5
    )
    request.assert_awaited_once_with(
        "/pari/matches",
        {
            "leagueId": 12,
            "live": "true",
            "includeOdds": "true",
            "limit": 20,
            "offset": 5,
        },
    )

    request.reset_mock()
    await pari.get_pari_match(123456)
    request.assert_awaited_once_with("/pari/match/123456")

    request.reset_mock()
    await pari.get_pari_match_events(123456)
    request.assert_awaited_once_with("/pari/events/123456")

    request.reset_mock()
    await pari.get_pari_event_types()
    request.assert_awaited_once_with("/pari/events/types")

    request.reset_mock()
    await pari.get_pari_odds_history(123456, odds_type="1x2")
    request.assert_awaited_once_with(
        "/pari/odds/history/123456", {"oddsType": "1x2"}
    )

    request.reset_mock()
    await pari.get_pari_market_types()
    request.assert_awaited_once_with("/pari/odds/market-types")


@pytest.mark.asyncio
async def test_pari_tools_validate_ids_and_pagination():
    assert (await pari.get_pari_leagues(limit=0))["success"] is False
    assert (await pari.get_pari_leagues(offset=-1))["success"] is False
    assert (await pari.get_pari_league(0))["success"] is False
    assert (await pari.get_pari_teams(limit=0))["success"] is False
    assert (await pari.get_pari_teams(offset=-1))["success"] is False
    assert (await pari.get_pari_matches(league_id=0))["success"] is False
    assert (await pari.get_pari_matches(league_id=1, limit=101))["success"] is False
    assert (await pari.get_pari_match(0))["success"] is False
    assert (await pari.get_pari_match_events(0))["success"] is False
    assert (await pari.get_pari_odds_history(0))["success"] is False
    assert (await pari.get_pari_odds_history(1, odds_type=" "))["success"] is False
    assert (await pari.get_pari_odds_history(1, odds_type="x" * 81))["success"] is False


@pytest.mark.asyncio
async def test_pari_request_uses_optional_key_but_never_returns_it(monkeypatch):
    seen = {}

    class FakeResponse:
        status_code = 200

        def json(self):
            return {"status": "ok", "data": [{"id": 1}]}

    class FakeClient:
        def __init__(self, **kwargs):
            seen["base_url"] = kwargs["base_url"]

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return None

        async def get(self, path, params):
            seen["path"] = path
            seen["params"] = dict(params)
            return FakeResponse()

    monkeypatch.setenv("SSTATS_API_KEY", "secret-test-token")
    monkeypatch.setattr(pari.httpx, "AsyncClient", FakeClient)

    result = await pari._get("/pari/countries")
    assert result["success"] is True
    assert result["data"] == {"status": "ok", "data": [{"id": 1}]}
    assert seen["base_url"] == "https://api.sstats.net"
    assert seen["path"] == "/pari/countries"
    assert seen["params"]["apikey"] == "secret-test-token"
    assert "secret-test-token" not in repr(result)


@pytest.mark.asyncio
async def test_pari_request_sanitizes_http_and_json_errors(monkeypatch):
    class FakeResponse:
        status_code = 429

    class FakeClient:
        def __init__(self, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return None

        async def get(self, path, params):
            return FakeResponse()

    monkeypatch.delenv("SSTATS_API_KEY", raising=False)
    monkeypatch.setattr(pari.httpx, "AsyncClient", FakeClient)
    result = await pari._get("/pari/countries")
    assert result["success"] is False
    assert "rate limit" in result["error"].lower()


@pytest.mark.asyncio
async def test_pari_payload_redacts_echoed_credentials_and_error_messages(monkeypatch):
    api_key = "secret-test-token"

    class FakeResponse:
        status_code = 200

        def json(self):
            return {
                "status": "error",
                "message": f"Invalid key {api_key}",
                "requestQuery": {"apikey": api_key},
                "data": {"apiKey": api_key, "safe": "visible"},
            }

    class FakeClient:
        def __init__(self, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return None

        async def get(self, path, params):
            return FakeResponse()

    monkeypatch.setenv("SSTATS_API_KEY", api_key)
    monkeypatch.setattr(pari.httpx, "AsyncClient", FakeClient)

    result = await pari._get("/pari/countries")
    rendered = repr(result)
    assert result["success"] is False
    assert api_key not in rendered
    assert result["data"]["requestQuery"]["apikey"] == "[REDACTED]"
    assert result["data"]["data"]["apiKey"] == "[REDACTED]"
    assert api_key not in result["error"]
    assert result["data"]["data"]["safe"] == "visible"



def test_pari_outcome_normalization_joins_only_exact_ids_and_rejects_bad_prices():
    descriptors = pari._outcome_descriptor_index({
        "data": {
            "101": {"market": "Match result", "period": "Full time"},
            "102": {"market": "Match result", "period": "Full time"},
            "103": {"outcomeId": 103, "market": "Totals", "line": 2.5},
        }
    })
    outcomes = pari._extract_pari_outcomes({
        "data": [
            {"outcomeId": 101, "value": "1.85"},
            {"outcomeId": 102, "value": 3.4},
            {"outcomeId": 103, "value": "nan"},
            {"outcomeId": 104, "value": 1.0},
            {"outcomeId": 105, "value": "not-a-price"},
        ]
    })

    assert len(outcomes) == 2
    assert descriptors["101"]["market"] == "Match result"
    assert descriptors["103"]["market"] == "Totals"
    assert outcomes[0] == {"outcome_id": "101", "odds": 1.85}
    assert outcomes[1] == {"outcome_id": "102", "odds": 3.4}


@pytest.mark.asyncio
async def test_pari_match_market_map_attaches_descriptors_without_inference(monkeypatch):
    async def fake_get(path, params=None):
        if path == "/pari/match/777":
            return {
                "success": True,
                "retrieved_at": "2026-12-04T10:00:00+00:00",
                "data": {"odds": [
                    {"outcomeId": 1, "value": "1.9"},
                    {"outcomeId": 2, "value": "3.2"},
                    {"outcomeId": 999, "value": "2.1"},
                ]},
            }
        if path == "/pari/odds/market-types":
            return {
                "success": True,
                "retrieved_at": "2026-12-04T10:00:01+00:00",
                "data": {"1": {"market": "Match result", "selection": "Home"}},
            }
        raise AssertionError(f"Unexpected endpoint: {path}")

    monkeypatch.setattr(pari, "_get", fake_get)
    result = await pari.get_pari_match_market_map(777)

    assert result["success"] is True
    assert result["data"]["matched_outcome_count"] == 1
    assert result["data"]["outcomes"][0]["market_descriptor"]["selection"] == "Home"
    assert result["data"]["outcomes"][1]["market_descriptor"] is None
    assert result["data"]["unmatched_outcome_ids"] == ["2", "999"]
    assert result["data"]["normalization_status"] == "PARTIAL_OR_UNVERIFIED"
    assert "No-vig probabilities and EV are not calculated." in result["data"]["limitations"]


@pytest.mark.asyncio
async def test_pari_match_market_map_fails_closed_when_dictionary_unavailable(monkeypatch):
    async def fake_get(path, params=None):
        if path == "/pari/match/777":
            return {"success": True, "data": {"odds": []}}
        return {"success": False, "error": "temporarily unavailable"}

    monkeypatch.setattr(pari, "_get", fake_get)
    result = await pari.get_pari_match_market_map(777)

    assert result["success"] is False
    assert "market dictionary" in result["error"].lower()


@pytest.mark.asyncio
async def test_live_sstats_schema_maps_current_odds_ids_to_nested_market_outcomes(monkeypatch):
    async def fake_get(path, params=None):
        if path == "/pari/match/70395471":
            return {
                "success": True,
                "retrieved_at": "2026-11-30T09:06:24+00:00",
                "data": {
                    "matchInfo": {
                        "eventId": 70395471,
                        "status": "NotStarted",
                        "homeTeam": {"name": "Espanyol"},
                        "awayTeam": {"name": "Celta"},
                    },
                    "currentOdds": [
                        {"id": 8250, "name": "Full Time. 1X2: 1", "value": 2.65},
                        {"id": 8253, "name": "Full Time. 1X2: 2", "value": 2.70},
                        {"id": 8256, "name": "Full Time. 1X2: X", "value": 3.30},
                        {"id": 292, "name": "Full Time. Total: Under 2.5", "value": 1.91},
                        {"id": 999999, "name": "Unknown outcome", "value": 2.0},
                        {"id": 998, "name": "Invalid", "value": "nan"},
                    ],
                },
            }
        if path == "/pari/odds/market-types":
            return {
                "success": True,
                "data": [
                    {
                        "id": 1,
                        "name": "1X2",
                        "description": "1X2",
                        "hasParameter": False,
                        "outcomes": [
                            {"id": 8250, "name": "1", "period": "FullTime", "parameter": None},
                            {"id": 8253, "name": "2", "period": "FullTime", "parameter": None},
                            {"id": 8256, "name": "X", "period": "FullTime", "parameter": None},
                        ],
                    },
                    {
                        "id": 3,
                        "name": "Total",
                        "description": "Goals Total",
                        "hasParameter": True,
                        "outcomes": [
                            {"id": 292, "name": "Under", "period": "FullTime", "parameter": 2.5},
                        ],
                    },
                ],
            }
        raise AssertionError(f"Unexpected endpoint: {path}")

    monkeypatch.setattr(pari, "_get", fake_get)
    result = await pari.get_pari_match_market_map(70395471)

    assert result["success"] is True
    assert result["data"]["normalization_status"] == "PARTIAL_OR_UNVERIFIED"
    assert result["data"]["matched_outcome_count"] == 4
    by_id = {row["outcome_id"]: row for row in result["data"]["outcomes"]}
    assert by_id["8250"]["market_descriptor"]["market"] == "1X2"
    assert by_id["8250"]["market_descriptor"]["name"] == "1"
    assert by_id["8253"]["market_descriptor"]["period"] == "FullTime"
    assert by_id["292"]["market_descriptor"]["market"] == "Total"
    assert by_id["292"]["market_descriptor"]["parameter"] == 2.5
    assert by_id["999999"]["market_descriptor"] is None
    assert "999999" in result["data"]["unmatched_outcome_ids"]
    assert "998" not in by_id


@pytest.mark.asyncio
async def test_pari_match_market_map_does_not_mislabel_event_last_update_as_quote_freshness(monkeypatch):
    async def fake_get(path, params=None):
        if path == "/pari/match/777":
            return {
                "success": True,
                "retrieved_at": "2026-12-04T14:00:00+00:00",
                "data": {"matchInfo": {"lastUpdate": "2026-12-04T09:00:00+00:00"}, "currentOdds": []},
            }
        if path == "/pari/odds/market-types":
            return {"success": True, "retrieved_at": "2026-12-04T14:00:01+00:00", "data": []}
        raise AssertionError(f"Unexpected endpoint: {path}")

    monkeypatch.setattr(pari, "_get", fake_get)
    result = await pari.get_pari_match_market_map(777)
    assert result["data"]["event_last_update"] == "2026-12-04T09:00:00+00:00"
    assert result["data"]["quotes_observed_at"] == "2026-12-04T14:00:00+00:00"
    assert result["data"]["quote_timestamp_status"] == "UNVERIFIED"
    assert any("event-level metadata" in item for item in result["data"]["limitations"])


def test_pari_market_completeness_requires_all_outcomes_for_same_market():
    descriptors = pari._outcome_descriptor_index({
        "data": [
            {
                "id": 1,
                "name": "1X2",
                "outcomes": [
                    {"id": 8250, "name": "1", "period": "FullTime", "parameter": None},
                    {"id": 8253, "name": "2", "period": "FullTime", "parameter": None},
                    {"id": 8256, "name": "X", "period": "FullTime", "parameter": None},
                ],
            },
            {
                "id": 3,
                "name": "Total",
                "outcomes": [
                    {"id": 217, "name": "Over", "period": "FullTime", "parameter": 2.5},
                    {"id": 292, "name": "Under", "period": "FullTime", "parameter": 2.5},
                ],
            },
        ]
    })
    partial = pari._market_completeness(
        descriptors,
        [{"outcome_id": "8250"}, {"outcome_id": "8253"}, {"outcome_id": "292"}],
    )
    complete = pari._market_completeness(
        descriptors,
        [{"outcome_id": "8250"}, {"outcome_id": "8253"}, {"outcome_id": "8256"},
         {"outcome_id": "217"}, {"outcome_id": "292"}],
    )

    assert partial["one_x_two_full_time"]["complete"] is False
    assert partial["one_x_two_full_time"]["missing_outcome_ids"] == ["8256"]
    assert partial["totals_full_time"][0]["complete"] is False
    assert partial["totals_full_time"][0]["quoted_sides"] == ["under"]
    assert complete["one_x_two_full_time"]["complete"] is True
    assert complete["totals_full_time"][0]["complete"] is True
