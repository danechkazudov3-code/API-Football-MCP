"""Tests for source-prioritized automatic fixture scanning."""
import pytest
from datetime import datetime, timedelta, timezone

from tools.scanner import scan_best_bets


def _form():
    return {
        "available": True, "matches_played": 5,
        "average_goals_scored": 1.4, "average_goals_conceded": 1.0,
        "form": "WWDLW", "matches": [],
    }


def _entry(fixture_id, home, away, source="Sportradar Soccer API v4"):
    form = _form()
    return {
        "source": source,
        "fixture": {
            "id": fixture_id,
            "date": "2026-12-12T20:00:00+00:00",
            "league": {"id": 39, "name": "Premier League"},
            "teams": {"home": {"name": home}, "away": {"name": away},
                      "home_name": home, "away_name": away},
        },
        "home_form": form, "away_form": form,
        "home_venue_form": form, "away_venue_form": form,
        "model_home_form": form, "model_away_form": form,
    }


def _prediction(entry, status, odds_available):
    return {
        "success": True,
        "status": status,
        "fixture": entry["fixture"],
        "forecast": {
            "available": True,
            "primary_forecast": {"selection": "Home win"},
            "candidates": [{"market": "1X2", "selection": "Home win"}],
        },
        "primary_pick": {
            "status": status,
            "expected_value": 0.08 if status == "LEAN" else -0.02,
            "model_probability": 0.54,
        },
        "candidates": [{
            "market": "1X2", "selection": "Home win",
            "model_probability": 0.54,
            "odds": 2.10 if odds_available else None,
            "fair_odds": 1.85,
            "bookmaker": "TestBookmaker" if odds_available else None,
            "bookmaker_key": "test_bookmaker" if odds_available else None,
            "odds_source": "The Odds API" if odds_available else None,
        }],
        "odds_available": odds_available,
        "match_analysis": {"model_inputs": {"home": {}, "away": {}}},
    }


@pytest.mark.asyncio
async def test_scan_uses_approved_results_source_and_keeps_no_bet_visible(monkeypatch):
    import tools.scanner as scanner
    monkeypatch.delenv("API_FOOTBALL_KEY", raising=False)
    monkeypatch.delenv("API_FOOTBALL_ALLOWED_BOOKMAKERS", raising=False)

    source_calls = []

    async def fake_source(league_id, start_date, end_date, max_fixtures):
        source_calls.append((league_id, start_date, end_date, max_fixtures))
        return {
            "success": True, "source": "Sportradar Soccer API v4",
            "fixtures_found_in_window": 2,
            "fixtures": [_entry("sr:sport_event:1", "Arsenal", "Chelsea"),
                         _entry("sr:sport_event:2", "Liverpool", "Everton")],
            "data_limitations": ["mocked"],
        }

    async def fake_catalogue():
        return {
            "success": True, "data": [{"key": "soccer_epl", "active": True}],
            "quota": {"remaining": 0, "used": 500, "last_cost": 0},
            "request_sent": True,
        }

    async def fake_odds(sport_key, *, regions, markets):
        return {
            "success": False, "request_sent": False, "quota_guarded": True,
            "error": "quota exhausted",
            "quota": {"remaining": 0, "used": 500, "last_cost": 0},
        }

    async def fake_prediction(entry, *, odds_response=None, record_to_journal=True):
        assert record_to_journal is False
        return _prediction(
            entry,
            "LEAN" if entry["fixture"]["id"].endswith(":1") else "NO_BET",
            odds_available=False,
        )

    monkeypatch.setattr(scanner, "fetch_open_matchday_scan", fake_source)
    monkeypatch.setattr(scanner, "get_the_odds_api_soccer_sports", fake_catalogue)
    monkeypatch.setattr(scanner, "get_the_odds_api_soccer_odds", fake_odds)
    monkeypatch.setattr(scanner, "predict_open_matchday_entry", fake_prediction)
    monkeypatch.setattr(scanner, "record_scan_reports", lambda reports, **kwargs: {
        "enabled": False, "recorded": len(reports), "data_source": kwargs.get("data_source")
    })
    # API-Football fixture discovery must not be used by the automatic scanner.
    monkeypatch.setattr(scanner, "api_request", lambda *_a, **_k: (_ for _ in ()).throw(
        AssertionError("API-Football must not supply fixture/results data.")
    ), raising=False)

    result = await scan_best_bets(scan_date="2026-12-12", league_id=39, max_fixtures=2)

    assert result["success"] is True
    assert source_calls == [(39, "2026-12-12", "2026-12-12", 2)]
    assert result["data_source"] == "Sportradar Soccer API v4"
    assert result["fixtures_analyzed"] == 2
    assert len(result["all_matches"]) == 2
    assert result["all_matches"][1]["primary_pick"]["status"] == "NO_BET"
    assert result["odds_provider_usage"]["quota_guarded_requests"] == 1
    assert result["odds_provider_usage"]["quota_remaining"] == 0


