import pytest

from tools import the_odds_api_provider as odds_api


@pytest.fixture(autouse=True)
def reset_quota_cache(monkeypatch):
    monkeypatch.setattr(odds_api, "_LAST_KNOWN_QUOTA_REMAINING", None)
    monkeypatch.setattr(odds_api, "_LAST_QUOTA_REFRESHED_AT", None)
    monkeypatch.setattr(odds_api, "_LAST_KNOWN_QUOTA_USED", None)
    monkeypatch.setattr(odds_api, "_LAST_KNOWN_QUOTA_LAST_COST", None)


@pytest.mark.asyncio
async def test_missing_api_key_fails_closed(monkeypatch):
    monkeypatch.delenv("THE_ODDS_API_KEY", raising=False)
    result = await odds_api.get_the_odds_api_soccer_sports()
    assert result["success"] is False
    assert "THE_ODDS_API_KEY" in result["error"]


@pytest.mark.asyncio
async def test_soccer_catalogue_filters_non_soccer_and_keeps_quota(monkeypatch):
    monkeypatch.setenv("THE_ODDS_API_KEY", "secret-test-key")

    async def fake_get(path, params=None):
        assert path == "/sports"
        assert params == {}
        return {
            "success": True,
            "source": odds_api.SOURCE,
            "retrieved_at": "2026-12-04T12:00:00+00:00",
            "quota": {"remaining": None, "used": None, "last_cost": None},
            "data": [
                {"key": "soccer_epl", "group": "Soccer", "title": "EPL"},
                {"key": "basketball_nba", "group": "Basketball", "title": "NBA"},
            ],
        }

    monkeypatch.setattr(odds_api, "_get", fake_get)
    result = await odds_api.get_the_odds_api_soccer_sports()
    assert result["success"] is True
    assert result["results"] == 1
    assert result["data"] == [{"key": "soccer_epl", "group": "Soccer", "title": "EPL"}]
    assert result["quota"]["remaining"] is None


@pytest.mark.asyncio
async def test_odds_request_uses_header_key_and_tracks_quota(monkeypatch):
    monkeypatch.setenv("THE_ODDS_API_KEY", "secret-test-key")
    seen = {}

    class FakeResponse:
        status_code = 200
        headers = {
            "x-requests-remaining": "498",
            "x-requests-used": "2",
            "x-requests-last": "2",
        }

        def json(self):
            return [{
                "id": "event-1",
                "sport_key": "soccer_epl",
                "home_team": "Arsenal",
                "away_team": "Chelsea",
                "commence_time": "2026-12-06T16:30:00Z",
                "bookmakers": [{
                    "key": "pinnacle",
                    "title": "Pinnacle",
                    "last_update": "2026-12-04T11:58:00Z",
                    "markets": [{
                        "key": "h2h",
                        "outcomes": [
                            {"name": "Arsenal", "price": 2.1},
                            {"name": "Chelsea", "price": 3.4},
                            {"name": "Draw", "price": 3.5},
                        ],
                    }],
                }],
            }]

    class FakeClient:
        def __init__(self, **kwargs):
            seen["base_url"] = kwargs["base_url"]
            seen["headers"] = kwargs["headers"]

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return None

        async def get(self, path, params=None):
            seen["path"] = path
            seen["params"] = params
            return FakeResponse()

    monkeypatch.setattr(odds_api.httpx, "AsyncClient", FakeClient)
    result = await odds_api.get_the_odds_api_soccer_odds("soccer_epl")

    assert result["success"] is True
    assert result["data"][0]["bookmakers"][0]["markets"][0]["outcomes"][2]["price"] == 3.5
    assert result["quota"] == {"remaining": 498, "used": 2, "last_cost": 2}
    assert seen["base_url"] == odds_api.BASE_URL
    assert seen["headers"]["x-api-key"] == "secret-test-key"
    assert "secret-test-key" not in repr(result)
    assert seen["path"] == "/sports/soccer_epl/odds"
    assert seen["params"]["regions"] == "eu"
    assert seen["params"]["markets"] == "h2h,totals"
    assert seen["params"]["oddsFormat"] == "decimal"


@pytest.mark.asyncio
async def test_invalid_market_is_rejected_before_network_call(monkeypatch):
    async def fail_if_called(*args, **kwargs):
        raise AssertionError("network call must not happen")

    monkeypatch.setattr(odds_api, "_get", fail_if_called)
    result = await odds_api.get_the_odds_api_soccer_odds(
        "soccer_epl", markets="h2h,correct_score"
    )
    assert result["success"] is False
    assert "markets must be" in result["error"]


