"""Tests for the read-only Pari odds snapshot collector."""

from datetime import datetime, timezone

from scripts import pari_live_odds_snapshot as collector
from scripts import build_pari_snapshot_index as index_builder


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


def test_snapshot_collector_indexes_latest_history_change_per_outcome():
    now = datetime(2026, 12, 4, 14, 0, tzinfo=timezone.utc)
    indexed = collector.history_index({
        "data": [
            {
                "createdAt": "2026-12-04T13:00:00+00:00",
                "isSuspended": False,
                "isLive": False,
                "odds": [{"id": 8250, "value": 2.0}],
            },
            {
                "createdAt": "2026-12-04T13:55:00+00:00",
                "isSuspended": False,
                "isLive": False,
                "odds": [{"id": 8250, "value": 1.95}, {"id": 8253, "value": 4.1}],
            },
        ]
    }, now)
    assert indexed["8250"]["last_change_at"] == "2026-12-04T13:55:00+00:00"
    assert indexed["8250"]["history_value"] == 1.95
    assert indexed["8250"]["last_change_status"] == "RECENT_CHANGE"
    assert indexed["8253"]["last_change_age_seconds"] == 300


def test_snapshot_collector_compares_current_quotes_with_latest_history():
    quotes = [{"outcome_id": "8250", "odds": 1.95}, {"outcome_id": "8253", "odds": 4.15}]
    history = {
        "8250": {
            "last_change_at": "2026-12-04T13:55:00+00:00",
            "last_change_age_seconds": 300,
            "last_change_status": "RECENT_CHANGE",
            "history_value": 1.95,
            "is_suspended": False,
            "is_live": False,
            "is_blocked": False,
        },
        "8253": {
            "last_change_at": "2026-12-04T13:50:00+00:00",
            "last_change_age_seconds": 600,
            "last_change_status": "RECENT_CHANGE",
            "history_value": 4.10,
            "is_suspended": False,
            "is_live": False,
            "is_blocked": False,
        },
    }
    mapped = collector.attach_history_to_quotes(quotes, history)
    assert mapped[0]["history_value_matches_current"] is True
    assert mapped[1]["history_value_matches_current"] is False
    assert mapped[1]["history_status"] == "VALUE_MISMATCH"


def test_snapshot_collector_reports_market_last_change_quality():
    descriptors = collector.descriptor_index({
        "data": [{
            "id": 1,
            "name": "1X2",
            "outcomes": [
                {"id": 8250, "name": "1", "period": "FullTime", "parameter": None},
                {"id": 8253, "name": "2", "period": "FullTime", "parameter": None},
                {"id": 8256, "name": "X", "period": "FullTime", "parameter": None},
            ],
        }]
    })
    recent = [
        {"outcome_id": oid, "history_status": "RECENT_CHANGE", "last_change_status": "RECENT_CHANGE",
         "last_change_age_seconds": age, "last_change_at": f"2026-12-04T13:{55-i:02d}:00+00:00",
         "last_change_suspended": False, "last_change_blocked": False}
        for i, (oid, age) in enumerate((("8250", 300), ("8253", 600), ("8256", 800)))
    ]
    old = [dict(row, history_status="NO_RECENT_CHANGE", last_change_status="NO_RECENT_CHANGE",
                last_change_age_seconds=3600) for row in recent]
    assert collector.market_update_quality(recent, descriptors)["one_x_two_full_time"]["status"] == "RECENT_CHANGE"
    assert collector.market_update_quality(old, descriptors)["one_x_two_full_time"]["status"] == "NO_RECENT_CHANGE"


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



def test_detail_hydration_prefers_current_match_odds_and_preserves_history_flow(monkeypatch):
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
    quotes, info, status, error = collector.hydrate_match_detail(
        70186487, fallback, descriptors
    )
    assert status == "FETCHED"
    assert error is None
    assert info["lastUpdate"] == "2026-12-04T12:21:15+03:00"
    assert len(quotes) == 5
    completeness = collector.market_completeness(quotes, descriptors)
    assert completeness["one_x_two_full_time"]["complete"] is True
    assert completeness["totals_full_time"][0]["complete"] is True


def test_detail_hydration_falls_back_when_current_match_odds_are_empty(monkeypatch):
    fallback = [{"outcome_id": "8250", "odds": 2.0}]
    monkeypatch.setattr(
        collector, "get_json",
        lambda _path: {"data": {"matchInfo": {}, "currentOdds": []}},
    )
    quotes, _info, status, error = collector.hydrate_match_detail(70186487, fallback, {})
    assert quotes == fallback
    assert status == "EMPTY"
    assert error is not None



