"""Tests for bookmaker-consistent odds extraction and bet recommendation."""

import pytest

from tools.recommendation import (
    extract_best_prices,
    extract_the_odds_api_prices,
    match_odds_api_event_to_open_matchday_fixture,
    predict_match_bet,
)


def test_extract_best_prices_and_no_vig_are_bookmaker_consistent():
    response = {
        "success": True,
        "retrieved_at": "2026-11-10T12:00:00+00:00",
        "data": [{
            "update": "2026-11-10T11:59:00+00:00",
            "bookmakers": [
                {"name": "Book A", "bets": [
                    {"name": "Match Winner", "values": [
                        {"value": "Home", "odd": "2.00"},
                        {"value": "Draw", "odd": "3.10"},
                        {"value": "Away", "odd": "3.80"},
                    ]},
                    {"name": "Goals Over/Under", "values": [
                        {"value": "Over 2.5", "odd": "1.80"},
                        {"value": "Under 2.5", "odd": "2.00"},
                    ]},
                    {"name": "Both Teams Score", "values": [
                        {"value": "Yes", "odd": "1.75"},
                        {"value": "No", "odd": "2.10"},
                    ]},
                ]},
                {"name": "Book B", "bets": [
                    {"name": "Match Winner", "values": [
                        {"value": "Home", "odd": "2.12"},
                        {"value": "Draw", "odd": "3.20"},
                        {"value": "Away", "odd": "3.60"},
                    ]},
                    {"name": "Goals Over/Under", "values": [
                        {"value": "Over 2.5", "odd": "1.90"},
                        {"value": "Under 2.5", "odd": "1.95"},
                    ]},
                ]},
            ],
        }],
    }

    prices = extract_best_prices(response)
    home_sum = (1 / 2.12) + (1 / 3.20) + (1 / 3.60)
    assert prices["home_win"]["odds"] == 2.12
    assert prices["home_win"]["bookmaker"] == "Book B"
    assert prices["home_win"]["no_vig_probability"] == pytest.approx((1 / 2.12) / home_sum, abs=1e-6)
    assert prices["home_win"]["overround"] == pytest.approx(home_sum - 1, abs=1e-6)
    assert prices["home_win"]["provider_updated_at"] == "2026-11-10T11:59:00+00:00"
    assert prices["home_win"]["odds_observed_at"] == "2026-11-10T12:00:00+00:00"
    assert prices["home_win"]["quote_freshness_status"] == "FRESH"
    assert prices["home_win"]["quote_actionable"] is True
    assert prices["over_2_5"]["odds"] == 1.90
    assert prices["over_2_5"]["no_vig_probability"] is not None
    assert prices["btts_yes"]["bookmaker"] == "Book A"
    assert prices["btts_yes"]["no_vig_probability"] is not None




@pytest.mark.asyncio
async def test_match_report_exposes_probabilities_and_separates_most_likely_1x2(monkeypatch):
    import tools.recommendation as recommendation

    async def fake_analysis(_fixture_id):
        return {
            "success": True,
            "fixture": {"id": 123},
            "forecast": {
                "available": True,
                "model": "experimental_poisson_baseline",
                "market_probabilities": {
                    "home_win": 0.34, "draw": 0.27, "away_win": 0.39,
                    "over_2_5": 0.60, "under_2_5": 0.40,
                },
                "goal_rates": {"lambda_home": 1.2, "lambda_away": 1.3},
                "candidates": [
                    {"market": "1X2", "selection": "Home win", "model_probability": 0.34},
                    {"market": "1X2", "selection": "Draw", "model_probability": 0.27},
                    {"market": "1X2", "selection": "Away win", "model_probability": 0.39},
                    {"market": "Total goals 2.5", "selection": "Over 2.5", "model_probability": 0.60},
                    {"market": "Total goals 2.5", "selection": "Under 2.5", "model_probability": 0.40},
                ],
            },
        }

    async def fake_load_odds(_analysis):
        return {
            "best_prices": {},
            "response": {"success": False, "error": "No odds"},
            "source": "The Odds API",
            "fallback_reason": None,
            "provider_match": {"status": "NOT_FOUND"},
            "provider_quota": None,
            "rate_limit_remaining": None,
        }

    monkeypatch.setattr(recommendation, "analyze_match", fake_analysis)
    monkeypatch.setattr(recommendation, "_load_fixture_odds", fake_load_odds)

    result = await recommendation._predict_match_bet(123, record_to_journal=False)

    assert result["forecast_diagnostics"]["market_probabilities"]["away_win"] == 0.39
    assert result["forecast_diagnostics"]["goal_rates"]["lambda_home"] == 1.2
    assert result["forecast_diagnostics"]["probability_uncertainty"]["available"] is False
    assert result["most_likely_outcome"]["selection"] == "Away win"
    assert result["most_likely_market"]["selection"] == "Over 2.5"
    assert result["most_likely_market"]["market"] == "Total goals 2.5"