@pytest.mark.asyncio
async def test_rate_limit_error_is_sanitized_and_quota_is_returned(monkeypatch):
    monkeypatch.setenv("THE_ODDS_API_KEY", "secret-test-key")

    class FakeResponse:
        def __init__(self, status_code, headers):
            self.status_code = status_code
            self.headers = headers

    class FakeClient:
        def __init__(self, **kwargs):
            self.calls = []

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return None

        async def get(self, path, params=None):
            if path == "/sports":
                return FakeResponse(200, {
                    "x-requests-remaining": "500",
                    "x-requests-used": "0",
                    "x-requests-last": "0",
                })
            return FakeResponse(429, {
                "x-requests-remaining": "0",
                "x-requests-used": "500",
                "x-requests-last": "2",
            })

    monkeypatch.setattr(odds_api.httpx, "AsyncClient", FakeClient)
    result = await odds_api._get("/sports/soccer_epl/odds")
    assert result["success"] is False
    assert "quota or rate limit" in result["error"]
    assert result["quota"]["remaining"] == 0
    assert "secret-test-key" not in repr(result)


@pytest.mark.asyncio
async def test_startup_smoke_test_checks_h2h_and_totals_with_two_credits(monkeypatch):
    calls = []

    async def fake_get(path, params=None):
        calls.append((path, params))
        if path == "/sports":
            return {
                "success": True,
                "data": [
                    {"key": "soccer_epl", "group": "Soccer", "active": True},
                    {"key": "basketball_nba", "group": "Basketball", "active": True},
                ],
                "quota": {"remaining": None, "used": None, "last_cost": None},
            }
        return {
            "success": True,
            "data": [{
                "id": "event-1",
                "home_team": "Arsenal",
                "away_team": "Chelsea",
                "bookmakers": [{
                    "key": "test_book",
                    "markets": [
                        {"key": "h2h", "outcomes": [
                            {"name": "Arsenal", "price": 2.1},
                            {"name": "Chelsea", "price": 3.4},
                            {"name": "Draw", "price": 3.5},
                        ]},
                        {"key": "totals", "outcomes": [
                            {"name": "Over", "price": 1.9, "point": 2.5},
                            {"name": "Under", "price": 1.9, "point": 2.5},
                        ]},
                    ],
                }],
            }],
            "quota": {"remaining": 497, "used": 3, "last_cost": 2},
        }

    monkeypatch.setattr(odds_api, "_get", fake_get)
    result = await odds_api.run_startup_smoke_test()

    assert result["success"] is True
    assert result["stage"] == "complete"
    assert result["sport_key"] == "soccer_epl"
    assert result["event_count"] == 1
    assert result["bookmaker_keys"] == ["test_book"]
    assert result["market_counts"] == {"h2h": 1, "totals": 1}
    assert result["h2h_complete_market_count"] == 1
    assert result["totals_complete_line_count"] == 1
    assert result["totals_2_5_complete_line_count"] == 1
    assert result["totals_points"] == [2.5]
    assert calls[0] == ("/sports", None)
    assert calls[1][0] == "/sports/soccer_epl/odds"
    assert calls[1][1]["markets"] == "h2h,totals"
    assert calls[1][1]["regions"] == "eu"



@pytest.mark.asyncio
async def test_event_odds_endpoint_validates_event_and_requests_only_allowlisted_markets(monkeypatch):
    calls = []

    async def fake_get(path, params=None):
        calls.append((path, params))
        return {"success": True, "data": [], "quota": {"remaining": 480, "used": 20, "last_cost": 6}}

    monkeypatch.setattr(odds_api, "_get", fake_get)
    result = await odds_api.get_the_odds_api_soccer_event_odds(
        "soccer_epl", "event-123", regions="eu"
    )
    assert result["success"] is True
    assert calls[0][0] == "/sports/soccer_epl/events/event-123/odds"
    assert calls[0][1]["regions"] == "eu"
    assert "btts" in calls[0][1]["markets"]
    assert "double_chance" in calls[0][1]["markets"]

    invalid = await odds_api.get_the_odds_api_soccer_event_odds(
        "soccer_epl", "event-123", markets="h2h,not_a_market"
    )
    assert invalid["success"] is False
    assert "supported event market keys" in invalid["error"]



@pytest.mark.asyncio
async def test_event_odds_rejects_unsafe_event_id_before_request(monkeypatch):
    async def fail_if_called(*args, **kwargs):
        raise AssertionError("invalid event id must be rejected before network call")

    monkeypatch.setattr(odds_api, "_get", fail_if_called)
    result = await odds_api.get_the_odds_api_soccer_event_odds(
        "soccer_epl", "event-123?markets=h2h"
    )
    assert result["success"] is False
    assert "provider event ID" in result["error"]

