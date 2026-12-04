"""Tests for automatic upcoming fixture scanning."""
import pytest

from tools.scanner import scan_best_bets


@pytest.mark.asyncio
async def test_scan_ranks_fixture_recommendations_without_hiding_no_bet(monkeypatch):
    import tools.scanner as scanner

    async def fake_api(_endpoint, _params):
        return {
            "success": True, "rate_limit_remaining": 90,
            "data": [
                {"fixture": {"id": 11, "date": "2026-11-10T12:00:00+00:00",
                             "status": {"short": "NS"}}, "league": {"id": 39},
                 "teams": {"home": {"name": "A"}, "away": {"name": "B"}}},
                {"fixture": {"id": 12, "date": "2026-11-10T13:00:00+00:00",
                             "status": {"short": "NS"}}, "league": {"id": 39},
                 "teams": {"home": {"name": "C"}, "away": {"name": "D"}}},
                {"fixture": {"id": 13, "date": "2026-11-10T14:00:00+00:00",
                             "status": {"short": "FT"}}, "league": {"id": 39}},
            ],
        }

    async def fake_predict(fixture_id, *, record_to_journal=True):
        status = "LEAN" if fixture_id == 11 else "NO_BET"
        return {
            "success": True, "status": status, "odds_available": True,
            "primary_pick": {
                "status": status, "odds_profile": "PREFERRED",
                "expected_value": 0.08 if fixture_id == 11 else -0.02,
                "model_probability": 0.54,
            },
            "candidates": [{"selection": "Home win"}],
            "match_analysis": {"recent_form": {"home": {"form": "WWDLW"}}},
        }

    monkeypatch.setattr(scanner, "api_request", fake_api)
    monkeypatch.setattr(scanner, "_predict_match_bet", fake_predict)
    result = await scan_best_bets(scan_date="2026-11-10", max_fixtures=5)

    assert result["success"] is True
    assert result["fixtures_found"] == 2
    assert result["fixtures_analyzed"] == 2
    assert len(result["all_matches"]) == 2
    assert result["best_opportunity"]["fixture"]["id"] == 11
    assert result["best_opportunity"]["match_analysis"]["recent_form"]["home"]["form"] == "WWDLW"
    assert result["ranked_opportunities"][1]["status"] == "NO_BET"


@pytest.mark.asyncio
async def test_scan_validates_limits_before_api_call(monkeypatch):
    import tools.scanner as scanner

    async def fail_if_called(*_args, **_kwargs):
        raise AssertionError("API must not be called for invalid scan limits.")

    monkeypatch.setattr(scanner, "api_request", fail_if_called)
    result = await scan_best_bets(days_ahead=8)
    assert result["success"] is False
    assert "days_ahead" in result["error"]


@pytest.mark.asyncio
async def test_scan_stops_when_remaining_quota_is_critical(monkeypatch):
    import tools.scanner as scanner

    async def fake_api(_endpoint, _params):
        return {
            "success": True, "rate_limit_remaining": 3,
            "data": [
                {"fixture": {"id": i, "date": f"2026-11-10T{10+i}:00:00+00:00",
                             "status": {"short": "NS"}}}
                for i in range(1, 5)
            ],
        }

    calls = []

    async def fake_predict(fixture_id, *, record_to_journal=True):
        calls.append(fixture_id)
        return {
            "success": True, "rate_limit_remaining": 2,
            "primary_pick": {"status": "INSUFFICIENT_DATA"},
            "candidates": [],
        }

    monkeypatch.setattr(scanner, "api_request", fake_api)
    monkeypatch.setattr(scanner, "_predict_match_bet", fake_predict)
    result = await scan_best_bets(scan_date="2026-11-10")
    assert len(calls) == 1
    assert result["fixtures_analyzed"] == 1



@pytest.mark.asyncio
async def test_scan_returns_api_error_and_quota_without_unbound_variable(monkeypatch):
    import tools.scanner as scanner

    async def fake_api(_endpoint, _params):
        return {
            "success": False,
            "error": "API key rejected",
            "rate_limit_remaining": 77,
            "data": [],
        }

    async def fake_fallback(*_args, **_kwargs):
        return {"success": False, "error": "Fallback unavailable", "source": "open-matchday"}

    monkeypatch.setattr(scanner, "api_request", fake_api)
    monkeypatch.setattr(scanner, "fetch_open_matchday_scan", fake_fallback)
    result = await scan_best_bets(scan_date="2026-11-10")

    assert result["success"] is False
    assert result["stage"] == "fixture_discovery"
    assert result["error"] == "API key rejected"
    assert result["fallback_error"] == "Fallback unavailable"
    assert result["rate_limit_remaining"] == 77