@pytest.mark.asyncio
async def test_open_matchday_keeps_fair_odds_for_unpriced_btts_after_evaluation(monkeypatch):
    import tools.recommendation as recommendation

    def fake_forecast(*_args, **_kwargs):
        return {
            "available": True,
            "model": "opponent_adjusted_time_weighted_poisson_v3",
            "goal_rates": {"lambda_home": 1.2, "lambda_away": 1.1},
            "market_probabilities": {"btts_yes": 0.522061, "btts_no": 0.477939},
            "candidates": [
                {
                    "market": "Both teams to score",
                    "selection": "Yes",
                    "model_probability": 0.522061,
                    "fair_odds": None,
                    "odds": None,
                },
                {
                    "market": "Both teams to score",
                    "selection": "No",
                    "model_probability": 0.477939,
                    "fair_odds": None,
                    "odds": None,
                },
            ],
        }

    monkeypatch.setattr(recommendation, "forecast_from_recent_form", fake_forecast)
    entry = {
        "fixture": {
            "id": "test-fixture",
            "date": "2026-12-12T18:00:00+00:00",
            "league": {"id": 39, "name": "Premier League"},
            "teams": {
                "home": {"name": "Home FC"},
                "away": {"name": "Away FC"},
            },
        },
        "home_form": {},
        "away_form": {},
        "model_home_form": {},
        "model_away_form": {},
    }

    result = await recommendation.predict_open_matchday_entry(
        entry,
        odds_response={"success": False, "error": "mocked; no live provider call", "data": []},
        record_to_journal=False,
    )

    yes = next(
        item for item in result["candidates"]
        if item["market"] == "Both teams to score" and item["selection"] == "Yes"
    )
    no = next(
        item for item in result["candidates"]
        if item["market"] == "Both teams to score" and item["selection"] == "No"
    )
    assert yes["fair_odds"] == 1.9155
    assert no["fair_odds"] == 2.0923
    assert yes["status"] == "INSUFFICIENT_DATA"
    assert no["status"] == "INSUFFICIENT_DATA"
    assert result["journal_recorded"] is False
    assert result["journal_write_status"]["skipped"] is True


def test_no_vig_is_not_synthesized_from_different_bookmakers():
    response = {
        "success": True,
        "data": [{
            "bookmakers": [
                {"name": "Book A", "bets": [{"name": "Match Winner", "values": [
                    {"value": "Home", "odd": "2.00"}, {"value": "Draw", "odd": "3.10"},
                ]}]},
                {"name": "Book B", "bets": [{"name": "Match Winner", "values": [
                    {"value": "Away", "odd": "3.80"},
                ]}]},
            ],
        }],
    }
    prices = extract_best_prices(response)
    assert prices["home_win"]["no_vig_probability"] is None
    assert prices["draw"]["no_vig_probability"] is None
    assert prices["away_win"]["no_vig_probability"] is None
    assert prices["home_win"]["market_complete"] is False


def test_incomplete_or_failed_odds_response_returns_empty_or_unpriced_data():
    assert extract_best_prices({"success": False, "error": "unavailable"}) == {}
    assert extract_best_prices({"success": True, "data": []}) == {}


