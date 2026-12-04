"""Tests for the read-only Pari odds snapshot collector."""

from datetime import datetime, timezone

from scripts import pari_live_odds_snapshot as collector


def test_snapshot_collector_maps_observed_outcome_ids_and_keeps_source_labels():
    descriptors = collector.descriptor_index({
        "data": [
            {
                "id": 1,
                "name": "1X2",
                "description": "1X2",
                "outcomes": [
                    {"id": 8250, "name": "1", "period": "FullTime", "parameter": None},
                    {"id": 8253, "name": "2", "period": "FullTime", "parameter": None},
                    {"id": 8256, "name": "X", "period": "FullTime", "parameter": None},
                ],
            }
        ]
    })
    quotes = collector.map_quotes(
        [
            {"id": 8250, "name": "Full Time. 1X2: 1", "value": 2.65},
            {"id": 8253, "name": "Full Time. 1X2: 2", "value": "2.70"},
            {"id": 999999, "name": "Unknown", "value": 1.8},
            {"id": 999998, "name": "Invalid", "value": "nan"},
            {"id": 999997, "name": "Too short", "value": 1.0},
        ],
        descriptors,
    )
    assert len(quotes) == 3
    assert quotes[0]["market_descriptor"]["market"] == "1X2"
    assert quotes[0]["source_name"] == "Full Time. 1X2: 1"
    assert quotes[2]["descriptor_matched"] is False


def test_snapshot_collector_rejects_stale_unknown_and_future_quote_timestamps():
    now = datetime(2026, 12, 4, 12, 0, tzinfo=timezone.utc)
    fresh = collector.quote_freshness("2026-12-04T11:55:00+00:00", now)
    stale = collector.quote_freshness("2026-11-30T09:06:24+03:00", now)
    unknown = collector.quote_freshness(None, now)
    future = collector.quote_freshness("2026-12-04T12:05:00+00:00", now)
    assert fresh["status"] == "FRESH"
    assert stale["status"] == "STALE"
    assert unknown["status"] == "UNKNOWN"
    assert future["status"] == "UNKNOWN"


def test_snapshot_collector_requires_complete_market_coverage():
    descriptors = collector.descriptor_index({
        "data": [
            {
                "id": 1,
                "name": "1X2",
                "outcomes": [
                    {"id": 8250, "name": "1", "period": "FullTime", "parameter": None},
                    {"id": 8253, "name": "2", "period": "FullTime", "parameter": None},
                    {"id": 8256, "name": "X", "period": "FullTime", "parameter": None},
                ],
            },
            {
                "id": 3,
                "name": "Total",
                "outcomes": [
                    {"id": 217, "name": "Over", "period": "FullTime", "parameter": 2.5},
                    {"id": 292, "name": "Under", "period": "FullTime", "parameter": 2.5},
                ],
            },
        ]
    })
    partial = collector.market_completeness(
        [{"outcome_id": "8250"}, {"outcome_id": "8253"}, {"outcome_id": "292"}],
        descriptors,
    )
    complete = collector.market_completeness(
        [{"outcome_id": x} for x in ("8250", "8253", "8256", "217", "292")],
        descriptors,
    )
    assert partial["one_x_two_full_time"]["complete"] is False
    assert partial["totals_full_time"][0]["complete"] is False
    assert complete["one_x_two_full_time"]["complete"] is True
    assert complete["totals_full_time"][0]["complete"] is True


def test_snapshot_collector_selects_current_target_league_only():
    countries = {"data": [{"id": 12, "name": "Spain"}]}
    leagues = {
        "data": [
            {"id": 1, "name": "Spain. Primera Division RFEF", "isCurrent": True},
            {"id": 2, "name": "Spain. Primera Division. Season 26/27", "isCurrent": True},
            {"id": 3, "name": "Spain. Primera Division. Season 25/26", "isCurrent": False},
        ]
    }
    country, selected = collector.select_leagues(
        countries, leagues,
        {"country": "Spain", "country_aliases": ["Spain"], "league_alias": "Primera Division"},
    )
    assert country["id"] == 12
    assert [row["id"] for row in selected] == [2]