@pytest.mark.asyncio
async def test_odds_request_is_skipped_when_free_catalogue_reports_zero_quota(monkeypatch):
    import tools.the_odds_api_provider as provider

    monkeypatch.setenv("THE_ODDS_API_KEY", "test-key")
    calls = []

    class Response:
        status_code = 200
        headers = {
            "x-requests-remaining": "0",
            "x-requests-used": "500",
            "x-requests-last": "0",
        }
        def json(self):
            return [{"key": "soccer_epl", "group": "Soccer", "active": True}]

    class Client:
        def __init__(self, *args, **kwargs):
            pass
        async def __aenter__(self):
            return self
        async def __aexit__(self, *args):
            return None
        async def get(self, path, **kwargs):
            calls.append(path)
            if path != "/sports":
                raise AssertionError("Credit-consuming odds request must be blocked.")
            return Response()

    monkeypatch.setattr(provider.httpx, "AsyncClient", Client)
    result = await provider.get_the_odds_api_soccer_odds(
        "soccer_epl", regions="eu", markets="h2h,totals"
    )
    assert result["success"] is False
    assert result["request_sent"] is False
    assert result["quota_guarded"] is True
    assert result["quota"]["remaining"] == 0
    assert calls == ["/sports"]


@pytest.mark.asyncio
async def test_free_catalogue_refreshes_quota_after_monthly_renewal(monkeypatch):
    import tools.the_odds_api_provider as provider

    monkeypatch.setenv("THE_ODDS_API_KEY", "test-key")
    monkeypatch.delenv("THE_ODDS_API_CREDITS_REMAINING", raising=False)
    monkeypatch.setattr(provider, "_LAST_KNOWN_QUOTA_REMAINING", None)

    class Response:
        status_code = 200
        headers = {"x-requests-remaining": "500", "x-requests-used": "0", "x-requests-last": "0"}
        def json(self):
            return [{"key": "soccer_epl", "group": "Soccer", "active": True}]

    calls = []

    class Client:
        def __init__(self, *args, **kwargs): pass
        async def __aenter__(self): return self
        async def __aexit__(self, *args): return None
        async def get(self, path, **kwargs):
            calls.append(path)
            return Response()

    monkeypatch.setattr(provider.httpx, "AsyncClient", Client)
    catalogue = await provider.get_the_odds_api_soccer_sports()
    assert catalogue["success"] is True
    assert catalogue["quota"]["remaining"] == 500
    assert provider._LAST_KNOWN_QUOTA_REMAINING == 500
    odds = await provider.get_the_odds_api_soccer_odds(
        "soccer_epl", regions="eu", markets="h2h,totals"
    )
    assert odds["request_sent"] is True
    assert calls == ["/sports", "/sports/soccer_epl/odds"]



@pytest.mark.asyncio
async def test_stale_zero_balance_is_refreshed_from_free_catalogue(monkeypatch):
    import tools.the_odds_api_provider as provider
    from datetime import datetime, timedelta, timezone

    monkeypatch.setenv("THE_ODDS_API_KEY", "test-key")
    monkeypatch.setattr(provider, "_LAST_KNOWN_QUOTA_REMAINING", 0)
    monkeypatch.setattr(
        provider, "_LAST_QUOTA_REFRESHED_AT",
        datetime.now(timezone.utc) - timedelta(seconds=61),
    )
    calls = []

    class Response:
        def __init__(self, path):
            self.status_code = 200
            self.headers = (
                {"x-requests-remaining": "500", "x-requests-used": "0", "x-requests-last": "0"}
                if path == "/sports"
                else {"x-requests-remaining": "498", "x-requests-used": "2", "x-requests-last": "2"}
            )
        def json(self):
            if calls[-1] == "/sports":
                return [{"key": "soccer_epl", "group": "Soccer", "active": True}]
            return []

    class Client:
        def __init__(self, *args, **kwargs): pass
        async def __aenter__(self): return self
        async def __aexit__(self, *args): return None
        async def get(self, path, **kwargs):
            calls.append(path)
            return Response(path)

    monkeypatch.setattr(provider.httpx, "AsyncClient", Client)
    result = await provider.get_the_odds_api_soccer_odds("soccer_epl")
    assert result["success"] is True
    assert calls == ["/sports", "/sports/soccer_epl/odds"]
    assert provider._LAST_KNOWN_QUOTA_REMAINING == 498


@pytest.mark.asyncio
async def test_odds_request_is_blocked_when_free_catalogue_cannot_verify_balance(monkeypatch):
    import tools.the_odds_api_provider as provider

    monkeypatch.setenv("THE_ODDS_API_KEY", "test-key")
    calls = []

    class Response:
        status_code = 200
        headers = {}
        def json(self):
            return []

    class Client:
        def __init__(self, *args, **kwargs): pass
        async def __aenter__(self): return self
        async def __aexit__(self, *args): return None
        async def get(self, path, **kwargs):
            calls.append(path)
            if path != "/sports":
                raise AssertionError("Odds endpoint must not be called with unverified quota.")
            return Response()

    monkeypatch.setattr(provider.httpx, "AsyncClient", Client)
    result = await provider.get_the_odds_api_soccer_odds("soccer_epl")
    assert result["success"] is False
    assert result["request_sent"] is False
    assert result["quota_guarded"] is True
    assert calls == ["/sports"]