@pytest.mark.asyncio
async def test_predict_match_bet_keeps_candidates_when_odds_unavailable(monkeypatch):
    import tools.recommendation as recommendation

    async def fake_analysis(_fixture_id):
        return {
            "success": True,
            "fixture": {"id": 123},
            "analysis_status": "DATA_COLLECTION_WITH_FORM",
            "recent_form": {"home": {"form": "WWDLW"}, "away": {"form": "LDWLW"}},
            "head_to_head": {"available": True, "matches_played": 3},
            "injuries": {"available": True, "count": 1},
            "season_statistics": {"home": {"available": False}},
            "data_limitations": ["Test limitation"],
            "forecast": {
                "available": True,
                "model": "experimental_poisson_baseline",
                "candidates": [
                    {"market": "1X2", "selection": "Home win", "model_probability": 0.55},
                    {"market": "Total goals 2.5", "selection": "Over 2.5", "model_probability": 0.60},
                ],
            },
        }

    async def fake_odds(_endpoint, _params):
        return {"success": False, "error": "Odds unavailable", "data": []}

    monkeypatch.setattr(recommendation, "analyze_match", fake_analysis)
    monkeypatch.setattr(recommendation, "api_request", fake_odds)

    result = await predict_match_bet(123)
    assert result["success"] is True
    assert len(result["candidates"]) == 2
    assert result["primary_pick"]["selection"] == "Over 2.5"
    assert result["primary_pick"]["status"] == "INSUFFICIENT_DATA"
    assert result["odds_available"] is False
    assert result["model_validated"] is False
    assert result["match_analysis"]["recent_form"]["home"]["form"] == "WWDLW"
    assert result["match_analysis"]["head_to_head"]["matches_played"] == 3
    assert result["match_analysis"]["injuries"]["count"] == 1


@pytest.mark.asyncio
async def test_predict_match_bet_keeps_unvalidated_ev_as_lean_and_edge_is_explicit(monkeypatch):
    import tools.recommendation as recommendation

    async def fake_analysis(_fixture_id):
        return {
            "success": True,
            "fixture": {"id": 123},
            "forecast": {
                "available": True,
                "model": "experimental_poisson_baseline",
                "candidates": [
                    {"market": "1X2", "selection": "Home win", "model_probability": 0.60},
                ],
            },
        }

    async def fake_odds(_endpoint, _params):
        return {
            "success": True,
            "retrieved_at": "2026-11-10T12:00:00+00:00",
            "data": [{
                "update": "2026-11-10T11:59:00+00:00",
                "bookmakers": [{
                    "name": "Book A",
                    "bets": [{
                        "name": "Match Winner",
                        "values": [
                            {"value": "Home", "odd": "2.00"},
                            {"value": "Draw", "odd": "3.20"},
                            {"value": "Away", "odd": "3.80"},
                        ],
                    }],
                }],
            }],
        }

    monkeypatch.setattr(recommendation, "analyze_match", fake_analysis)
    monkeypatch.setattr(recommendation, "api_request", fake_odds)

    result = await predict_match_bet(123)
    pick = result["primary_pick"]
    assert pick["odds"] == 2.0
    assert pick["bookmaker"] == "Book A"
    assert pick["expected_value"] == 0.2
    assert pick["no_vig_probability"] is not None
    assert pick["edge"] > 0
    assert pick["provider_updated_at"] == "2026-11-10T11:59:00+00:00"
    assert pick["odds_observed_at"] == "2026-11-10T12:00:00+00:00"
    assert pick["status"] == "LEAN"
    assert pick["status"] != "VALUE_BET"
    assert result["most_likely_outcome"]["selection"] == "Home win"


def test_api_football_fallback_allowlist_is_exact_and_provider_neutral():
    response = {
        "success": True,
        "data": [{
            "bookmakers": [
                {"name": "OtherBook", "bets": [{"name": "Match Winner", "values": [
                    {"value": "Home", "odd": "1.90"},
                    {"value": "Draw", "odd": "3.30"},
                    {"value": "Away", "odd": "4.10"},
                ]}]},
                {"name": "Book A", "bets": [{"name": "Match Winner", "values": [
                    {"value": "Home", "odd": "2.00"},
                    {"value": "Draw", "odd": "3.20"},
                    {"value": "Away", "odd": "3.80"},
                ]}]},
            ],
        }],
    }
    prices = extract_best_prices(response, allowed_bookmakers={"Book A"})
    assert prices["home_win"]["odds"] == 2.00
    assert prices["home_win"]["bookmaker"] == "Book A"
    assert prices["home_win"]["bookmaker_policy"] == "BEST_AVAILABLE"


