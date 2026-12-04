"""Build a compact, read-only index of PARI 1X2 and totals 2.5 quotes."""

from __future__ import annotations

import argparse
import json
import math
from pathlib import Path
from typing import Any

SOURCE = "SStats.net Pari.ru feed (third-party; experimental)"
_REQUIRED_1X2 = {"home", "draw", "away"}
_REQUIRED_TOTALS = {"over", "under"}


def _valid_odds(value: Any) -> float | None:
    try:
        odds = float(value)
    except (TypeError, ValueError):
        return None
    return odds if math.isfinite(odds) and odds > 1.0 else None


def _quote_view(quote: dict[str, Any], outcome: str) -> dict[str, Any] | None:
    odds = _valid_odds(quote.get("odds"))
    if odds is None:
        return None
    return {
        "outcome": outcome,
        "outcome_id": str(quote.get("outcome_id", "")),
        "odds": odds,
        "source_name": quote.get("source_name"),
        "history_status": quote.get("history_status", "UNKNOWN"),
        "history_value_matches_current": quote.get("history_value_matches_current"),
        "last_change_at": quote.get("last_change_at"),
        "last_change_age_seconds": quote.get("last_change_age_seconds"),
        # attach_history_to_quotes() emits these canonical field names.
        # Keep the older aliases as fallbacks for already-normalized fixtures.
        "suspended": bool(quote.get("last_change_suspended", quote.get("last_change_is_suspended"))),
        "blocked": bool(quote.get("last_change_blocked", quote.get("last_change_is_blocked"))),
    }


def _is_total_2_5(row: dict[str, Any]) -> bool:
    try:
        return float(row.get("line", -1)) == 2.5
    except (TypeError, ValueError):
        return False


def _market_status(
    quotes: dict[str, dict[str, Any]],
    required: set[str],
    complete_flag: bool,
    quality_status: str | None,
) -> dict[str, Any]:
    complete = complete_flag and required.issubset(quotes)
    present = [quotes[key] for key in required if key in quotes]
    mismatch = any(row.get("history_value_matches_current") is False for row in present)
    unverified = any(row.get("history_value_matches_current") is not True for row in present)
    suspended = any(row.get("suspended") for row in present)
    blocked = any(row.get("blocked") for row in present)
    history_consistent = complete and not mismatch and not unverified and not suspended and not blocked

    if not complete:
        status = "INCOMPLETE"
    elif suspended:
        status = "SUSPENDED"
    elif blocked:
        status = "BLOCKED"
    elif mismatch:
        status = "VALUE_MISMATCH"
    elif unverified:
        status = "HISTORY_UNVERIFIED"
    else:
        status = "HISTORY_CONSISTENT"

    return {
        "complete": complete,
        "history_consistent": history_consistent,
        "status": status,
        "provider_quality_status": quality_status or "UNKNOWN",
        "quotes": {key: quotes[key] for key in sorted(quotes)},
    }


def build_snapshot_index(snapshot: dict[str, Any]) -> dict[str, Any]:
    """Keep only full-time 1X2 and totals 2.5 quotes, retaining quality flags."""
    indexed_matches: list[dict[str, Any]] = []
    total_quote_count = 0

    for match in snapshot.get("matches", []) or []:
        one_x_two: dict[str, dict[str, Any]] = {}
        totals_25: dict[str, dict[str, Any]] = {}

        for quote in match.get("current_odds", []) or []:
            if not isinstance(quote, dict):
                continue
            descriptor = quote.get("market_descriptor")
            if not isinstance(descriptor, dict):
                continue
            if str(descriptor.get("period", "")).casefold() != "fulltime":
                continue

            market = str(descriptor.get("market", "")).casefold()
            name = str(descriptor.get("name", "")).casefold()
            parameter = descriptor.get("parameter")

            if market == "1x2":
                outcome = {"1": "home", "x": "draw", "2": "away"}.get(name)
                if outcome:
                    row = _quote_view(quote, outcome)
                    if row:
                        one_x_two[outcome] = row
                        total_quote_count += 1
            elif market in {"total", "totals"}:
                try:
                    line = float(parameter)
                except (TypeError, ValueError):
                    continue
                if line != 2.5:
                    continue
                outcome = {"over": "over", "under": "under"}.get(name)
                if outcome:
                    row = _quote_view(quote, outcome)
                    if row:
                        totals_25[outcome] = row
                        total_quote_count += 1

        completeness = match.get("market_completeness", {})
        quality = match.get("market_update_quality", {})
        one_x_two_complete = bool(
            completeness.get("one_x_two_full_time", {}).get("complete")
        )
        totals_25_complete = any(
            _is_total_2_5(row) and bool(row.get("complete"))
            for row in completeness.get("totals_full_time", [])
            if isinstance(row, dict)
        )
        totals_25_quality = next(
            (
                row.get("status")
                for row in quality.get("totals_full_time", [])
                if isinstance(row, dict) and _is_total_2_5(row)
            ),
            None,
        )

        indexed_matches.append({
            "event_id": match.get("event_id"),
            "kickoff": match.get("kickoff"),
            "country": match.get("country"),
            "league": match.get("league"),
            "home_team": match.get("home_team"),
            "away_team": match.get("away_team"),
            "quote_observed_at": match.get("quotes_observed_at"),
            "quote_source_endpoint": match.get("quote_source_endpoint", "pari/matches"),
            "detail_hydration_status": match.get("detail_hydration_status", "UNKNOWN"),
            "markets": {
                "1x2": _market_status(
                    one_x_two,
                    _REQUIRED_1X2,
                    one_x_two_complete,
                    quality.get("one_x_two_full_time", {}).get("status"),
                ),
                "total_2_5": _market_status(
                    totals_25,
                    _REQUIRED_TOTALS,
                    totals_25_complete,
                    totals_25_quality,
                ),
            },
        })

    indexed_matches.sort(key=lambda row: row.get("kickoff") or "")
    return {
        "index_version": 1,
        "source": SOURCE,
        "generated_at": snapshot.get("generated_at"),
        "match_count": len(indexed_matches),
        "quote_count": total_quote_count,
        "detail_hydration": snapshot.get("detail_hydration", {}),
        "matches": indexed_matches,
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--input", required=True)
    parser.add_argument("--output", required=True)
    args = parser.parse_args()

    source = json.loads(Path(args.input).read_text(encoding="utf-8"))
    index = build_snapshot_index(source)
    destination = Path(args.output)
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_text(
        json.dumps(index, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    print(json.dumps({
        "output": str(destination),
        "match_count": index["match_count"],
        "quote_count": index["quote_count"],
        "generated_at": index["generated_at"],
    }, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