@pytest.mark.asyncio
async def test_scan_uses_open_matchday_only_as_explicit_temporary_fallback(monkeypatch):
    import tools.scanner as scanner
    monkeypatch.delenv("API_FOOTBALL_KEY", raising=False)
    monkeypatch.delenv("API_FOOTBALL_ALLOWED_BOOKMAKERS", raising=False)

    async def fake_source(*_args, **_kwargs):
        return {
            "success": True, "source": "open-matchday",
            "fallback_reason": "SPORTRADAR_API_KEY_NOT_CONFIGURED",
            "fixtures_found_in_window": 1,
            "fixtures": [_entry("open-matchday:39:1", "A", "B", "Open-Matchday")],
            "data_limitations": ["temporary fallback"],
        }

    async def fake_catalogue():
        return {"success": False, "error": "key not configured", "request_sent": False}

    async def should_not_call_odds(*_args, **_kwargs):
        raise AssertionError("Odds endpoint must not be called without an active catalogue.")

    async def fake_prediction(entry, *, odds_response=None, record_to_journal=True):
        assert odds_response is None
        return _prediction(entry, "INSUFFICIENT_DATA", False)

    monkeypatch.setattr(scanner, "fetch_open_matchday_scan", fake_source)
    monkeypatch.setattr(scanner, "get_the_odds_api_soccer_sports", fake_catalogue)
    monkeypatch.setattr(scanner, "get_the_odds_api_soccer_odds", should_not_call_odds)
    monkeypatch.setattr(scanner, "predict_open_matchday_entry", fake_prediction)
    monkeypatch.setattr(scanner, "record_scan_reports", lambda reports, **kwargs: {
        "enabled": False, "recorded": len(reports)
    })

    result = await scan_best_bets(scan_date="2026-12-12", max_fixtures=1)
    assert result["success"] is True
    assert result["data_source"] == "open-matchday"
    assert result["fallback_reason"] == "SPORTRADAR_API_KEY_NOT_CONFIGURED"
    assert result["all_matches"][0]["odds_available"] is False


@pytest.mark.asyncio
async def test_scan_fails_closed_when_primary_results_source_fails(monkeypatch):
    import tools.scanner as scanner

    async def failed_source(*_args, **_kwargs):
        return {
            "success": False, "source": "Sportradar",
            "status": "RATE_LIMITED", "error": "Sportradar quota exhausted",
        }

    async def no_catalogue():
        raise AssertionError("No odds lookup after results-source failure.")

    monkeypatch.setattr(scanner, "fetch_open_matchday_scan", failed_source)
    monkeypatch.setattr(scanner, "get_the_odds_api_soccer_sports", no_catalogue)
    result = await scan_best_bets(scan_date="2026-12-12")
    assert result["success"] is False
    assert result["stage"] == "fixture_discovery"
    assert result["source_status"] == "RATE_LIMITED"


@pytest.mark.asyncio
async def test_scan_validates_limits_before_source_call(monkeypatch):
    import tools.scanner as scanner

    async def fail_if_called(*_args, **_kwargs):
        raise AssertionError("Source must not be called for invalid scan limits.")

    monkeypatch.setattr(scanner, "fetch_open_matchday_scan", fail_if_called)
    result = await scan_best_bets(days_ahead=8)
    assert result["success"] is False
    assert "days_ahead" in result["error"]


