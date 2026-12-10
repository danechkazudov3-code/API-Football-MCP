from __future__ import annotations

import pytest

import tools.recommendation as recommendation


FIXTURE = {
    "id": 987654,
    "date": "2026-12-06T16:30:00+00:00",
    "league": {"id": 39, "name": "Premier League"},
    "teams": {
        "home": {"id": 42, "name": "Arsenal"},
        "away": {"id": 49, "name": "Chelsea"},
    },
}


def _event(*, commence_time: str = "2026-12-06T16:30:00Z") -> dict:
    return {
        "id": "odds-event-1",
        "sport_key": "soccer_epl",
        "commence_time": commence_time,
        "home_team": "Arsenal",
        "away_team": "Chelsea",
        "bookmakers": [
            {
                "key": "book_a",
                "title": "Book A",
                "last_update": "2026-12-06T15:50:00Z",
                "markets": [
                    {
                        "key": "h2h",
                        "last_update": "2026-12-06T15:50:00Z",
                        "outcomes": [
                            {"name": "Arsenal", "price": 2.10},
                            {"name": "Chelsea", "price": 3.40},
                            {"name": "Draw", "price": 3.50},
                        ],
                    },
                    {
                        "key": "totals",
                        "last_update": "2026-12-06T15:50:00Z",
                        "outcomes": [
                            {"name": "Over", "price": 1.90, "point": 2.5},
                            {"name": "Under", "price": 1.95, "point": 2.5},
                            {"name": "Over", "price": 2.40, "point": 3.5},
                            {"name": "Under", "price": 1.55, "point": 3.5},
                        ],
                    },
                ],
            },
            {
                "key": "book_b",
                "title": "Book B",
                "markets": [
                    {
                        "key": "h2h",
                        "outcomes": [
                            {"name": "Arsenal", "price": 2.20},
                            {"name": "Chelsea", "price": 3.30},
                        ],
                    },
                ],
            },
        ],
    }


def test_matches_exact_home_away_and_kickoff_within_tolerance():
    result = recommendation.match_odds_api_event_to_fixture(_event(), FIXTURE)
    assert result["status"] == "MATCHED"
    assert result["fixture_id"] == 987654
    assert result["time_delta_seconds"] == 0


def test_rejects_reversed_or_fuzzy_team_name_match():
    reversed_event = _event()
    reversed_event["home_team"], reversed_event["away_team"] = "Chelsea", "Arsenal"
    assert recommendation.match_odds_api_event_to_fixture(reversed_event, FIXTURE)["status"] == "NOT_FOUND"

    fuzzy_event = _event()
    fuzzy_event["home_team"] = "Arsenal FC"
    assert recommendation.match_odds_api_event_to_fixture(fuzzy_event, FIXTURE)["status"] == "NOT_FOUND"


def test_rejects_kickoff_outside_fifteen_minutes():
    result = recommendation.match_odds_api_event_to_fixture(
        _event(commence_time="2026-12-06T17:00:00Z"), FIXTURE
    )
    assert result["status"] == "TIME_MISMATCH"


def test_extracts_complete_1x2_and_totals_2_5_from_same_bookmaker():
    response = {
        "success": True,
        "retrieved_at": "2026-12-06T15:55:00+00:00",
        "data": [_event()],
    }
    prices, match = recommendation.extract_the_odds_api_prices(response, FIXTURE)

    assert match["status"] == "MATCHED"
    assert prices["home_win"]["bookmaker"] == "Book A"
    assert prices["home_win"]["odds"] == 2.10
    assert prices["home_win"]["market_complete"] is True
    assert prices["home_win"]["odds_source"] == "The Odds API"
    assert prices["home_win"]["provider_event_id"] == "odds-event-1"

    one_x_two_total = sum(
        prices[key]["no_vig_probability"] for key in ("home_win", "draw", "away_win")
    )
    totals_total = prices["over_2_5"]["no_vig_probability"] + prices["under_2_5"]["no_vig_probability"]
    assert one_x_two_total == pytest.approx(1.0)
    assert totals_total == pytest.approx(1.0)
    assert prices["over_2_5"]["odds"] == 1.90
    assert prices["under_2_5"]["odds"] == 1.95
    assert prices["over_2_5"]["market_complete"] is True
    assert prices["home_win"]["bookmaker_policy"] == "BEST_AVAILABLE"