def test_api_football_fallback_does_not_match_bookmaker_prefixes():
    response = {
        "success": True,
        "data": [{
            "bookmakers": [{
                "name": "Book A Exchange",
                "bets": [{"name": "Match Winner", "values": [
                    {"value": "Home", "odd": "2.00"},
                    {"value": "Draw", "odd": "3.20"},
                    {"value": "Away", "odd": "3.80"},
                ]}],
            }],
        }],
    }
    assert extract_best_prices(response, allowed_bookmakers={"Book A"}) == {}



def test_open_matchday_matches_verified_provider_alias_athletic_bilbao():
    fixture = {
        "id": "open-matchday:140:2026-12-09:Athletic Club:Real Madrid",
        "date": "2026-12-09T20:00:00",
        "teams": {
            "home": {"name": "Athletic Club"},
            "away": {"name": "Real Madrid"},
        },
    }
    event = {
        "id": "odds-event-1",
        "home_team": "Athletic Bilbao",
        "away_team": "Real Madrid",
        "commence_time": "2026-12-09T20:00:00Z",
    }

    result = match_odds_api_event_to_open_matchday_fixture(event, fixture)

    assert result["status"] == "MATCHED"


def test_open_matchday_alias_is_used_for_market_outcome_mapping():
    fixture = {
        "id": "fixture-1",
        "date": "2026-12-09T20:00:00",
        "teams": {
            "home": {"name": "Athletic Club"},
            "away": {"name": "Real Madrid"},
        },
    }
    response = {
        "success": True,
        "retrieved_at": "2026-12-08T05:07:49Z",
        "data": [{
            "id": "odds-event-1",
            "home_team": "Athletic Bilbao",
            "away_team": "Real Madrid",
            "commence_time": "2026-12-09T20:00:00Z",
            "bookmakers": [{
                "key": "testbook",
                "title": "TestBook",
                "markets": [{
                    "key": "h2h",
                    "outcomes": [
                        {"name": "Athletic Bilbao", "price": 2.10},
                        {"name": "Real Madrid", "price": 3.40},
                        {"name": "Draw", "price": 3.20},
                    ],
                }],
            }],
        }],
    }

    prices, match = extract_the_odds_api_prices(response, fixture)

    assert match["status"] == "MATCHED"
    assert prices["home_win"]["odds"] == 2.10
    assert prices["home_win"]["bookmaker"] == "TestBook"


def test_open_matchday_alias_does_not_allow_home_away_swap():
    fixture = {
        "date": "2026-12-09T20:00:00",
        "teams": {
            "home": {"name": "Athletic Club"},
            "away": {"name": "Real Madrid"},
        },
    }
    event = {
        "home_team": "Real Madrid",
        "away_team": "Athletic Bilbao",
        "commence_time": "2026-12-09T20:00:00Z",
    }

    result = match_odds_api_event_to_open_matchday_fixture(event, fixture)

    assert result["status"] == "NOT_FOUND"



def test_rayo_athletic_open_matchday_kickoff_matches_odds_api_utc_time():
    fixture = {
        "id": "open-matchday:140:2026-12-09:Rayo Vallecano:Athletic Club",
        "date": "2026-12-09T20:00:00+01:00",
        "teams": {
            "home": {"name": "Rayo Vallecano"},
            "away": {"name": "Athletic Club"},
        },
    }
    event = {
        "id": "odds-event-rayo-athletic",
        "home_team": "Rayo Vallecano",
        "away_team": "Athletic Bilbao",
        "commence_time": "2026-12-09T19:00:00Z",
    }

    result = match_odds_api_event_to_open_matchday_fixture(event, fixture)

    assert result["status"] == "MATCHED"
    assert result["date_delta_days"] == 0



