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
    assert (await pari.get_pari_matches(league_id=0))["success"] is False
    assert (await pari.get_pari_matches(league_id=1, limit=101))["success"] is False
    assert (await pari.get_pari_match(0))["success"] is False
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