def test_event_matching_failure_returns_no_prices():
    response = {
        "success": True,
        "data": [_event(commence_time="2026-12-06T18:00:00Z")],
    }
    prices, match = recommendation.extract_the_odds_api_prices(response, FIXTURE)
    assert prices == {}
    assert match["status"] == "TIME_MISMATCH"


@pytest.mark.asyncio
async def test_fixture_odds_loader_uses_the_odds_api_first(monkeypatch):
    async def fake_odds(sport_key, *, regions, markets, bookmakers=None):
        assert sport_key == "soccer_epl"
        assert regions == "eu"
        assert markets == "h2h,totals"
        return {
            "success": True,
            "retrieved_at": "2026-12-06T15:55:00+00:00",
            "quota": {"remaining": 493, "used": 7, "last_cost": 2},
            "data": [_event()],
        }

    async def unexpected_api_football(*args, **kwargs):
        raise AssertionError("API-Football fallback must not run when Odds API matched.")

    async def fake_catalogue():
        return {"success": True, "data": [{"key": "soccer_epl", "active": True}],
                "quota": {"remaining": 493, "used": 7, "last_cost": 0}}

    monkeypatch.setattr(recommendation, "get_the_odds_api_soccer_odds", fake_odds)
    monkeypatch.setattr(recommendation, "get_the_odds_api_soccer_sports", fake_catalogue)
    monkeypatch.setattr(recommendation, "api_request", unexpected_api_football)

    result = await recommendation._load_fixture_odds({
        "fixture": FIXTURE,
        "rate_limit_remaining": 77,
    })

    assert result["source"].startswith("The Odds API")
    assert result["best_prices"]["home_win"]["bookmaker"] == "Book A"
    assert result["provider_match"]["status"] == "MATCHED"
    assert result["provider_quota"]["remaining"] == 493


@pytest.mark.asyncio
async def test_fixture_odds_loader_labels_api_football_fallback(monkeypatch):
    async def fake_odds(sport_key, *, regions, markets, bookmakers=None):
        return {
            "success": True,
            "retrieved_at": "2026-12-06T15:55:00+00:00",
            "quota": {"remaining": 491, "used": 9, "last_cost": 2},
            "data": [],
        }

    async def fake_api_football(endpoint, params):
        assert endpoint == "/odds"
        assert params == {"fixture": 987654}
        return {
            "success": True,
            "retrieved_at": "2026-12-06T15:56:00+00:00",
            "rate_limit_remaining": 76,
            "data": [],
        }

    async def fake_catalogue():
        return {"success": True, "data": [{"key": "soccer_epl", "active": True}],
                "quota": {"remaining": 493, "used": 7, "last_cost": 0}}

    monkeypatch.setattr(recommendation, "get_the_odds_api_soccer_odds", fake_odds)
    monkeypatch.setattr(recommendation, "get_the_odds_api_soccer_sports", fake_catalogue)
    monkeypatch.setattr(recommendation, "api_request", fake_api_football)

    result = await recommendation._load_fixture_odds({"fixture": FIXTURE})

    assert result["source"].startswith("API-Football fallback")
    assert result["best_prices"] == {}
    assert result["fallback_reason"] == "No provider event matched teams and kickoff."
    assert result["provider_match"]["status"] == "NOT_FOUND"


@pytest.mark.asyncio
async def test_api_football_recommendation_is_saved_to_journal(monkeypatch):
    fixture = {
        "id": "sr:sport_event:123456",
        "date": "2026-12-06T16:30:00Z",
        "league": {"id": 39, "name": "Premier League", "season": 2026},
        "teams": {
            "home": {"name": "Arsenal"},
            "away": {"name": "Chelsea"},
        },
    }
    analysis = {
        "success": True,
        "fixture": fixture,
        "analysis_status": "AVAILABLE",
        "forecast": {
            "available": True,
            "model": "test-poisson",
            "candidates": [{
                "market": "1X2",
                "selection": "Home win",
                "model_probability": 0.55,
                "fair_odds": 1.818,
                "status": "WATCHLIST",
            }],
        },
    }
    calls = []

    async def fake_analyze(fixture_id):
        assert fixture_id == 123456
        return analysis

    async def fake_load_odds(_analysis):
        return {
            "response": {"success": True, "retrieved_at": "2026-12-06T15:55:00Z"},
            "best_prices": {
                "home_win": {
                    "odds": 2.1,
                    "bookmaker": "Book A",
                    "odds_source": "The Odds API",
                    "provider_updated_at": "2026-12-06T15:50:00Z",
                    "no_vig_probability": 0.5,
                    "market_complete": True,
                }
            },
            "source": "The Odds API",
            "fallback_reason": None,
            "provider_match": {"status": "MATCHED"},
            "provider_quota": {"remaining": 490},
            "rate_limit_remaining": 80,
        }

    def fake_record(reports, *, data_source, mode):
        calls.append((reports, data_source, mode))
        return {"enabled": True, "recorded": 1}

    monkeypatch.setattr(recommendation, "analyze_match", fake_analyze)
    monkeypatch.setattr(recommendation, "_load_fixture_odds", fake_load_odds)
    monkeypatch.setattr(recommendation, "record_scan_reports", fake_record)

    result = await recommendation.predict_match_bet("sr:sport_event:123456")

    assert result["journal_recorded"] is True
    assert result["journal_write_status"]["recorded"] == 1
    assert len(calls) == 1
    assert calls[0][1:] == ("api-football", "PREMATCH")
    assert calls[0][0][0]["model_validated"] is False
    assert calls[0][0][0]["candidates"][0]["odds_source"] == "The Odds API"


