"""Tests for provider-hierarchical automatic fixture scanning."""

import pytest

from tools.scanner import scan_best_bets


def _form():
    return {
        "available": True,
        "matches_played": 5,
        "average_goals_scored": 1.6,
        "average_goals_conceded": 1.0,
        "form": "WWDLW",
        "matches": [],
    }


def _entry(event_id, source="Sportradar Soccer API v4", league_id=39):
    home, away = f"Home {event_id}", f"Away {event_id}"
    return {
        "source": source,
        "fixture": {
            "id": f"sr:sport_event:{event_id}" if "sportradar" in source.casefold() else f"open-matchday:{event_id}",
            "date": "2026-12-12T18:00:00+00:00",
            "league": {"id": league_id, "name": "Premier League"},
            "teams": {
                "home": {"name": home},
                "away": {"name": away},
                "home_name": home,
                "away_name": away,
            },
        },
        "home_form": _form(),
        "away_form": _form(),
        "home_venue_form": _form(),
        "away_venue_form": _form(),
        "model_home_form": _form(),
        "model_away_form": _form(),
        "opponent_strengths": {},
        "opponent_strengths_as_of": "2026-12-10",
    }


@pytest.mark.asyncio
async def test_scan_uses_sportradar_and_keeps_no_bet_visible(monkeypatch):
    import tools.scanner as scanner

    entries = [_entry(101), _entry(102)]
    provider_calls = []
    prediction_calls = []
    journal_calls = []
    odds_response = {
        "success": True,
        "retrieved_at": "2026-12-10T12:00:00+00:00",
        "quota": {"remaining": 480, "used": 20, "last_cost": 2},
        "data": [],
    }

    async def fake_scan(league_id, start_date, end_date, max_fixtures):
        assert (league_id, start_date, end_date, max_fixtures) == (
            39, "2026-12-12", "2026-12-12", 5
        )
        return {
            "success": True,
            "source": "Sportradar Soccer API v4",
            "fixtures_found_in_window": 2,
            "fixtures": entries,
            "data_limitations": ["No verified StatZ xG/xGA feed."],
        }

    async def fake_odds(sport_key, *, regions, markets):
        provider_calls.append((sport_key, regions, markets))
        return odds_response

    async def fake_prediction(entry, *, odds_response=None, record_to_journal=True):
        assert record_to_journal is False
        prediction_calls.append((entry["fixture"]["id"], odds_response))
        status = "LEAN" if entry["fixture"]["id"].endswith("101") else "NO_BET"
        pick = {
            "status": status,
            "expected_value": 0.08 if status == "LEAN" else -0.02,
            "model_probability": 0.54,
        }
        return {
            "success": True,
            "status": status,
            "fixture": entry["fixture"],
            "primary_pick": pick,
            "candidates": [{"market": "1X2", "selection": "Home win", **pick}],
            "forecast": {
                "available": True,
                "primary_forecast": {"status": status},
                "candidates": [],
            },
            "match_analysis": {
                "model_inputs": {},
                "recent_form": {"home": {"form": "WWDLW"}},
            },
            "odds_available": True,
        }

    def fake_record(reports, *, data_source=None, mode="PREMATCH"):
        journal_calls.append((reports, data_source, mode))
        return {"enabled": True, "recorded": len(reports)}

    monkeypatch.setattr(scanner, "fetch_open_matchday_scan", fake_scan)
    monkeypatch.setattr(scanner, "get_the_odds_api_soccer_odds", fake_odds)
    monkeypatch.setattr(scanner, "predict_open_matchday_entry", fake_prediction)
    monkeypatch.setattr(scanner, "record_scan_reports", fake_record)

    result = await scan_best_bets(
        scan_date="2026-12-12", days_ahead=1, league_id=39, max_fixtures=5
    )

    assert result["success"] is True
    assert result["status"] == "SCAN_COMPLETED"
    assert result["source"] == "Sportradar Soccer API v4"
    assert result["data_source"] == "sportradar"
    assert result["fixtures_found"] == 2
    assert result["fixtures_analyzed"] == 2
    assert result["odds_provider_usage"]["requests"] == 1
    assert result["odds_provider_usage"]["credits_reported"] == 2
    assert provider_calls == [("soccer_epl", "eu", "h2h,totals")]
    assert len(prediction_calls) == 2
    assert all(call[1] is odds_response for call in prediction_calls)
    assert result["best_opportunity"]["fixture"]["id"] == "sr:sport_event:101"
    assert result["ranked_opportunities"][1]["primary_pick"]["status"] == "NO_BET"
    assert len(result["all_matches"]) == 2
    assert journal_calls[0][1:] == ("sportradar", "PREMATCH")
    assert journal_calls[0][0][0]["source"] == "Sportradar Soccer API v4"