def test_odds_provider_event_diagnostics_exclude_prices_and_keys():
    from tools.recommendation import _summarize_odds_provider_events

    event = {
        "id": "event-1",
        "home_team": "Rayo Vallecano",
        "away_team": "Athletic Bilbao",
        "commence_time": "2026-12-09T19:00:00Z",
        "bookmakers": [{"key": "private-market", "markets": [{"price": 2.0}]}],
    }
    result = {"status": "NOT_FOUND", "reason": "team names differ"}

    summary = _summarize_odds_provider_events([event], [(event, result)])

    assert summary == [{
        "event_id": "event-1",
        "home_team": "Rayo Vallecano",
        "away_team": "Athletic Bilbao",
        "commence_time": "2026-12-09T19:00:00Z",
        "match_status": "NOT_FOUND",
    }]



def test_open_matchday_matches_observed_sevilla_fc_provider_spelling():
    fixture = {
        "id": "open-matchday:140:2026-12-11:Elche CF:Sevilla FC",
        "date": "2026-12-11T21:00:00+01:00",
        "teams": {
            "home": {"name": "Elche CF"},
            "away": {"name": "Sevilla FC"},
        },
    }
    event = {
        "id": "odds-event-elche-sevilla",
        "home_team": "Elche CF",
        "away_team": "Sevilla",
        "commence_time": "2026-12-11T20:00:00Z",
    }

    result = match_odds_api_event_to_open_matchday_fixture(event, fixture)

    assert result["status"] == "MATCHED"
    assert result["date_delta_days"] == 0



def test_open_matchday_matches_observed_auxerre_toulouse_provider_spellings():
    fixture = {
        "id": "open-matchday:61:2026-12-11:AJ Auxerre:Toulouse FC",
        "date": "2026-12-11T20:45:00+01:00",
        "teams": {
            "home": {"name": "AJ Auxerre"},
            "away": {"name": "Toulouse FC"},
        },
    }
    event = {
        "id": "odds-event-auxerre-toulouse",
        "home_team": "Auxerre",
        "away_team": "Toulouse",
        "commence_time": "2026-12-11T19:45:00Z",
    }

    result = match_odds_api_event_to_open_matchday_fixture(event, fixture)

    assert result["status"] == "MATCHED"
    assert result["date_delta_days"] == 0


@pytest.mark.asyncio
async def test_insufficient_model_data_persists_quote_only_observations(monkeypatch):
    import tools.recommendation as recommendation

    async def fake_analysis(_fixture_id):
        return {
            "success": True,
            "fixture": {
                "id": 456,
                "date": "2026-12-12T18:00:00+00:00",
                "league": {"id": 39, "name": "Premier League"},
                "teams": {
                    "home": {"id": 1, "name": "Home FC"},
                    "away": {"id": 2, "name": "Away FC"},
                },
            },
            "analysis_status": "PARTIAL_DATA_COLLECTION",
            "forecast": {"available": False, "reason": "Not enough completed matches."},
            "data_source": "api-football",
        }

    async def fake_load_odds(_analysis):
        return {
            "best_prices": {
                "home_win": {
                    "market": "1X2", "selection": "Home win", "odds": 2.15,
                    "bookmaker": "ExampleBook", "odds_source": "The Odds API",
                    "odds_observed_at": "2026-12-08T07:00:00+00:00",
                    "provider_updated_at": "2026-12-08T06:59:00+00:00",
                    "implied_probability": 1 / 2.15, "no_vig_probability": 0.44,
                    "market_complete": True,
                }
            },
            "response": {"success": True, "retrieved_at": "2026-12-08T07:00:00+00:00"},
            "source": "The Odds API",
            "fallback_reason": None,
            "provider_match": {"status": "MATCHED"},
            "provider_quota": {"requests_used": 1},
            "rate_limit_remaining": 100,
        }

    journal_calls = []

    def fake_record(reports, **kwargs):
        journal_calls.append((reports, kwargs))
        return {"enabled": True, "recorded": 1}

    monkeypatch.setattr(recommendation, "analyze_match", fake_analysis)
    monkeypatch.setattr(recommendation, "_load_fixture_odds", fake_load_odds)
    monkeypatch.setattr(recommendation, "record_scan_reports", fake_record)

    result = await recommendation.predict_match_bet(456)

    assert result["status"] == "INSUFFICIENT_DATA"
    assert result["primary_pick"] is None
    assert result["journal_recorded"] is True
    assert result["journal_write_status"]["recorded"] == 1
    assert len(journal_calls) == 1
    saved_report = journal_calls[0][0][0]
    assert saved_report["status"] == "INSUFFICIENT_DATA"
    assert len(saved_report["candidates"]) == 1
    quote = saved_report["candidates"][0]
    assert quote["quote_only"] is True
    assert quote["selection"] == "Home win"
    assert quote["odds"] == 2.15
    assert quote["bookmaker"] == "ExampleBook"
    assert quote["model_probability"] is None
    assert quote["fair_odds"] is None
    assert quote["status"] == "INSUFFICIENT_DATA"