def test_snapshot_collector_retries_transient_network_failures(monkeypatch):
    import json
    import urllib.error

    calls = {"count": 0}

    class Response:
        status = 200

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return None

        def read(self):
            return json.dumps({"status": "OK", "data": []}).encode("utf-8")

    def fake_urlopen(_request, timeout):
        assert timeout == 20
        calls["count"] += 1
        if calls["count"] < 3:
            raise urllib.error.URLError("temporary timeout")
        return Response()

    monkeypatch.setattr(collector.urllib.request, "urlopen", fake_urlopen)
    monkeypatch.setattr(collector.time, "sleep", lambda _seconds: None)

    result = collector.get_json("/pari/countries")
    assert result["status"] == "OK"
    assert calls["count"] == 3


def test_snapshot_collector_accepts_match_list_quotes_without_name_field():
    descriptors = collector.descriptor_index({
        "data": [{
            "id": 1,
            "name": "1X2",
            "outcomes": [
                {"id": 8250, "name": "1", "period": "FullTime", "parameter": None},
            ],
        }]
    })
    quotes = collector.map_quotes([{"id": 8250, "value": 2.65}], descriptors)
    assert len(quotes) == 1
    assert quotes[0]["outcome_id"] == "8250"
    assert quotes[0]["odds"] == 2.65
    assert quotes[0]["market_descriptor"]["name"] == "1"
    assert "source_name" not in quotes[0]



def test_detail_hydration_prefers_exact_current_match_odds(monkeypatch):
    descriptors = collector.descriptor_index({
        "data": [
            {
                "id": 1,
                "name": "1X2",
                "outcomes": [
                    {"id": 8250, "name": "1", "period": "FullTime", "parameter": None},
                    {"id": 8253, "name": "2", "period": "FullTime", "parameter": None},
                    {"id": 8256, "name": "X", "period": "FullTime", "parameter": None},
                ],
            },
            {
                "id": 3,
                "name": "Total",
                "outcomes": [
                    {"id": 217, "name": "Over", "period": "FullTime", "parameter": 2.5},
                    {"id": 292, "name": "Under", "period": "FullTime", "parameter": 2.5},
                ],
            },
        ]
    })
    fallback = [{"outcome_id": "8250", "odds": 2.0}]
    monkeypatch.setattr(collector, "get_json", lambda path: {
        "data": {
            "matchInfo": {"lastUpdate": "2026-12-04T12:21:15+03:00"},
            "currentOdds": [
                {"id": 8250, "name": "Full Time. 1X2: 1", "value": 1.95},
                {"id": 8253, "name": "Full Time. 1X2: 2", "value": 4.15},
                {"id": 8256, "name": "Full Time. 1X2: X", "value": 3.45},
                {"id": 217, "name": "Full Time. Goals Total: Over 2.50", "value": 2.15},
                {"id": 292, "name": "Full Time. Goals Total: Under 2.50", "value": 1.70},
            ],
        }
    })
    quotes, info, status, error, observed_at = collector.hydrate_match_detail(
        70186487, fallback, descriptors
    )
    assert status == "FETCHED"
    assert error is None
    assert info["lastUpdate"] == "2026-12-04T12:21:15+03:00"
    assert len(quotes) == 5
    assert collector.market_completeness(quotes, descriptors)["one_x_two_full_time"]["complete"]
    assert collector.market_completeness(quotes, descriptors)["totals_full_time"][0]["complete"]
    assert observed_at is not None


def test_detail_hydration_falls_back_to_list_quotes_when_detail_is_empty(monkeypatch):
    fallback = [{"outcome_id": "8250", "odds": 2.0}]
    monkeypatch.setattr(collector, "get_json", lambda _path: {"data": {"matchInfo": {}, "currentOdds": []}})
    quotes, _info, status, error, observed_at = collector.hydrate_match_detail(
        70186487, fallback, {}
    )
    assert quotes == fallback
    assert status == "EMPTY"
    assert error is not None
    assert observed_at is None