@pytest.mark.asyncio
async def test_scan_uses_open_matchday_only_when_sportradar_key_is_absent(monkeypatch):
    import tools.scanner as scanner

    entry = _entry(201, source="open-matchday")
    journal_calls = []

    async def fake_scan(*_args):
        return {
            "success": True,
            "source": "open-matchday",
            "fallback_reason": "SPORTRADAR_API_KEY_NOT_CONFIGURED",
            "fixtures_found_in_window": 1,
            "fixtures": [entry],
            "data_limitations": ["Daily snapshot; no xG."],
        }

    async def fake_odds(*_args, **_kwargs):
        return {"success": False, "status": "NO_DATA", "data": []}

    async def fake_prediction(_entry, *, odds_response=None, record_to_journal=True):
        assert record_to_journal is False
        return {
            "success": True,
            "status": "INSUFFICIENT_DATA",
            "fixture": _entry["fixture"],
            "primary_pick": None,
            "candidates": [{"market": "1X2", "selection": "Home win", "odds": None}],
            "forecast": {"available": True, "candidates": []},
            "match_analysis": {"model_inputs": {}},
            "odds_available": False,
        }

    def fake_record(reports, *, data_source=None, mode="PREMATCH"):
        journal_calls.append((reports, data_source, mode))
        return {"enabled": True, "recorded": len(reports)}

    monkeypatch.setattr(scanner, "fetch_open_matchday_scan", fake_scan)
    monkeypatch.setattr(scanner, "get_the_odds_api_soccer_odds", fake_odds)
    monkeypatch.setattr(scanner, "predict_open_matchday_entry", fake_prediction)
    monkeypatch.setattr(scanner, "record_scan_reports", fake_record)

    result = await scan_best_bets(
        scan_date="2026-12-12", days_ahead=1, league_id=39, max_fixtures=1
    )

    assert result["success"] is True
    assert result["status"] == "FALLBACK_SCAN_COMPLETED"
    assert result["source"] == "open-matchday"
    assert result["data_source"] == "open-matchday"
    assert result["fallback_reason"] == "SPORTRADAR_API_KEY_NOT_CONFIGURED"
    assert result["best_opportunity"] is None
    assert result["all_matches"][0]["odds_available"] is False
    assert result["all_matches"][0]["forecast"]["available"] is True
    assert journal_calls[0][1] == "open-matchday"


@pytest.mark.asyncio
async def test_scan_propagates_sportradar_failure_without_switching_sources(monkeypatch):
    import tools.scanner as scanner

    calls = []

    async def failed_scan(*_args):
        calls.append("scan")
        return {
            "success": False,
            "status": "RATE_LIMITED",
            "source": "Sportradar Soccer API v4",
            "error": "Sportradar request quota exceeded.",
            "retryable": True,
        }

    async def must_not_call(*_args, **_kwargs):
        raise AssertionError("Odds must not be requested when fixture discovery fails.")

    monkeypatch.setattr(scanner, "fetch_open_matchday_scan", failed_scan)
    monkeypatch.setattr(scanner, "get_the_odds_api_soccer_odds", must_not_call)

    result = await scan_best_bets(
        scan_date="2026-12-12", days_ahead=1, league_id=39
    )

    assert calls == ["scan"]
    assert result["success"] is False
    assert result["status"] == "RATE_LIMITED"
    assert result["source"] == "Sportradar Soccer API v4"
    assert "quota exceeded" in result["error"]


@pytest.mark.asyncio
async def test_scan_validates_limits_before_provider_call(monkeypatch):
    import tools.scanner as scanner

    async def must_not_call(*_args, **_kwargs):
        raise AssertionError("Provider must not be called for invalid scan limits.")

    monkeypatch.setattr(scanner, "fetch_open_matchday_scan", must_not_call)
    result = await scan_best_bets(days_ahead=8)
    assert result["success"] is False
    assert "days_ahead" in result["error"]


@pytest.mark.asyncio
async def test_scan_persists_source_and_bookmaker_observation_to_sqlite_journal(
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
    entry = _entry(301)

    async def fake_scan(*_args):
        return {
            "success": True,
            "source": "Sportradar Soccer API v4",
            "fixtures_found_in_window": 1,
            "fixtures": [entry],
        }

    async def fake_odds(*_args, **_kwargs):
        return {
            "success": True,
            "retrieved_at": "2026-12-10T12:00:00+00:00",
            "quota": {"remaining": 498, "used": 2, "last_cost": 2},
            "data": [],
        }

    async def fake_prediction(_entry, *, odds_response=None, record_to_journal=True):
        assert record_to_journal is False
        candidate = {
            "market": "1X2",
            "selection": "Home win",
            "model_probability": 0.51,
            "fair_odds": 1.9608,
            "odds": 2.10,
            "bookmaker": "Pinnacle",
            "odds_source": "The Odds API",
            "odds_observed_at": "2026-12-10T12:00:00+00:00",
        }
        return {
            "success": True,
            "status": "NO_BET",
            "fixture": _entry["fixture"],
            "primary_pick": {"status": "NO_BET"},
            "candidates": [candidate],
            "forecast": {"available": True, "candidates": [candidate]},
            "match_analysis": {"model_inputs": {}},
            "odds_available": True,
        }

    monkeypatch.setattr(scanner, "fetch_open_matchday_scan", fake_scan)
    monkeypatch.setattr(scanner, "get_the_odds_api_soccer_odds", fake_odds)
    monkeypatch.setattr(scanner, "predict_open_matchday_entry", fake_prediction)

    result = await scan_best_bets(
        scan_date="2026-12-12", days_ahead=1, league_id=39, max_fixtures=1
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
    assert rows["items"][0]["fixture_id"] == "sr:sport_event:301"
    assert rows["items"][0]["bookmaker"] == "Pinnacle"
    assert rows["items"][0]["initial_odds"] == 2.10
    assert rows["items"][0]["data_source"] == "sportradar"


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