@pytest.mark.asyncio
async def test_open_matchday_fetches_and_journals_odds_when_model_data_is_insufficient(monkeypatch):
    import tools.recommendation as recommendation

    def unavailable_forecast(*_args, **_kwargs):
        return {
            "available": False,
            "reason": "Not enough completed matches for a reliable estimate.",
            "candidates": [],
        }

    journal_calls = []

    def fake_record(reports, **kwargs):
        journal_calls.append((reports, kwargs))
        return {"enabled": True, "recorded": 1}

    monkeypatch.setattr(recommendation, "forecast_from_recent_form", unavailable_forecast)
    monkeypatch.setattr(recommendation, "record_scan_reports", fake_record)

    entry = {
        "fixture": {
            "id": "open-matchday:39:2026-12-10:Home FC:Away FC",
            "date": "2026-12-10T20:00:00+00:00",
            "league": {"id": 39, "name": "Premier League"},
            "teams": {"home": {"name": "Home FC"}, "away": {"name": "Away FC"}},
        },
        "home_form": {"available": False},
        "away_form": {"available": False},
    }
    odds_response = {
        "success": True,
        "retrieved_at": "2026-12-08T07:00:00+00:00",
        "quota": {"requests_used": 1},
        "data": [{
            "id": "odds-event-456",
            "home_team": "Home FC",
            "away_team": "Away FC",
            "commence_time": "2026-12-10T20:00:00+00:00",
            "bookmakers": [{
                "key": "examplebook",
                "title": "ExampleBook",
                "markets": [{
                    "key": "h2h",
                    "outcomes": [
                        {"name": "Home FC", "price": 2.15},
                        {"name": "Draw", "price": 3.25},
                        {"name": "Away FC", "price": 3.50},
                    ],
                }],
            }],
        }],
    }

    result = await recommendation.predict_open_matchday_entry(
        entry, odds_response=odds_response, record_to_journal=True
    )

    assert result["success"] is True
    assert result["status"] == "INSUFFICIENT_DATA"
    assert result["primary_pick"] is None
    assert result["odds_available"] is True
    assert len(result["available_odds"]) == 3
    assert result["journal_recorded"] is True
    assert len(journal_calls) == 1
    saved_report = journal_calls[0][0][0]
    assert saved_report["status"] == "INSUFFICIENT_DATA"
    assert len(saved_report["candidates"]) == 3
    assert all(item["quote_only"] for item in saved_report["candidates"])
    assert all(item["model_probability"] is None for item in saved_report["candidates"])
    assert all(item["fair_odds"] is None for item in saved_report["candidates"])
    assert all(item["odds_source"] == "The Odds API" for item in saved_report["candidates"])


@pytest.mark.parametrize(
    ("open_matchday_name", "odds_api_name"),
    [
        ("Man City", "Manchester City"),
        ("Man Utd", "Manchester United"),
        ("Paris", "Paris Saint-Germain"),
        ("Leipzig", "RB Leipzig"),
        ("Bayern München", "Bayern Munich"),
    ],
)
def test_champions_league_provider_team_aliases_match_odds_api(open_matchday_name, odds_api_name):
    fixture = {
        "date": "2026-12-08T21:00:00+01:00",
        "teams": {
            "home": {"name": "Barcelona"},
            "away": {"name": open_matchday_name},
        },
    }
    event = {
        "id": "ucl-event",
        "commence_time": "2026-12-08T20:00:00Z",
        "home_team": "Barcelona",
        "away_team": odds_api_name,
    }

    result = match_odds_api_event_to_open_matchday_fixture(event, fixture)

    assert result["status"] == "MATCHED"