@pytest.mark.asyncio
async def test_scan_reuses_one_odds_request_per_league(monkeypatch):
    import tools.scanner as scanner
    monkeypatch.delenv("API_FOOTBALL_KEY", raising=False)
    monkeypatch.delenv("API_FOOTBALL_ALLOWED_BOOKMAKERS", raising=False)
    entries = [_entry("sr:sport_event:11", "Arsenal", "Chelsea"),
               _entry("sr:sport_event:12", "Liverpool", "Everton")]
    async def fake_source(*_args, **_kwargs):
        return {"success": True, "source": "Sportradar Soccer API v4",
                "fixtures_found_in_window": 2, "fixtures": entries}
    async def fake_catalogue():
        return {"success": True, "data": [{"key": "soccer_epl", "active": True}]}
    calls = []
    shared = {"success": True, "request_sent": True, "quota": {
        "remaining": 498, "used": 2, "last_cost": 2
    }, "data": []}
    async def fake_odds(sport_key, *, regions, markets):
        calls.append((sport_key, regions, markets))
        return shared
    seen = []
    async def fake_prediction(entry, *, odds_response=None, record_to_journal=True):
        seen.append(odds_response)
        return _prediction(entry, "INSUFFICIENT_DATA", False)
    monkeypatch.setattr(scanner, "fetch_open_matchday_scan", fake_source)
    monkeypatch.setattr(scanner, "get_the_odds_api_soccer_sports", fake_catalogue)
    monkeypatch.setattr(scanner, "get_the_odds_api_soccer_odds", fake_odds)
    monkeypatch.setattr(scanner, "predict_open_matchday_entry", fake_prediction)
    monkeypatch.setattr(scanner, "record_scan_reports", lambda *_a, **_k: {"enabled": False})
    result = await scan_best_bets(scan_date="2026-12-12", league_id=39, max_fixtures=2)
    assert result["success"] is True
    assert calls == [("soccer_epl", "eu", "h2h,totals")]
    assert seen == [shared, shared]
    assert result["odds_provider_usage"]["network_requests"] == 1
    assert result["odds_provider_usage"]["credits_reported"] == 2


def test_scanner_ranking_does_not_use_odds_profile_as_tiebreaker():
    from tools.scanner import _rank_key
    higher_ev = {"primary_pick": {"status": "LEAN", "odds_profile": "HIGH_VARIANCE",
                                  "expected_value": 0.12, "model_probability": 0.56}}
    lower_ev = {"primary_pick": {"status": "LEAN", "odds_profile": "PREFERRED",
                                 "expected_value": 0.05, "model_probability": 0.60}}
    assert sorted([lower_ev, higher_ev], key=_rank_key)[0] is higher_ev

@pytest.mark.asyncio
async def test_scan_persists_sportradar_snapshot_and_odds_to_isolated_sqlite_journal(
    monkeypatch, tmp_path
):
    import tools.scanner as scanner
    from tools.prediction_journal import get_prediction_journal_status, list_prediction_journal

    monkeypatch.setenv("PREDICTION_JOURNAL_DB_PATH", str(tmp_path / "source-scan.sqlite3"))
    monkeypatch.delenv("PREDICTION_JOURNAL_DATABASE_URL", raising=False)
    monkeypatch.delenv("DATABASE_URL", raising=False)

    from datetime import datetime, timedelta, timezone
    entry = _entry("sr:sport_event:901", "Arsenal", "Chelsea")

    async def fake_source(*_args, **_kwargs):
        return {"success": True, "source": "Sportradar Soccer API v4",
                "fixtures_found_in_window": 1, "fixtures": [entry]}

    async def fake_catalogue():
        return {"success": True, "data": [{"key": "soccer_epl", "active": True}],
                "quota": {"remaining": 498, "used": 2, "last_cost": 0},
                "request_sent": True}

    async def fake_odds(*_args, **_kwargs):
        return {"success": True, "request_sent": True,
                "quota": {"remaining": 496, "used": 4, "last_cost": 2},
                "data": []}

    async def fake_prediction(entry, *, odds_response=None, record_to_journal=True):
        report = _prediction(entry, "NO_BET", True)
        report["candidates"][0]["bookmaker"] = "TestBookmaker"
        report["candidates"][0]["bookmaker_key"] = "test_bookmaker"
        report["candidates"][0]["odds_source"] = "The Odds API"
        return report

    monkeypatch.setattr(scanner, "fetch_open_matchday_scan", fake_source)
    monkeypatch.setattr(scanner, "get_the_odds_api_soccer_sports", fake_catalogue)
    monkeypatch.setattr(scanner, "get_the_odds_api_soccer_odds", fake_odds)
    monkeypatch.setattr(scanner, "predict_open_matchday_entry", fake_prediction)

    result = await scan_best_bets(scan_date="2026-12-12", league_id=39, max_fixtures=1)
    status = await get_prediction_journal_status()
    rows = await list_prediction_journal(limit=10)

    assert result["success"] is True
    assert result["journal"]["recorded"] == 1
    assert status["snapshots"] == 1
    assert status["candidates"] == 1
    assert status["odds_observations"] == 1
    assert rows["count"] == 1
    assert rows["items"][0]["fixture_id"] == "sr:sport_event:901"
    assert rows["items"][0]["data_source"] == "sportradar"
    assert rows["items"][0]["bookmaker"] == "TestBookmaker"
    assert rows["items"][0]["initial_odds"] == 2.10

