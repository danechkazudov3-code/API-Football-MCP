import asyncio

import pytest

from tools import pitchapi_provider as provider


def test_extract_xg_sums_sides_and_excludes_penalties_from_npxg():
    data = {
        "periods": [{
            "period": "FirstHalf",
            "shots": [
                {"team_id": "H", "expected_goals": 0.2, "situation": "RegularPlay", "is_own_goal": False},
                {"team_id": "H", "expected_goals": 0.4, "situation": "Penalty", "is_own_goal": False},
                {"team_id": "A", "expected_goals": 0.3, "situation": "FromCorner", "is_own_goal": False},
                {"team_id": "A", "expected_goals": 0.5, "situation": "RegularPlay", "is_own_goal": True},
                {"team_id": "OTHER", "expected_goals": 0.1, "situation": "RegularPlay", "is_own_goal": False},
            ],
        }]
    }

    result = provider._extract_xg_from_shots(data, "H", "A")

    assert result["home_xg"] == pytest.approx(0.6)
    assert result["away_xg"] == pytest.approx(0.3)
    assert result["home_npxg"] == pytest.approx(0.2)
    assert result["away_npxg"] == pytest.approx(0.3)
    assert result["home_shots"] == 2
    assert result["away_shots"] == 1
    assert result["own_goals_excluded"] == 1
    assert result["unassigned_shots"] == 1


def _mock_league_matches():
    matches = []
    for index in range(5):
        matches.append({
            "id": f"ars-{index}",
            "date": f"2026-10-{index + 1:02d}",
            "status": "finished",
            "home_team": {"id": "ars", "name": "Arsenal"},
            "away_team": {"id": f"opp-{index}", "name": f"Opponent {index}"},
            "score_home": 2,
            "score_away": 1,
        })
    for index in range(5):
        matches.append({
            "id": f"che-{index}",
            "date": f"2026-10-{index + 6:02d}",
            "status": "finished",
            "home_team": {"id": f"opp-che-{index}", "name": f"Opponent Chelsea {index}"},
            "away_team": {"id": "che", "name": "Chelsea"},
            "score_home": 0,
            "score_away": 1,
        })
    return matches


def _mock_shots(match):
    home_id = match["home_team"]["id"]
    away_id = match["away_team"]["id"]
    return {
        "periods": [{
            "period": "FirstHalf",
            "shots": [
                {"team_id": home_id, "expected_goals": 0.2, "situation": "RegularPlay", "is_own_goal": False},
                {"team_id": home_id, "expected_goals": 0.4, "situation": "Penalty", "is_own_goal": False},
                {"team_id": away_id, "expected_goals": 0.3, "situation": "RegularPlay", "is_own_goal": False},
            ],
        }]
    }


def test_pitchapi_provider_returns_disabled_without_api_key(monkeypatch):
    monkeypatch.delenv("PITCHAPI_API_KEY", raising=False)

    result = asyncio.run(provider._fetch_team_xg_form("Premier League", "Arsenal", "Chelsea"))

    assert result["success"] is False
    assert result["status"] == "DISABLED"
    assert "PITCHAPI_API_KEY" in result["error"]