@pytest.mark.asyncio
async def test_scan_reports_latest_remaining_quota(monkeypatch):
    import tools.scanner as scanner

    async def fake_api(_endpoint, _params):
        return {
            "success": True, "rate_limit_remaining": 90,
            "data": [
                {"fixture": {"id": 21, "date": "2026-11-10T12:00:00+00:00",
                             "status": {"short": "NS"}}},
            ],
        }

    async def fake_predict(_fixture_id, *, record_to_journal=True):
        return {
            "success": True, "rate_limit_remaining": 64,
            "primary_pick": {"status": "NO_BET", "odds_profile": "PREFERRED"},
            "candidates": [],
        }

    monkeypatch.setattr(scanner, "api_request", fake_api)
    monkeypatch.setattr(scanner, "_predict_match_bet", fake_predict)
    result = await scan_best_bets(scan_date="2026-11-10")

    assert result["rate_limit_remaining"] == 64


@pytest.mark.asyncio
async def test_scan_uses_open_matchday_when_api_fixtures_are_unavailable(monkeypatch):
    import tools.scanner as scanner

    async def fake_api(_endpoint, _params):
        return {"success": False, "error": "Free plan season restriction", "data": []}

    async def fake_fallback(league_id, start_date, end_date, max_fixtures):
        assert league_id == 140
        assert start_date == "2026-11-20"
        assert end_date == "2026-11-20"
        assert max_fixtures == 1
        form = {
            "available": True, "matches_played": 5,
            "average_goals_scored": 1.6, "average_goals_conceded": 1.0,
            "form": "WWDLW", "matches": [],
        }
        return {
            "success": True, "source": "open-matchday",
            "fixtures_found_in_window": 1,
            "fixtures": [{
                "fixture": {"id": "open-matchday:140:test", "teams": {"home_name": "A", "away_name": "B"}},
                "home_form": form, "away_form": form,
                "home_venue_form": form, "away_venue_form": form,
                "model_home_form": form, "model_away_form": form,
            }],
            "data_limitations": ["No odds"],
        }

    monkeypatch.setattr(scanner, "api_request", fake_api)
    monkeypatch.setattr(scanner, "fetch_open_matchday_scan", fake_fallback)
    result = await scan_best_bets(
        scan_date="2026-11-20", days_ahead=1, league_id=140, max_fixtures=1
    )

    assert result["success"] is True
    assert result["status"] == "FALLBACK_SCAN_COMPLETED"
    assert result["data_source"] == "open-matchday"
    assert result["fixtures_analyzed"] == 1
    assert result["best_opportunity"] is None
    assert result["all_matches"][0]["odds_available"] is False
    assert result["all_matches"][0]["forecast"]["available"] is True
    forecast = result["all_matches"][0]["forecast"]
    assert forecast["primary_forecast"]["status"] == "INSUFFICIENT_DATA"
    assert all(item["status"] == "INSUFFICIENT_DATA" for item in forecast["candidates"])
    assert all(item["status"] == "INSUFFICIENT_DATA" for item in result["all_matches"][0]["forecast_candidates"])


@pytest.mark.asyncio
async def test_scan_falls_back_when_api_fixture_analysis_fails(monkeypatch):
    import tools.scanner as scanner

    async def fake_api(_endpoint, _params):
        return {
            "success": True, "data": [
                {"fixture": {"id": 555, "date": "2026-11-20T21:00:00+00:00",
                             "status": {"short": "NS"}},
                 "league": {"id": 140},
                 "teams": {"home": {"name": "Athletic Club"}, "away": {"name": "Espanyol"}}}
            ],
        }

    async def fake_predict(_fixture_id, *, record_to_journal=True):
        return {"success": False, "error": "Season access restricted"}

    async def fake_fallback(league_id, start_date, end_date, max_fixtures):
        assert league_id == 140
        form = {
            "available": True, "matches_played": 5,
            "average_goals_scored": 1.4, "average_goals_conceded": 1.1,
            "form": "WDLWW", "matches": [],
        }
        return {
            "success": True, "source": "open-matchday",
            "fixtures_found_in_window": 1,
            "fixtures": [{
                "fixture": {"id": "open-matchday:140:test"},
                "home_form": form, "away_form": form,
                "home_venue_form": form, "away_venue_form": form,
                "model_home_form": form, "model_away_form": form,
            }],
            "data_limitations": ["No odds"],
        }

    monkeypatch.setattr(scanner, "api_request", fake_api)
    monkeypatch.setattr(scanner, "_predict_match_bet", fake_predict)
    monkeypatch.setattr(scanner, "fetch_open_matchday_scan", fake_fallback)
    result = await scan_best_bets(
        scan_date="2026-11-20", days_ahead=1, league_id=140, max_fixtures=1
    )

    assert result["success"] is True
    assert result["status"] == "FALLBACK_SCAN_COMPLETED"
    assert result["all_matches"][0]["fixture"]["id"] == "open-matchday:140:test"
    assert result["all_matches"][0]["odds_available"] is False