def test_flags_best_price_outlier_without_hiding_the_quote():
    event = _event()
    event["bookmakers"].extend([
        {
            "key": "book_c",
            "title": "Book C",
            "markets": [{
                "key": "h2h",
                "outcomes": [
                    {"name": "Arsenal", "price": 2.15},
                    {"name": "Chelsea", "price": 3.35},
                    {"name": "Draw", "price": 3.45},
                ],
            }],
        },
        {
            "key": "book_d",
            "title": "Book D",
            "markets": [{
                "key": "h2h",
                "outcomes": [
                    {"name": "Arsenal", "price": 2.80},
                    {"name": "Chelsea", "price": 2.90},
                    {"name": "Draw", "price": 3.10},
                ],
            }],
        },
    ])
    response = {
        "success": True,
        "retrieved_at": "2026-12-06T15:55:00+00:00",
        "data": [event],
    }

    prices, match = recommendation.extract_the_odds_api_prices(response, FIXTURE)

    assert match["status"] == "MATCHED"
    # Best price remains visible; quality is a review flag, not a hard filter.
    assert prices["home_win"]["odds"] == 2.80
    assert prices["home_win"]["bookmaker"] == "Book D"
    assert prices["home_win"]["quote_quality"] == "POTENTIAL_OUTLIER"
    assert prices["home_win"]["comparison_bookmakers"] == 4
    assert prices["home_win"]["median_market_odds"] == pytest.approx(2.175)
    assert prices["home_win"]["odds_vs_median_pct"] >= 20



def test_extracts_event_specific_soccer_markets_without_cross_bookmaker_no_vig():
    event = _event()
    event["bookmakers"][0]["markets"].extend([
        {"key": "btts", "last_update": "2026-12-06T15:52:00Z", "outcomes": [
            {"name": "Yes", "price": 1.80}, {"name": "No", "price": 2.00},
        ]},
        {"key": "double_chance", "last_update": "2026-12-06T15:52:00Z", "outcomes": [
            {"name": "Home/Draw", "price": 1.30},
            {"name": "Draw/Away", "price": 1.70},
            {"name": "Home/Away", "price": 1.35},
        ]},
        {"key": "team_totals", "last_update": "2026-12-06T15:52:00Z", "outcomes": [
            {"name": "Over", "description": "Arsenal", "price": 1.50, "point": 1.5},
            {"name": "Under", "description": "Arsenal", "price": 2.40, "point": 1.5},
            {"name": "Over", "description": "Chelsea", "price": 2.10, "point": 1.5},
            {"name": "Under", "description": "Chelsea", "price": 1.65, "point": 1.5},
        ]},
        {"key": "alternate_totals", "last_update": "2026-12-06T15:52:00Z", "outcomes": [
            {"name": "Over", "price": 1.40, "point": 1.5},
            {"name": "Under", "price": 2.80, "point": 1.5},
        ]},
        {"key": "alternate_spreads", "last_update": "2026-12-06T15:52:00Z", "outcomes": [
            {"name": "Arsenal", "price": 1.85, "point": -0.5},
            {"name": "Chelsea", "price": 2.05, "point": 0.5},
        ]},
    ])
    response = {"success": True, "retrieved_at": "2026-12-06T15:55:00Z", "data": [event]}
    prices, match = recommendation.extract_the_odds_api_prices(response, FIXTURE)

    assert match["status"] == "MATCHED"
    assert prices["btts_yes"]["odds"] == 1.80
    assert prices["btts_yes"]["market_complete"] is True
    dc_1x = prices["double_chance_1x"]
    dc_x2 = prices["double_chance_x2"]
    dc_12 = prices["double_chance_12"]
    assert dc_1x["no_vig_method"] == "same_bookmaker_double_chance_vs_opposing_1x2_outcome"
    assert dc_1x["no_vig_probability"] == pytest.approx(
        (1 / dc_1x["odds"]) / ((1 / dc_1x["odds"]) + (1 / prices["away_win"]["odds"]))
    )
    assert dc_x2["no_vig_probability"] == pytest.approx(
        (1 / dc_x2["odds"]) / ((1 / dc_x2["odds"]) + (1 / prices["home_win"]["odds"]))
    )
    assert dc_12["no_vig_probability"] == pytest.approx(
        (1 / dc_12["odds"]) / ((1 / dc_12["odds"]) + (1 / prices["draw"]["odds"]))
    )
    assert all(item["market_complete"] for item in (dc_1x, dc_x2, dc_12))
    assert prices["home_team_over_1_5"]["market_complete"] is True
    assert prices["away_team_under_1_5"]["market_complete"] is True
    assert prices["over_1_5"]["market_complete"] is True
    assert prices["asian_home_minus_0_5"]["market_complete"] is True
    assert prices["asian_away_plus_0_5"]["no_vig_probability"] is not None