@pytest.mark.asyncio
async def test_api_football_odds_fallback_is_used_only_after_primary_has_no_quotes(monkeypatch):
    import tools.scanner as scanner
    entry = _entry("sr:sport_event:901", "Arsenal", "Chelsea")
    monkeypatch.setenv("API_FOOTBALL_KEY", "test-key")
    monkeypatch.setenv("API_FOOTBALL_ALLOWED_BOOKMAKERS", "Book A")
    async def fake_source(*_args, **_kwargs):
        return {"success": True, "source": "Sportradar Soccer API v4",
                "fixtures_found_in_window": 1, "fixtures": [entry]}
    async def fake_catalogue():
        return {"success": True, "data": [{"key": "soccer_epl", "active": True}],
                "quota": {"remaining": 0, "used": 500, "last_cost": 0}}
    async def fake_the_odds(*_args, **_kwargs):
        return {"success": False, "request_sent": False, "quota_guarded": True,
                "error": "quota exhausted", "quota": {"remaining": 0, "used": 500, "last_cost": 0}}
    calls = []
    async def fake_api_request(endpoint, params):
        calls.append((endpoint, params))
        if endpoint == "/fixtures":
            return {"success": True, "rate_limit_remaining": 90, "data": [{
                "fixture": {"id": 321, "date": "2026-12-12T20:00:00+00:00"},
                "teams": {"home": {"name": "Arsenal"}, "away": {"name": "Chelsea"}},
            }]}
        if endpoint == "/odds":
            return {"success": True, "retrieved_at": (datetime.now(timezone.utc) - timedelta(minutes=2)).isoformat(),
                    "rate_limit_remaining": 89, "data": [{
                "update": (datetime.now(timezone.utc) - timedelta(minutes=3)).isoformat(),
                "bookmakers": [{"name": "Book A", "bets": [{"name": "Match Winner", "values": [
                    {"value": "Home", "odd": "2.10"}, {"value": "Draw", "odd": "3.20"},
                    {"value": "Away", "odd": "3.60"},
                ]}]}],
            }]}
        raise AssertionError(f"Unexpected API-Football endpoint: {endpoint}")
    async def fake_prediction(entry, *, odds_response=None, record_to_journal=True):
        return {"success": True, "status": "INSUFFICIENT_DATA", "odds_available": False,
                "forecast": {"available": True, "primary_forecast": {"selection": "Home win"}, "candidates": []},
                "primary_pick": None,
                "candidates": [{"market": "1X2", "selection": "Home win", "model_probability": 0.55}],
                "match_analysis": {"model_inputs": {"home": {}, "away": {}}}}
    monkeypatch.setattr(scanner, "fetch_open_matchday_scan", fake_source)
    monkeypatch.setattr(scanner, "get_the_odds_api_soccer_sports", fake_catalogue)
    monkeypatch.setattr(scanner, "get_the_odds_api_soccer_odds", fake_the_odds)
    monkeypatch.setattr(scanner, "api_request", fake_api_request)
    monkeypatch.setattr(scanner, "predict_open_matchday_entry", fake_prediction)
    monkeypatch.setattr(scanner, "record_scan_reports", lambda reports, **kwargs: {"enabled": False, "recorded": len(reports)})
    result = await scan_best_bets(scan_date="2026-12-12", league_id=39, max_fixtures=1)
    report = result["all_matches"][0]
    assert calls == [("/fixtures", {"date": "2026-12-12", "league": 39, "season": 2026}),
                     ("/odds", {"fixture": 321})]
    assert report["odds_available"] is True
    assert report["odds_source"] == "API-Football"
    assert report["candidates"][0]["bookmaker"] == "Book A"
    assert report["candidates"][0]["odds_source"] == "API-Football"
    assert report["odds_fallback_used"] is True
    assert result["odds_provider_usage"]["api_football_fallback"]["odds_requests"] == 1
    assert result["odds_provider_usage"]["api_football_fallback"]["rate_limit_remaining"] == 89


