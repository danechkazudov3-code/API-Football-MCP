"""Tests for the compact scheduled Pari snapshot index and MCP reader."""

import asyncio
from datetime import datetime, timedelta, timezone

from scripts import build_pari_snapshot_index as builder
from tools import pari_snapshot


def _snapshot():
    return {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "source": "SStats.net Pari.ru feed (third-party; experimental)",
        "detail_hydration": {"requested": 36, "fetched": 36, "failed": 0},
        "matches": [
            {
                "event_id": 70186487,
                "kickoff": "2026-12-04T20:00:00+00:00",
                "country": "Spain",
                "league": "Spain. Primera Division. Season 26/27",
                "home_team": "Alaves",
                "away_team": "Espanyol",
                "quotes_observed_at": datetime.now(timezone.utc).isoformat(),
                "quote_source_endpoint": "pari/match",
                "detail_hydration_status": "FETCHED",
                "market_completeness": {
                    "one_x_two_full_time": {"complete": True},
                    "totals_full_time": [{"line": 2.5, "complete": True}],
                },
                "market_update_quality": {
                    "one_x_two_full_time": {"status": "NO_RECENT_CHANGE"},
                    "totals_full_time": [{"line": 2.5, "status": "VALUE_MISMATCH"}],
                },
                "current_odds": [
                    {
                        "outcome_id": "8250",
                        "odds": 1.95,
                        "source_name": "Full Time. 1X2: 1",
                        "market_descriptor": {"market": "1X2", "period": "FullTime", "name": "1"},
                        "history_status": "NO_RECENT_CHANGE",
                        "history_value_matches_current": True,
                        "last_change_at": "2026-12-04T09:44:55+00:00",
                        "last_change_age_seconds": 17447,
                        "last_change_is_suspended": False,
                        "last_change_is_blocked": False,
                    },
                    {
                        "outcome_id": "8253",
                        "odds": 4.15,
                        "source_name": "Full Time. 1X2: 2",
                        "market_descriptor": {"market": "1X2", "period": "FullTime", "name": "2"},
                        "history_status": "NO_RECENT_CHANGE",
                        "history_value_matches_current": True,
                        "last_change_is_suspended": False,
                        "last_change_is_blocked": False,
                    },
                    {
                        "outcome_id": "8256",
                        "odds": 3.45,
                        "source_name": "Full Time. 1X2: X",
                        "market_descriptor": {"market": "1X2", "period": "FullTime", "name": "X"},
                        "history_status": "NO_RECENT_CHANGE",
                        "history_value_matches_current": True,
                        "last_change_is_suspended": False,
                        "last_change_is_blocked": False,
                    },
                    {
                        "outcome_id": "217",
                        "odds": 2.15,
                        "source_name": "Full Time. Goals Total: Over 2.50",
                        "market_descriptor": {"market": "Total", "period": "FullTime", "name": "Over", "parameter": 2.5},
                        "history_status": "VALUE_MISMATCH",
                        "history_value_matches_current": False,
                        "last_change_is_suspended": False,
                        "last_change_is_blocked": False,
                    },
                    {
                        "outcome_id": "292",
                        "odds": 1.70,
                        "source_name": "Full Time. Goals Total: Under 2.50",
                        "market_descriptor": {"market": "Total", "period": "FullTime", "name": "Under", "parameter": 2.5},
                        "history_status": "NO_RECENT_CHANGE",
                        "history_value_matches_current": True,
                        "last_change_is_suspended": False,
                        "last_change_is_blocked": False,
                    },
                    {
                        "outcome_id": "other",
                        "odds": 1.80,
                        "source_name": "Corners",
                        "market_descriptor": {"market": "Corners", "period": "FullTime", "name": "Over", "parameter": 8.5},
                        "history_status": "NO_RECENT_CHANGE",
                        "history_value_matches_current": True,
                    },
                ],
            }
        ],
    }


def test_compact_index_keeps_only_1x2_and_totals_2_5_with_quality_flags():
    index = builder.build_snapshot_index(_snapshot())
    assert index["match_count"] == 1
    assert index["quote_count"] == 5
    match = index["matches"][0]
    assert set(match["markets"]) == {"1x2", "total_2_5"}
    assert match["markets"]["1x2"]["complete"] is True
    assert match["markets"]["1x2"]["history_consistent"] is True
    assert match["markets"]["1x2"]["status"] == "HISTORY_CONSISTENT"
    assert match["markets"]["total_2_5"]["complete"] is True
    assert match["markets"]["total_2_5"]["history_consistent"] is False
    assert match["markets"]["total_2_5"]["status"] == "VALUE_MISMATCH"


def test_compact_index_does_not_mark_incomplete_market_verified():
    snapshot = _snapshot()
    snapshot["matches"][0]["market_completeness"]["one_x_two_full_time"]["complete"] = False
    index = builder.build_snapshot_index(snapshot)
    market = index["matches"][0]["markets"]["1x2"]
    assert market["complete"] is False
    assert market["history_consistent"] is False
    assert market["status"] == "INCOMPLETE"


def test_compact_index_handles_malformed_total_line():
    snapshot = _snapshot()
    snapshot["matches"][0]["market_completeness"]["totals_full_time"] = [{"line": "unknown", "complete": True}]
    snapshot["matches"][0]["market_update_quality"]["totals_full_time"] = [{"line": "unknown", "status": "UNKNOWN"}]
    index = builder.build_snapshot_index(snapshot)
    assert index["matches"][0]["markets"]["total_2_5"]["complete"] is False


def test_snapshot_tool_filters_team_names_and_preserves_stale_or_quality_flags(monkeypatch):
    snapshot = builder.build_snapshot_index(_snapshot())

    async def fake_fetch():
        return snapshot

    monkeypatch.setattr(pari_snapshot, "_fetch_snapshot_index", fake_fetch)
    result = asyncio.run(
        pari_snapshot.get_pari_odds_snapshot(
            home_team="Alavés",
            away_team="Espanyol",
            limit=10,
        )
    )
    assert result["success"] is True
    assert result["data"]["returned_matches"] == 1
    match = result["data"]["matches"][0]
    assert match["quote_freshness"] == "FRESH"
    assert match["quote_age_seconds"] is not None
    assert match["markets"]["1x2"]["history_consistent"] is True
    assert match["markets"]["total_2_5"]["status"] == "VALUE_MISMATCH"


def test_snapshot_tool_validates_filters_and_limit():
    bad_limit = asyncio.run(pari_snapshot.get_pari_odds_snapshot(limit=0))
    bad_date = asyncio.run(pari_snapshot.get_pari_odds_snapshot(date="04-12-2026"))
    assert bad_limit["success"] is False
    assert bad_date["success"] is False


def test_snapshot_tool_marks_old_snapshot_stale(monkeypatch):
    snapshot = builder.build_snapshot_index(_snapshot())
    snapshot["generated_at"] = (datetime.now(timezone.utc) - timedelta(hours=2)).isoformat()

    async def fake_fetch():
        return snapshot

    monkeypatch.setattr(pari_snapshot, "_fetch_snapshot_index", fake_fetch)
    result = asyncio.run(pari_snapshot.get_pari_odds_snapshot())
    assert result["success"] is True
    assert result["data"]["snapshot_freshness"] == "STALE"