@pytest.mark.parametrize(
    ("fixture_home", "event_home", "fixture_away", "event_away"),
    [
        ("Villarreal", "Villarreal CF", "Sabah", "Sabah FK"),
        ("Roma", "AS Roma", "Sporting CP", "Sporting Lisbon"),
        ("Viking", "Viking FK", "Feyenoord", "Feyenoord Rotterdam"),
    ],
)
def test_ucl_odds_api_aliases_match_and_map_market_outcomes(
    fixture_home, event_home, fixture_away, event_away
):
    fixture = {
        "id": "ucl-alias-fixture",
        "date": "2026-12-08T20:00:00Z",
        "teams": {
            "home": {"name": fixture_home},
            "away": {"name": fixture_away},
        },
    }
    event = {
        "id": "ucl-alias-event",
        "home_team": event_home,
        "away_team": event_away,
        "commence_time": "2026-12-08T20:00:00Z",
        "bookmakers": [{
            "key": "testbook",
            "title": "TestBook",
            "markets": [{
                "key": "h2h",
                "last_update": "2026-12-08T07:34:00Z",
                "outcomes": [
                    {"name": event_home, "price": 2.10},
                    {"name": event_away, "price": 3.40},
                    {"name": "Draw", "price": 3.20},
                ],
            }],
        }],
    }
    response = {
        "success": True,
        "retrieved_at": "2026-12-08T07:35:00Z",
        "data": [event],
    }

    result = match_odds_api_event_to_open_matchday_fixture(event, fixture)
    prices, strict_match = extract_the_odds_api_prices(response, fixture)

    assert result["status"] == "MATCHED"
    assert strict_match["status"] == "MATCHED"
    assert prices["home_win"]["odds"] == 2.10
    assert prices["away_win"]["odds"] == 3.40
    assert prices["draw"]["odds"] == 3.20
    assert prices["home_win"]["quote_freshness_status"] == "FRESH"
    assert prices["home_win"]["quote_freshness_age_seconds"] == 60.0


@pytest.mark.asyncio
async def test_ucl_forecast_matches_xg_venue_scope_to_goals_form(monkeypatch):
    import tools.recommendation as recommendation

    monkeypatch.setenv("PITCHAPI_API_KEY", "test-key")

    async def fake_xg(*args, **kwargs):
        return {
            "success": True, "status": "OK", "provider": "PitchAPI",
            "teams": {
                "home": {"recent_matches": [
                    {"date": "2026-11-01", "venue": "home", "xg_for": 1.0, "xg_against": 0.5},
                    {"date": "2026-11-02", "venue": "away", "xg_for": 9.0, "xg_against": 9.0},
                    {"date": "2026-11-05", "venue": "home", "xg_for": 1.5, "xg_against": 0.6},
                    {"date": "2026-11-08", "venue": "away", "xg_for": 8.0, "xg_against": 8.0},
                    {"date": "2026-11-12", "venue": "home", "xg_for": 2.0, "xg_against": 0.7},
                ]},
                "away": {"recent_matches": [
                    {"date": "2026-11-01", "venue": "away", "xg_for": 0.7, "xg_against": 1.5},
                    {"date": "2026-11-02", "venue": "home", "xg_for": 8.0, "xg_against": 8.0},
                    {"date": "2026-11-05", "venue": "away", "xg_for": 0.8, "xg_against": 1.4},
                    {"date": "2026-11-08", "venue": "home", "xg_for": 9.0, "xg_against": 9.0},
                    {"date": "2026-11-12", "venue": "away", "xg_for": 0.9, "xg_against": 1.3},
                ]},
            },
            "data_quality": {"matches_with_shots": 10},
        }

    monkeypatch.setattr(recommendation, "_fetch_team_xg_form", fake_xg)
    fixture = {
        "fixture": {
            "id": "ucl-venue-xg-test", "date": "2026-12-08T20:00:00+00:00",
            "league": {"id": 2, "name": "UEFA Champions League"},
            "teams": {"home": {"name": "Barcelona"}, "away": {"name": "Manchester City"}},
        },
        "home_form": {"available": True, "matches_played": 5, "average_goals_scored": 1.4,
                      "average_goals_conceded": 0.8, "matches": []},
        "away_form": {"available": True, "matches_played": 5, "average_goals_scored": 1.1,
                      "average_goals_conceded": 1.2, "matches": []},
        "model_home_form": {"available": True, "matches_played": 3, "venue_filter": "home",
                            "venue_specific": True, "average_goals_scored": 1.4,
                            "average_goals_conceded": 0.8, "matches": []},
        "model_away_form": {"available": True, "matches_played": 3, "venue_filter": "away",
                            "venue_specific": True, "average_goals_scored": 1.1,
                            "average_goals_conceded": 1.2, "matches": []},
    }
    report = await recommendation.predict_open_matchday_entry(
        fixture, odds_response={"success": False, "error": "mocked no odds"},
        record_to_journal=False,
    )
    rates = report["forecast"]["goal_rates"]
    assert rates["xg_form_used"] is True
    assert rates["xg_matches_home"] == 3
    assert rates["xg_matches_away"] == 3
    assert rates["xg_venue_filter_home"] == "home"
    assert rates["xg_venue_filter_away"] == "away"
    assert report["journal_recorded"] is False