def test_event_specific_markets_do_not_synthesize_no_vig_across_bookmakers():
    event = _event()
    event["bookmakers"][0]["markets"].append({
        "key": "btts", "outcomes": [{"name": "Yes", "price": 1.8}],
    })
    event["bookmakers"][1]["markets"].append({
        "key": "btts", "outcomes": [{"name": "No", "price": 2.0}],
    })
    prices, _ = recommendation.extract_the_odds_api_prices(
        {"success": True, "data": [event]}, FIXTURE
    )
    assert prices["btts_yes"]["market_complete"] is False
    assert prices["btts_yes"]["no_vig_probability"] is None
    assert prices["btts_no"]["market_complete"] is False
    assert prices["btts_no"]["no_vig_probability"] is None



@pytest.mark.asyncio
async def test_loader_requests_event_markets_only_after_exact_fixture_match(monkeypatch):
    calls = []

    async def fake_featured(sport_key, *, regions, markets, bookmakers=None):
        assert markets == "h2h,totals"
        return {"success": True, "retrieved_at": "2026-12-06T15:55:00Z", "quota": {"remaining": 490},
                "data": [_event()]}

    async def fake_event(sport_key, event_id, *, regions, markets="default", bookmakers=None):
        assert "double_chance" in markets
        assert "spreads" in markets
        calls.append((sport_key, event_id, regions))
        extra = _event()
        extra["bookmakers"] = [{
            "key": "book_a", "title": "Book A",
            "markets": [{"key":"btts","outcomes":[{"name":"Yes","price":1.8},{"name":"No","price":2.0}]}],
        }]
        return {"success": True, "retrieved_at": "2026-12-06T15:56:00Z",
                "quota": {"remaining": 484, "last_cost": 6}, "data": extra}

    async def unexpected_api_football(*args, **kwargs):
        raise AssertionError("API-Football fallback must not run when Odds API matched.")

    async def fake_catalogue():
        return {"success": True, "data": [{"key": "soccer_epl", "active": True}],
                "quota": {"remaining": 493, "used": 7, "last_cost": 0}}

    monkeypatch.setattr(recommendation, "get_the_odds_api_soccer_odds", fake_featured)
    monkeypatch.setattr(recommendation, "get_the_odds_api_soccer_sports", fake_catalogue)
    monkeypatch.setattr(recommendation, "get_the_odds_api_soccer_event_odds", fake_event)
    monkeypatch.setattr(recommendation, "api_request", unexpected_api_football)

    result = await recommendation._load_fixture_odds({"fixture": FIXTURE})
    assert calls == [("soccer_epl", "odds-event-1", "eu")]
    assert result["best_prices"]["btts_yes"]["odds"] == 1.8
    assert result["provider_quota"]["remaining"] == 484
    assert result["provider_match"]["additional_markets_status"] == "AVAILABLE"