def test_scanner_ranking_does_not_use_odds_profile_as_tiebreaker():
    from tools.scanner import _rank_key

    higher_ev_high_variance = {
        "primary_pick": {
            "status": "LEAN",
            "odds_profile": "HIGH_VARIANCE",
            "expected_value": 0.12,
            "model_probability": 0.56,
        }
    }
    lower_ev_preferred_band = {
        "primary_pick": {
            "status": "LEAN",
            "odds_profile": "PREFERRED",
            "expected_value": 0.05,
            "model_probability": 0.60,
        }
    }

    ranked = sorted(
        [lower_ev_preferred_band, higher_ev_high_variance],
        key=_rank_key,
    )
    assert ranked[0] is higher_ev_high_variance


@pytest.mark.asyncio
async def test_fallback_applies_opponent_adjustment_and_exposes_model_inputs(monkeypatch):
    import tools.scanner as scanner

    async def fake_api(_endpoint, _params):
        return {"success": False, "error": "API unavailable", "data": []}

    home_form = {
        "available": True, "matches_played": 2, "average_goals_scored": 2.0,
        "average_goals_conceded": 1.0,
        "matches": [
            {"date": "2026-10-01", "opponent_id": "Strong", "scored": 2, "conceded": 1},
            {"date": "2026-10-08", "opponent_id": "Weak", "scored": 1, "conceded": 2},
        ],
    }
    away_form = {
        "available": True, "matches_played": 2, "average_goals_scored": 1.0,
        "average_goals_conceded": 1.0,
        "matches": [
            {"date": "2026-10-01", "opponent_id": "Weak", "scored": 1, "conceded": 1},
            {"date": "2026-10-08", "opponent_id": "Strong", "scored": 1, "conceded": 1},
        ],
    }
    async def fake_fallback(*_args, **_kwargs):
        return {
            "success": True, "source": "open-matchday", "fixtures_found_in_window": 1,
            "fixtures": [{
                "fixture": {"id": "test"}, "home_form": home_form, "away_form": away_form,
                "home_venue_form": home_form, "away_venue_form": away_form,
                "model_home_form": home_form, "model_away_form": away_form,
                "opponent_strengths": {
                    "Strong": {"attack_index": 1.5, "defence_index": 1.5},
                    "Weak": {"attack_index": 0.7, "defence_index": 0.7},
                },
                "opponent_strengths_as_of": "2026-10-10",
            }],
        }

    monkeypatch.setattr(scanner, "api_request", fake_api)
    monkeypatch.setattr(scanner, "fetch_open_matchday_scan", fake_fallback)
    result = await scanner.scan_best_bets(scan_date="2026-11-20", days_ahead=1, max_fixtures=1)
    inputs = result["all_matches"][0]["model_inputs"]
    assert inputs["opponent_adjustment_available"] is True
    assert inputs["opponent_adjustment_as_of"] == "2026-10-10"
    assert inputs["home"]["opponent_adjusted_matches"] == 2
    assert inputs["home"]["average_goals_scored"] != home_form["average_goals_scored"]