def test_detail_priority_selects_globally_nearest_kickoffs():
    from datetime import datetime, timezone

    now = datetime(2026, 12, 4, 12, 0, tzinfo=timezone.utc)
    candidates = [
        (datetime(2026, 12, 6, 12, 0, tzinfo=timezone.utc), 30),
        (datetime(2026, 12, 5, 15, 0, tzinfo=timezone.utc), 20),
        (datetime(2026, 12, 4, 14, 0, tzinfo=timezone.utc), 10),
        (datetime(2026, 12, 5, 12, 0, tzinfo=timezone.utc), 15),
        (datetime(2026, 12, 4, 13, 0, tzinfo=timezone.utc), 5),
    ]
    selected = collector.select_detail_priority(candidates, max_requests=3)
    assert selected == ["5", "10", "15"]



def test_detail_hydration_cap_covers_near_term_top_five_rounds():
    assert collector.MAX_DETAIL_REQUESTS == 40
    assert collector.DETAIL_LOOKAHEAD_HOURS == 48


def test_snapshot_collector_marks_outside_detail_window_history_as_skipped():
    descriptors = collector.descriptor_index({
        "data": [{
            "id": 1,
            "name": "1X2",
            "outcomes": [
                {"id": 8250, "name": "1", "period": "FullTime", "parameter": None},
                {"id": 8253, "name": "2", "period": "FullTime", "parameter": None},
                {"id": 8256, "name": "X", "period": "FullTime", "parameter": None},
            ],
        }]
    })
    quotes = [
        {"outcome_id": oid, "history_status": "SKIPPED", "history_value_matches_current": None}
        for oid in ("8250", "8253", "8256")
    ]
    quality = collector.market_update_quality(quotes, descriptors)
    assert quality["one_x_two_full_time"]["status"] == "HISTORY_SKIPPED"



def test_compact_index_preserves_suspended_and_blocked_history_flags():
    descriptors = collector.descriptor_index({
        "data": [{
            "id": 1,
            "name": "1X2",
            "outcomes": [
                {"id": 8250, "name": "1", "period": "FullTime", "parameter": None},
                {"id": 8253, "name": "2", "period": "FullTime", "parameter": None},
                {"id": 8256, "name": "X", "period": "FullTime", "parameter": None},
            ],
        }]
    })
    quotes = [
        {"outcome_id": "8250", "odds": 1.95, "market_descriptor": {"market": "1X2", "period": "FullTime", "name": "1"}},
        {"outcome_id": "8253", "odds": 4.10, "market_descriptor": {"market": "1X2", "period": "FullTime", "name": "2"}},
        {"outcome_id": "8256", "odds": 3.45, "market_descriptor": {"market": "1X2", "period": "FullTime", "name": "X"}},
    ]
    history = {
        "8250": {
            "last_change_at": "2026-12-04T13:55:00+00:00",
            "last_change_age_seconds": 300,
            "last_change_status": "RECENT_CHANGE",
            "history_value": 1.95,
            "is_suspended": True,
            "is_live": False,
            "is_blocked": False,
        },
        "8253": {
            "last_change_at": "2026-12-04T13:54:00+00:00",
            "last_change_age_seconds": 360,
            "last_change_status": "RECENT_CHANGE",
            "history_value": 4.10,
            "is_suspended": False,
            "is_live": False,
            "is_blocked": False,
        },
        "8256": {
            "last_change_at": "2026-12-04T13:53:00+00:00",
            "last_change_age_seconds": 420,
            "last_change_status": "RECENT_CHANGE",
            "history_value": 3.45,
            "is_suspended": False,
            "is_live": False,
            "is_blocked": True,
        },
    }
    mapped = collector.attach_history_to_quotes(quotes, history)
    assert mapped[0]["last_change_suspended"] is True
    assert mapped[2]["last_change_blocked"] is True

    index = index_builder.build_snapshot_index({
        "generated_at": "2026-12-04T14:00:00+00:00",
        "matches": [{
            "event_id": 123,
            "kickoff": "2026-12-05T18:00:00+00:00",
            "quotes_observed_at": "2026-12-04T14:00:00+00:00",
            "market_completeness": {"one_x_two_full_time": {"complete": True}},
            "market_update_quality": {"one_x_two_full_time": {"status": "SUSPENDED"}},
            "current_odds": mapped,
        }],
    })
    market = index["matches"][0]["markets"]["1x2"]
    assert market["quotes"]["home"]["suspended"] is True
    assert market["quotes"]["draw"]["blocked"] is True
    assert market["status"] == "SUSPENDED"
    assert market["history_consistent"] is False