def test_pitchapi_provider_builds_xg_form_from_shot_level_data(monkeypatch):
    monkeypatch.setenv("PITCHAPI_API_KEY", "test-key")
    matches = _mock_league_matches()
    by_id = {match["id"]: match for match in matches}
    current_matches = matches[:3] + matches[5:8]
    previous_matches = matches[3:5] + matches[8:10]

    async def fake_get_json(path, *, params=None, ttl_seconds=0):
        if path == "/leagues":
            return {
                "success": True,
                "data": {
                    "leagues": [{
                        "id": "l_eng",
                        "name": "Premier League",
                        "country_code": "ENG",
                        "seasons": ["2025/2026", "2026/2027"],
                    }]
                },
            }
        if path == "/leagues/l_eng":
            return {"success": True, "data": {"id": "l_eng", "name": "Premier League", "season": "2026/2027"}}
        if path == "/leagues/l_eng/matches":
            if params == {"season": "2026/2027"}:
                return {"success": True, "data": {"matches": current_matches}}
            if params == {"season": "2025/2026"}:
                return {"success": True, "data": {"matches": previous_matches}}
        if path.endswith("/shots"):
            match_id = path.split("/")[2]
            return {"success": True, "data": _mock_shots(by_id[match_id])}
        raise AssertionError(f"Unexpected PitchAPI path: {path}")

    monkeypatch.setattr(provider, "_get_json", fake_get_json)

    result = asyncio.run(provider._fetch_team_xg_form(
        "Premier League", "Arsenal", "Chelsea",
        country_code="ENG", history_matches=5,
    ))

    assert result["success"] is True
    assert result["status"] == "OK"
    assert result["league"]["season"] == "2026/2027"
    assert result["seasons_queried"] == ["2026/2027", "2025/2026"]
    assert result["teams"]["home"]["sample_size"] == 5
    assert result["teams"]["away"]["sample_size"] == 5
    assert result["teams"]["home"]["xg_for_per_match"] == pytest.approx(0.6)
    assert result["teams"]["home"]["xg_against_per_match"] == pytest.approx(0.3)
    assert result["teams"]["home"]["npxg_for_per_match"] == pytest.approx(0.2)
    assert result["teams"]["away"]["xg_for_per_match"] == pytest.approx(0.3)
    assert result["teams"]["away"]["xg_against_per_match"] == pytest.approx(0.6)
    assert result["data_quality"]["matches_with_shots"] == 10


def test_missing_shot_data_is_not_replaced_with_zero(monkeypatch):
    monkeypatch.setenv("PITCHAPI_API_KEY", "test-key")
    matches = _mock_league_matches()
    by_id = {match["id"]: match for match in matches}
    current_matches = matches[:3] + matches[5:8]
    previous_matches = matches[3:5] + matches[8:10]

    async def fake_get_json(path, *, params=None, ttl_seconds=0):
        if path == "/leagues":
            return {"success": True, "data": {"leagues": [{
                "id": "l_eng", "name": "Premier League", "country_code": "ENG",
                "seasons": ["2025/2026", "2026/2027"],
            }]}}
        if path == "/leagues/l_eng":
            return {"success": True, "data": {"id": "l_eng", "name": "Premier League", "season": "2026/2027"}}
        if path == "/leagues/l_eng/matches":
            if params == {"season": "2026/2027"}:
                return {"success": True, "data": {"matches": current_matches}}
            if params == {"season": "2025/2026"}:
                return {"success": True, "data": {"matches": previous_matches}}
        if path.endswith("/shots"):
            match_id = path.split("/")[2]
            if match_id == "ars-0":
                return {"success": False, "status": "ANALYTICS_UNAVAILABLE", "error": "Not rated"}
            return {"success": True, "data": _mock_shots(by_id[match_id])}
        raise AssertionError(f"Unexpected PitchAPI path: {path}")

    monkeypatch.setattr(provider, "_get_json", fake_get_json)

    result = asyncio.run(provider._fetch_team_xg_form(
        "Premier League", "Arsenal", "Chelsea",
        country_code="ENG", history_matches=5,
    ))

    assert result["success"] is False
    assert result["status"] == "INSUFFICIENT_DATA"
    assert result["teams"]["home"]["sample_size"] == 4
    assert result["data_quality"]["matches_missing_xg"] == 1
    assert result["teams"]["home"]["xg_for_per_match"] == pytest.approx(0.6)



def test_previous_season_resolution():
    assert provider._previous_season("2026/2027") == "2025/2026"
    assert provider._previous_season("2026") == "2025"
    assert provider._previous_season("unknown") is None


@pytest.mark.parametrize(
    ("open_matchday_name", "pitchapi_name"),
    [
        ("Man City", "Manchester City"),
        ("Man Utd", "Manchester United"),
        ("Paris", "Paris Saint-Germain"),
        ("Leipzig", "RB Leipzig"),
        ("Bayern München", "Bayern Munich"),
        ("Atlético", "Atletico Madrid"),
    ],
)
def test_open_matchday_club_names_normalize_to_pitchapi_names(open_matchday_name, pitchapi_name):
    assert provider._normalize_name(open_matchday_name) == provider._normalize_name(pitchapi_name)