@pytest.mark.asyncio
async def test_api_football_odds_fallback_requires_explicit_bookmaker_allowlist(monkeypatch):
    import tools.scanner as scanner
    entry = _entry("sr:sport_event:902", "Arsenal", "Chelsea")
    monkeypatch.setenv("API_FOOTBALL_KEY", "test-key")
    monkeypatch.delenv("API_FOOTBALL_ALLOWED_BOOKMAKERS", raising=False)
    async def fake_source(*_args, **_kwargs):
        return {"success": True, "source": "Sportradar Soccer API v4", "fixtures": [entry]}
    async def fake_catalogue():
        return {"success": True, "data": [{"key": "soccer_epl", "active": True}]}
    async def fake_the_odds(*_args, **_kwargs):
        return {"success": False, "request_sent": False, "quota_guarded": True,
                "error": "quota exhausted", "quota": {"remaining": 0, "used": 500, "last_cost": 0}}
    async def unexpected_api_request(*_args, **_kwargs):
        raise AssertionError("API-Football must not be queried without an allowlist.")
    async def fake_prediction(entry, *, odds_response=None, record_to_journal=True):
        return {"success": True, "status": "INSUFFICIENT_DATA", "odds_available": False,
                "forecast": {"available": True, "primary_forecast": {"selection": "Home win"}, "candidates": []},
                "primary_pick": None, "candidates": [{"market": "1X2", "selection": "Home win", "model_probability": 0.55}],
                "match_analysis": {"model_inputs": {"home": {}, "away": {}}}}
    monkeypatch.setattr(scanner, "fetch_open_matchday_scan", fake_source)
    monkeypatch.setattr(scanner, "get_the_odds_api_soccer_sports", fake_catalogue)
    monkeypatch.setattr(scanner, "get_the_odds_api_soccer_odds", fake_the_odds)
    monkeypatch.setattr(scanner, "api_request", unexpected_api_request)
    monkeypatch.setattr(scanner, "predict_open_matchday_entry", fake_prediction)
    monkeypatch.setattr(scanner, "record_scan_reports", lambda reports, **kwargs: {"enabled": False, "recorded": len(reports)})
    result = await scan_best_bets(scan_date="2026-12-12", league_id=39, max_fixtures=1)
    report = result["all_matches"][0]
    assert report["odds_available"] is False
    assert report["odds_fallback_status"] == "BOOKMAKER_ALLOWLIST_REQUIRED"
    assert result["odds_provider_usage"]["api_football_fallback"]["status"] == "BOOKMAKER_ALLOWLIST_REQUIRED"


@pytest.mark.asyncio
async def test_primary_odds_quotes_prevent_api_football_fallback_and_cross_source_mixing(monkeypatch):
    import tools.scanner as scanner
    entry = _entry("sr:sport_event:903", "Arsenal", "Chelsea")
    async def fake_source(*_args, **_kwargs):
        return {"success": True, "source": "Sportradar Soccer API v4", "fixtures": [entry]}
    async def fake_catalogue():
        return {"success": True, "data": [{"key": "soccer_epl", "active": True}]}
    async def fake_the_odds(*_args, **_kwargs):
        return {"success": True, "request_sent": True, "quota": {"remaining": 498, "used": 2, "last_cost": 2}, "data": []}
    async def unexpected_api_request(*_args, **_kwargs):
        raise AssertionError("API-Football fallback must not run when primary quotes are present.")
    async def fake_prediction(entry, *, odds_response=None, record_to_journal=True):
        return {"success": True, "status": "NO_BET", "odds_available": True, "odds_source": "The Odds API",
                "forecast": {"available": True, "primary_forecast": {"selection": "Home win"}, "candidates": []},
                "primary_pick": {"status": "NO_BET"},
                "candidates": [{"market": "1X2", "selection": "Home win", "model_probability": 0.55,
                                "odds": 1.90, "bookmaker": "PrimaryBook", "odds_source": "The Odds API"}],
                "match_analysis": {"model_inputs": {"home": {}, "away": {}}}}
    monkeypatch.setenv("API_FOOTBALL_KEY", "test-key")
    monkeypatch.setenv("API_FOOTBALL_ALLOWED_BOOKMAKERS", "Book A")
    monkeypatch.setattr(scanner, "fetch_open_matchday_scan", fake_source)
    monkeypatch.setattr(scanner, "get_the_odds_api_soccer_sports", fake_catalogue)
    monkeypatch.setattr(scanner, "get_the_odds_api_soccer_odds", fake_the_odds)
    monkeypatch.setattr(scanner, "api_request", unexpected_api_request)
    monkeypatch.setattr(scanner, "predict_open_matchday_entry", fake_prediction)
    monkeypatch.setattr(scanner, "record_scan_reports", lambda reports, **kwargs: {"enabled": False, "recorded": len(reports)})
    result = await scan_best_bets(scan_date="2026-12-12", league_id=39, max_fixtures=1)
    report = result["all_matches"][0]
    assert report["odds_source"] == "The Odds API"
    assert report["candidates"][0]["bookmaker"] == "PrimaryBook"
    assert result["odds_provider_usage"]["api_football_fallback"]["odds_requests"] == 0