@pytest.mark.asyncio
async def test_ucl_forecast_uses_pitchapi_xg_when_coverage_is_sufficient(monkeypatch):
    import tools.recommendation as recommendation

    monkeypatch.setenv("PITCHAPI_API_KEY", "test-key")

    async def fake_xg(league_name, home_team, away_team, **kwargs):
        assert league_name == "Champions League"
        assert home_team == "Barcelona"
        assert away_team == "Manchester City"
        return {
            "success": True,
            "status": "OK",
            "provider": "PitchAPI",
            "teams": {
                "home": {
                    "sample_size": 5,
                    "recent_matches": [
                        {"date": f"2026-11-{day:02d}", "xg_for": 2.0, "xg_against": 0.6}
                        for day in (1, 5, 9, 13, 17)
                    ],
                },
                "away": {
                    "sample_size": 5,
                    "recent_matches": [
                        {"date": f"2026-11-{day:02d}", "xg_for": 0.7, "xg_against": 1.8}
                        for day in (2, 6, 10, 14, 18)
                    ],
                },
            },
            "data_quality": {"matches_with_shots": 10},
        }

    monkeypatch.setattr(recommendation, "_fetch_team_xg_form", fake_xg)
    entry = {
        "fixture": {
            "id": "ucl-test-fixture",
            "date": "2026-12-08T20:00:00+00:00",
            "league": {"id": 2, "name": "UEFA Champions League"},
            "teams": {
                "home": {"name": "Barcelona"},
                "away": {"name": "Manchester City"},
            },
        },
        "home_form": {
            "available": True, "matches_played": 5,
            "average_goals_scored": 1.0, "average_goals_conceded": 1.0,
            "matches": [
                {"date": f"2026-11-{day:02d}", "opponent_id": "Opponent", "scored": 1, "conceded": 1}
                for day in (1, 5, 9, 13, 17)
            ],
        },
        "away_form": {
            "available": True, "matches_played": 5,
            "average_goals_scored": 1.0, "average_goals_conceded": 1.0,
            "matches": [
                {"date": f"2026-11-{day:02d}", "opponent_id": "Opponent", "scored": 1, "conceded": 1}
                for day in (2, 6, 10, 14, 18)
            ],
        },
    }

    report = await recommendation.predict_open_matchday_entry(
        entry,
        odds_response={"success": False, "error": "mocked no odds"},
        record_to_journal=False,
    )

    assert report["forecast"]["available"] is True
    assert report["forecast"]["goal_rates"]["xg_form_used"] is True
    assert report["forecast"]["goal_rates"]["method"] == "pitchapi_xg_xga_blended_with_recent_goals_fallback"
    assert report["match_analysis"]["xg"]["available"] is True
    assert report["match_analysis"]["xg"]["used_for_model"] is True
    assert report["xg_provider"]["provider"] == "PitchAPI"
    assert report["journal_recorded"] is False