@pytest.mark.asyncio
async def test_scan_persists_api_reports_to_journal(monkeypatch):
    import tools.scanner as scanner

    async def fake_api(_endpoint, _params):
        return {
            "success": True,
            "rate_limit_remaining": 80,
            "data": [{
                "fixture": {
                    "id": 901,
                    "date": "2026-12-10T18:00:00+00:00",
                    "status": {"short": "NS"},
                },
                "league": {"id": 39, "name": "Premier League", "season": 2026},
                "teams": {
                    "home": {"name": "Arsenal"},
                    "away": {"name": "Chelsea"},
                },
            }],
        }

    async def fake_predict(_fixture_id, *, record_to_journal=True):
        return {
            "success": True,
            "status": "NO_BET",
            "primary_pick": {"status": "NO_BET"},
            "candidates": [{
                "market": "1X2",
                "selection": "Home win",
                "model_probability": 0.51,
                "odds": 2.10,
                "bookmaker": "PARI",
                "odds_source": "API-Football",
            }],
        }

    journal_calls = []

    def fake_record(reports, *, data_source=None, mode="PREMATCH"):
        journal_calls.append({
            "reports": reports,
            "data_source": data_source,
            "mode": mode,
        })
        return {"enabled": True, "recorded": len(reports)}

    monkeypatch.setattr(scanner, "api_request", fake_api)
    monkeypatch.setattr(scanner, "_predict_match_bet", fake_predict)
    monkeypatch.setattr(scanner, "record_scan_reports", fake_record)

    result = await scanner.scan_best_bets(
        scan_date="2026-12-10", days_ahead=1, max_fixtures=1
    )

    assert result["success"] is True
    assert result["journal"] == {"enabled": True, "recorded": 1}
    assert len(journal_calls) == 1
    call = journal_calls[0]
    assert call["data_source"] == "api-football"
    assert call["mode"] == "PREMATCH"
    assert call["reports"][0]["fixture"]["id"] == 901
    assert call["reports"][0]["candidates"][0]["bookmaker"] == "PARI"


@pytest.mark.asyncio
async def test_fallback_scan_persists_probability_only_reports(monkeypatch):
    import tools.scanner as scanner

    async def fake_api(_endpoint, _params):
        return {"success": False, "error": "Provider unavailable", "data": []}

    form = {
        "available": True,
        "matches_played": 6,
        "average_goals_scored": 1.5,
        "average_goals_conceded": 1.0,
        "form": "WWDLW",
        "matches": [],
    }

    async def fake_fallback(*_args, **_kwargs):
        return {
            "success": True,
            "source": "open-matchday",
            "fixtures_found_in_window": 1,
            "fixtures": [{
                "fixture": {
                    "id": "open-matchday:39:901",
                    "teams": {"home_name": "Arsenal", "away_name": "Chelsea"},
                },
                "home_form": form,
                "away_form": form,
                "home_venue_form": form,
                "away_venue_form": form,
                "model_home_form": form,
                "model_away_form": form,
            }],
            "data_limitations": ["No bookmaker odds"],
        }

    journal_calls = []

    def fake_record(reports, *, data_source=None, mode="PREMATCH"):
        journal_calls.append((reports, data_source, mode))
        return {"enabled": True, "recorded": len(reports)}

    monkeypatch.setattr(scanner, "api_request", fake_api)
    monkeypatch.setattr(scanner, "fetch_open_matchday_scan", fake_fallback)
    monkeypatch.setattr(scanner, "record_scan_reports", fake_record)

    result = await scanner.scan_best_bets(
        scan_date="2026-12-10", days_ahead=1, max_fixtures=1
    )

    assert result["success"] is True
    assert result["journal"]["recorded"] == 1
    assert len(journal_calls) == 1
    reports, data_source, mode = journal_calls[0]
    assert data_source == "open-matchday"
    assert mode == "PREMATCH"
    assert reports[0]["fixture"]["id"] == "open-matchday:39:901"
    assert reports[0]["odds_available"] is False
    assert reports[0]["forecast"]["available"] is True
    assert all(
        candidate.get("odds") is None
        for candidate in reports[0]["forecast_candidates"]
    )


