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


def test_pari_is_preferred_even_when_another_bookmaker_offers_higher_price():
    response = {
        "success": True,
        "retrieved_at": "2026-12-04T12:00:00+00:00",
        "data": [{
            "update": "2026-12-04T11:55:00+00:00",
            "bookmakers": [
                _bookmaker("PARI", 1.90, 3.50, 4.20),
                _bookmaker("Bet365", 2.05, 3.60, 4.40),
            ],
        }],
    }

    prices = extract_best_prices(response)

    assert prices["home_win"]["odds"] == 1.90
    assert prices["home_win"]["bookmaker"] == "PARI"
    assert prices["home_win"]["bookmaker_policy"] == "PREFERRED"
    assert prices["home_win"]["bookmaker_fallback"] is False
    assert prices["home_win"]["no_vig_probability"] is not None


def test_non_pari_price_is_explicitly_marked_when_pari_quote_is_missing():
    response = {
        "success": True,
        "retrieved_at": "2026-12-04T12:00:00+00:00",
        "data": [{
            "update": "2026-12-04T11:55:00+00:00",
            "bookmakers": [
                {
                    "name": "PARI",
                    "bets": [{
                        "name": "Match Winner",
                        "values": [{"value": "Home", "odd": "1.90"}],
                    }],
                },
                _bookmaker("Bet365", 2.05, 3.60, 4.40),
            ],
        }],
    }

    prices = extract_best_prices(response)

    # PARI wins even though its market is incomplete; the model must not silently
    # replace the user's preferred bookmaker with a more attractive price.
    assert prices["home_win"]["bookmaker"] == "PARI"
    assert prices["home_win"]["no_vig_probability"] is None
    # Other selections have no PARI quote and use an explicitly marked fallback.
    assert prices["draw"]["bookmaker"] == "Bet365"
    assert prices["draw"]["bookmaker_policy"] == "NON_PREFERRED_FALLBACK"
    assert prices["draw"]["bookmaker_fallback"] is True
    assert "PARI quote unavailable" in prices["draw"]["bookmaker_fallback_reason"]


def test_custom_preferred_bookmaker_can_be_selected():
    response = {
        "success": True,
        "data": [{"bookmakers": [
            _bookmaker("PARI", 1.90, 3.50, 4.20),
            _bookmaker("Bet365", 2.05, 3.60, 4.40),
        ]}],
    }

    prices = extract_best_prices(response, preferred_bookmaker="Bet365")

    assert prices["home_win"]["bookmaker"] == "Bet365"
    assert prices["home_win"]["bookmaker_fallback"] is False