def test_pitchapi_diagnostic_is_disabled_without_key_and_does_not_call_provider(monkeypatch):
    monkeypatch.delenv("PITCHAPI_API_KEY", raising=False)

    async def unexpected_call(*args, **kwargs):
        raise AssertionError("PitchAPI must not be called without a configured key")

    monkeypatch.setattr(provider, "_fetch_team_xg_form", unexpected_call)
    result = asyncio.run(provider.test_pitchapi_xg_connection("Arsenal", "Real Madrid"))

    assert result["success"] is False
    assert result["status"] == "DISABLED"
    assert result["key_configured"] is False
    assert result["forecast_generated"] is False
    assert result["journal_write_performed"] is False


def test_pitchapi_diagnostic_returns_real_xg_coverage_without_forecast_or_journal(monkeypatch):
    monkeypatch.setenv("PITCHAPI_API_KEY", "test-key")
    calls = []

    async def fake_fetch(league_name, home_team, away_team, *, history_matches):
        calls.append((league_name, home_team, away_team, history_matches))
        return {
            "success": True,
            "status": "OK",
            "league": {"id": "ucl", "name": "Champions League", "season": "2026/2027"},
            "teams": {
                "home": {
                    "sample_size": 5,
                    "xg_for_per_match": 1.42,
                    "xg_against_per_match": 0.91,
                    "npxg_for_per_match": 1.21,
                    "npxg_against_per_match": 0.82,
                },
                "away": {
                    "sample_size": 5,
                    "xg_for_per_match": 1.18,
                    "xg_against_per_match": 1.06,
                    "npxg_for_per_match": 1.02,
                    "npxg_against_per_match": 0.94,
                },
            },
            "data_quality": {
                "matches_requested": 10,
                "matches_with_shots": 10,
                "matches_missing_xg": 0,
            },
            "warning": "Diagnostic only.",
        }

    monkeypatch.setattr(provider, "_fetch_team_xg_form", fake_fetch)
    result = asyncio.run(provider.test_pitchapi_xg_connection("Arsenal", "Real Madrid"))

    assert calls == [("Champions League", "Arsenal", "Real Madrid", 5)]
    assert result["success"] is True
    assert result["teams"]["home"]["xg_for_per_match"] == pytest.approx(1.42)
    assert result["teams"]["away"]["xg_against_per_match"] == pytest.approx(1.06)
    assert result["data_quality"]["matches_with_shots"] == 10
    assert result["forecast_generated"] is False
    assert result["journal_write_performed"] is False
    assert result["secret_values_returned"] is False


def test_pitchapi_diagnostic_rejects_invalid_inputs_without_provider_call(monkeypatch):
    monkeypatch.setenv("PITCHAPI_API_KEY", "test-key")

    async def unexpected_call(*args, **kwargs):
        raise AssertionError("Invalid input must not call PitchAPI")

    monkeypatch.setattr(provider, "_fetch_team_xg_form", unexpected_call)
    same_team = asyncio.run(provider.test_pitchapi_xg_connection("Arsenal", "Arsenal"))
    too_many = asyncio.run(provider.test_pitchapi_xg_connection("Arsenal", "Real Madrid", 11))

    assert same_team["status"] == "INVALID_INPUT"
    assert too_many["status"] == "INVALID_INPUT"
    assert same_team["journal_write_performed"] is False
    assert too_many["journal_write_performed"] is False