@pytest.mark.asyncio
async def test_loader_skips_additional_markets_when_free_quota_is_low(monkeypatch):
    calls = []

    async def fake_featured(*args, **kwargs):
        return {"success": True, "retrieved_at": "2026-12-06T15:55:00Z",
                "quota": {"remaining": 4}, "data": [_event()]}

    async def fake_event(*args, **kwargs):
        calls.append(True)
        raise AssertionError("additional event markets must be skipped below reserve")

    async def fake_catalogue():
        return {"success": True, "data": [{"key": "soccer_epl", "active": True}],
                "quota": {"remaining": 493, "used": 7, "last_cost": 0}}

    monkeypatch.setattr(recommendation, "get_the_odds_api_soccer_odds", fake_featured)
    monkeypatch.setattr(recommendation, "get_the_odds_api_soccer_sports", fake_catalogue)
    monkeypatch.setattr(recommendation, "get_the_odds_api_soccer_event_odds", fake_event)
    result = await recommendation._load_fixture_odds({"fixture": FIXTURE})
    assert calls == []
    assert result["provider_match"]["additional_markets_status"] == "SKIPPED_LOW_QUOTA"
    assert result["best_prices"]["home_win"]["odds"] == 2.10



@pytest.mark.parametrize(
    ("market", "selection", "expected"),
    [
        ("1X2", "Home win", "home_win"),
        ("Double chance", "1X", "double_chance_1x"),
        ("Double chance", "X2", "double_chance_x2"),
        ("Double chance", "12", "double_chance_12"),
        ("Total goals 1.5", "Over 1.5", "over_1_5"),
        ("Total goals 3.5", "Under 3.5", "under_3_5"),
        ("Both teams to score", "Yes", "btts_yes"),
        ("Home team total 1.5", "Over 1.5", "home_team_over_1_5"),
        ("Away team total 2.5", "Under 2.5", "away_team_under_2_5"),
        ("Asian handicap home team -0.5", "Home team -0.5", "asian_home_minus_0_5"),
        ("Asian handicap away team +1.5", "Away team +1.5", "asian_away_plus_1_5"),
        ("European handicap home team -1.0", "Home team -1.0 win", "european_home_minus_1_0_win"),
        ("European handicap away team +1.0", "Away team +1.0 draw", "european_away_plus_1_0_draw"),
    ],
)
def test_candidate_selection_key_maps_expanded_markets(market, selection, expected):
    assert recommendation._candidate_selection_key({
        "market": market,
        "selection": selection,
    }) == expected



def test_double_chance_without_same_bookmaker_1x2_complement_has_no_vig():
    event = _event()
    bookmaker = event["bookmakers"][0]
    bookmaker["markets"] = [
        market for market in bookmaker["markets"] if market.get("key") != "h2h"
    ]
    bookmaker["markets"].append({
        "key": "double_chance",
        "outcomes": [
            {"name": "Home/Draw", "price": 1.30},
            {"name": "Draw/Away", "price": 1.70},
            {"name": "Home/Away", "price": 1.35},
        ],
    })
    prices, _ = recommendation.extract_the_odds_api_prices(
        {"success": True, "data": [event]}, FIXTURE
    )
    assert prices["double_chance_1x"]["market_complete"] is False
    assert prices["double_chance_1x"]["no_vig_probability"] is None

@pytest.mark.asyncio
async def test_sportradar_event_id_never_reaches_api_football_odds_endpoint(monkeypatch):
    import tools.recommendation as recommendation

    async def fake_catalogue():
        return {"success": True, "data": [{"key": "soccer_epl", "active": True}],
                "quota": {"remaining": 490, "used": 10, "last_cost": 0}}

    async def fake_odds(*_args, **_kwargs):
        return {"success": True, "data": [], "quota": {"remaining": 488, "used": 12, "last_cost": 2}}

    async def unexpected_api_football(*_args, **_kwargs):
        raise AssertionError("Sportradar event IDs must never be sent to API-Football.")

    monkeypatch.setattr(recommendation, "get_the_odds_api_soccer_sports", fake_catalogue)
    monkeypatch.setattr(recommendation, "get_the_odds_api_soccer_odds", fake_odds)
    monkeypatch.setattr(recommendation, "api_request", unexpected_api_football)

    result = await recommendation._load_fixture_odds({
        "fixture": {
            "id": "sr:sport_event:123",
            "date": "2026-12-12T20:00:00+00:00",
            "league": {"id": 39, "name": "Premier League"},
            "teams": {"home": {"name": "Arsenal"}, "away": {"name": "Chelsea"}},
        }
    })
    assert result["best_prices"] == {}
    assert result["source"] == "No odds available for this Sportradar event"
    assert "numeric API-Football fixture ID" in result["fallback_reason"]