@pytest.mark.asyncio
async def test_scan_writes_real_snapshot_and_odds_to_isolated_sqlite_journal(
    monkeypatch, tmp_path
):
    import tools.scanner as scanner
    from tools.prediction_journal import (
        get_prediction_journal_status,
        list_prediction_journal,
    )

    monkeypatch.setenv(
        "PREDICTION_JOURNAL_DB_PATH", str(tmp_path / "scan-journal.sqlite3")
    )
    monkeypatch.delenv("PREDICTION_JOURNAL_DATABASE_URL", raising=False)
    monkeypatch.delenv("DATABASE_URL", raising=False)

    async def fake_api(_endpoint, _params):
        return {
            "success": True,
            "rate_limit_remaining": 80,
            "data": [{
                "fixture": {
                    "id": 902,
                    "date": "2026-12-11T18:00:00+00:00",
                    "status": {"short": "NS"},
                },
                "league": {"id": 39, "name": "Premier League", "season": 2026},
                "teams": {
                    "home": {"name": "Arsenal"},
                    "away": {"name": "Chelsea"},
                },
            }],
        }

    async def fake_predict(_fixture_id, *, record_to_journal=True):
        return {
            "success": True,
            "status": "NO_BET",
            "primary_pick": {"status": "NO_BET"},
            "candidates": [{
                "market": "1X2",
                "selection": "Home win",
                "model_probability": 0.51,
                "fair_odds": 1.9608,
                "odds": 2.10,
                "bookmaker": "PARI",
                "odds_source": "API-Football",
            }],
        }

    monkeypatch.setattr(scanner, "api_request", fake_api)
    monkeypatch.setattr(scanner, "_predict_match_bet", fake_predict)

    result = await scanner.scan_best_bets(
        scan_date="2026-12-11", days_ahead=1, max_fixtures=1
    )
    status = await get_prediction_journal_status()
    rows = await list_prediction_journal(limit=10)

    assert result["success"] is True
    assert result["journal"]["enabled"] is True
    assert result["journal"]["recorded"] == 1
    assert status["snapshots"] == 1
    assert status["candidates"] == 1
    assert status["odds_observations"] == 1
    assert rows["count"] == 1
    assert rows["items"][0]["fixture_id"] == "902"
    assert rows["items"][0]["bookmaker"] == "PARI"
    assert rows["items"][0]["initial_odds"] == 2.10


@pytest.mark.asyncio
async def test_open_matchday_scan_reuses_one_odds_request_per_league(monkeypatch):
    import tools.scanner as scanner

    form = {
        "available": True, "matches_played": 8,
        "average_goals_scored": 1.5, "average_goals_conceded": 1.0,
        "form": "WWDLW", "matches": [],
    }
    entries = []
    for home, away in (("Arsenal", "Chelsea"), ("Liverpool", "Everton")):
        entries.append({
            "fixture": {
                "id": f"open-matchday:39:{home}:{away}",
                "date": "2026-12-06T16:30:00",
                "league": {"id": 39, "name": "Premier League"},
                "teams": {"home": {"name": home}, "away": {"name": away}},
            },
            "home_form": form, "away_form": form,
            "home_venue_form": form, "away_venue_form": form,
            "model_home_form": form, "model_away_form": form,
        })

    async def fake_api(_endpoint, _params):
        return {"success": False, "error": "API-Football unavailable", "data": []}

    async def fake_fallback(*_args, **_kwargs):
        return {
            "success": True, "source": "open-matchday",
            "fixtures_found_in_window": 2, "fixtures": entries,
            "data_limitations": ["Daily snapshot; no xG."],
        }

    provider_calls = []
    shared_response = {
        "success": True,
        "retrieved_at": "2026-12-04T12:00:00+00:00",
        "quota": {"remaining": 498, "used": 2, "last_cost": 2},
        "data": [],
    }

    async def fake_provider(sport_key, *, regions, markets):
        provider_calls.append((sport_key, regions, markets))
        return shared_response

    seen_responses = []

    async def fake_prediction(entry, *, odds_response=None, record_to_journal=True):
        assert record_to_journal is False
        seen_responses.append(odds_response)
        return {
            "success": True,
            "status": "INSUFFICIENT_DATA",
            "fixture": entry["fixture"],
            "forecast": {"available": True, "candidates": []},
            "primary_pick": None,
            "candidates": [],
            "odds_available": False,
            "match_analysis": {"model_inputs": {}},
        }

    monkeypatch.setattr(scanner, "api_request", fake_api)
    monkeypatch.setattr(scanner, "fetch_open_matchday_scan", fake_fallback)
    monkeypatch.setattr(scanner, "get_the_odds_api_soccer_odds", fake_provider)
    monkeypatch.setattr(scanner, "predict_open_matchday_entry", fake_prediction)
    monkeypatch.setattr(scanner, "record_scan_reports", lambda *_args, **_kwargs: {
        "enabled": False, "recorded": 0
    })

    result = await scan_best_bets(
        scan_date="2026-12-06", days_ahead=1, league_id=39, max_fixtures=2
    )

    assert result["success"] is True
    assert result["fixtures_analyzed"] == 2
    assert result["odds_provider_usage"]["requests"] == 1
    assert result["odds_provider_usage"]["credits_reported"] == 2
    assert provider_calls == [("soccer_epl", "eu", "h2h,totals")]
    assert seen_responses == [shared_response, shared_response]
    assert result["best_opportunity"] is None