def test_pitchapi_unauthorized_response_is_cached_without_repeating_requests(monkeypatch):
    monkeypatch.setenv("PITCHAPI_API_KEY", "pk_live_test-key")
    provider._AUTH_FAILURE_CACHE.clear()
    provider._AUTH_FAILURE_CREDENTIAL_CACHE.clear()
    calls = []

    class FakeResponse:
        status_code = 401

        @staticmethod
        def json():
            return {"error": {"code": "UNAUTHORIZED", "message": "API key is invalid."}}

    class FakeAsyncClient:
        def __init__(self, *, timeout):
            assert timeout == provider._TIMEOUT_SECONDS

        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc, traceback):
            return False

        async def get(self, url, *, headers, params):
            calls.append((url, headers.get("X-API-KEY"), params))
            return FakeResponse()

    monkeypatch.setattr(provider.httpx, "AsyncClient", FakeAsyncClient)

    first = asyncio.run(provider._get_json("/leagues"))
    second = asyncio.run(provider._get_json("/leagues"))

    assert first["success"] is False
    assert first["status"] == "UNAUTHORIZED"
    assert second["status"] == "UNAUTHORIZED"
    assert second["cached"] is True
    assert len(calls) == 1
    assert calls[0][1] == "pk_live_test-key"


def test_pitchapi_rejects_non_live_key_format_without_network_request(monkeypatch):
    monkeypatch.setenv("PITCHAPI_API_KEY", "not-a-pitchapi-key")

    async def unexpected_request(*args, **kwargs):
        raise AssertionError("Invalid key format must not make a network request")

    class UnexpectedAsyncClient:
        def __init__(self, **kwargs):
            raise AssertionError("Invalid key format must not create an HTTP client")

    monkeypatch.setattr(provider.httpx, "AsyncClient", UnexpectedAsyncClient)
    result = asyncio.run(provider._get_json("/leagues"))

    assert result["success"] is False
    assert result["status"] == "INVALID_KEY_FORMAT"


def test_pitchapi_concurrent_unauthorized_requests_share_one_inflight_failure(monkeypatch):
    monkeypatch.setenv("PITCHAPI_API_KEY", "pk_live_test-key")
    provider._AUTH_FAILURE_CACHE.clear()
    provider._AUTH_FAILURE_CREDENTIAL_CACHE.clear()
    provider._AUTH_FAILURE_LOCKS.clear()
    provider._CACHE.clear()
    calls = []

    class FakeResponse:
        status_code = 401

        @staticmethod
        def json():
            return {"error": {"code": "UNAUTHORIZED", "message": "API key is invalid."}}

    class FakeAsyncClient:
        def __init__(self, *, timeout):
            assert timeout == provider._TIMEOUT_SECONDS

        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc, traceback):
            return False

        async def get(self, url, *, headers, params):
            calls.append((url, headers.get("X-API-KEY"), params))
            await asyncio.sleep(0.01)
            return FakeResponse()

    monkeypatch.setattr(provider.httpx, "AsyncClient", FakeAsyncClient)

    async def run_concurrently():
        return await asyncio.gather(*(
            provider._get_json("/leagues", ttl_seconds=21600)
            for _ in range(18)
        ))

    results = asyncio.run(run_concurrently())

    assert len(calls) == 1
    assert all(result["success"] is False for result in results)
    assert all(result["status"] == "UNAUTHORIZED" for result in results)
    assert sum(result.get("cached") is True for result in results) == 17



def test_pitchapi_unauthorized_credential_blocks_other_endpoints(monkeypatch):
    monkeypatch.setenv("PITCHAPI_API_KEY", "pk_live_invalid-credential")
    provider._AUTH_FAILURE_CACHE.clear()
    provider._AUTH_FAILURE_CREDENTIAL_CACHE.clear()
    provider._AUTH_FAILURE_CREDENTIAL_CACHE.clear()
    provider._AUTH_FAILURE_LOCKS.clear()
    provider._CACHE.clear()
    calls = []

    class FakeResponse:
        status_code = 401

        @staticmethod
        def json():
            return {"error": {"code": "UNAUTHORIZED", "message": "API key is invalid."}}

    class FakeAsyncClient:
        def __init__(self, *, timeout):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc, traceback):
            return False

        async def get(self, url, *, headers, params):
            calls.append(url)
            return FakeResponse()

    monkeypatch.setattr(provider.httpx, "AsyncClient", FakeAsyncClient)

    first = asyncio.run(provider._get_json("/leagues"))
    second = asyncio.run(provider._get_json("/matches/m_test/shots"))

    assert first["status"] == "UNAUTHORIZED"
    assert second["status"] == "UNAUTHORIZED"
    assert second["cached"] is True
    assert len(calls) == 1
