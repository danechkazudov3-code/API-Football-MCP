from tools.recommendation import extract_best_prices


def _bookmaker(name, home, draw, away):
    return {
        "name": name,
        "bets": [{
            "name": "Match Winner",
            "values": [
                {"value": "Home", "odd": str(home)},
                {"value": "Draw", "odd": str(draw)},
                {"value": "Away", "odd": str(away)},
            ],
        }],
    }


def test_best_complete_bookmaker_market_is_selected_without_provider_preference():
    response = {
        "success": True,
        "retrieved_at": "2026-12-04T12:00:00+00:00",
        "data": [{
            "update": "2026-12-04T11:55:00+00:00",
            "bookmakers": [
                _bookmaker("SampleBook", 1.90, 3.50, 4.20),
                _bookmaker("Bet365", 2.05, 3.60, 4.40),
            ],
        }],
    }

    prices = extract_best_prices(response)

    assert prices["home_win"]["odds"] == 2.05
    assert prices["home_win"]["bookmaker"] == "Bet365"
    assert prices["home_win"]["bookmaker_policy"] == "BEST_AVAILABLE"
    assert prices["home_win"]["bookmaker_fallback"] is False
    assert prices["home_win"]["no_vig_probability"] is not None


def test_complete_market_is_preferred_over_higher_incomplete_quote():
    response = {
        "success": True,
        "retrieved_at": "2026-12-04T12:00:00+00:00",
        "data": [{
            "update": "2026-12-04T11:55:00+00:00",
            "bookmakers": [
                {
                    "name": "IncompleteBook",
                    "bets": [{
                        "name": "Match Winner",
                        "values": [{"value": "Home", "odd": "2.20"}],
                    }],
                },
                _bookmaker("CompleteBook", 2.05, 3.60, 4.40),
            ],
        }],
    }

    prices = extract_best_prices(response)

    assert prices["home_win"]["bookmaker"] == "CompleteBook"
    assert prices["home_win"]["odds"] == 2.05
    assert prices["home_win"]["no_vig_probability"] is not None
    assert prices["home_win"]["market_complete"] is True


def test_incomplete_quote_is_exposed_only_when_no_complete_market_exists():
    response = {
        "success": True,
        "retrieved_at": "2026-12-04T12:00:00+00:00",
        "data": [{
            "update": "2026-12-04T11:55:00+00:00",
            "bookmakers": [{
                "name": "IncompleteBook",
                "bets": [{
                    "name": "Match Winner",
                    "values": [{"value": "Home", "odd": "2.20"}],
                }],
            }],
        }],
    }

    prices = extract_best_prices(response)

    assert prices["home_win"]["bookmaker"] == "IncompleteBook"
    assert prices["home_win"]["odds"] == 2.20
    assert prices["home_win"]["no_vig_probability"] is None
    assert prices["home_win"]["market_complete"] is False


def test_bookmaker_allowlist_remains_exact_and_provider_neutral():
    response = {
        "success": True,
        "data": [{
            "bookmakers": [
                _bookmaker("Book A Exchange", 2.00, 3.20, 3.80),
                _bookmaker("Book A", 1.95, 3.30, 3.90),
            ],
        }],
    }

    prices = extract_best_prices(response, allowed_bookmakers={"Book A"})

    assert prices["home_win"]["bookmaker"] == "Book A"
    assert prices["home_win"]["odds"] == 1.95
