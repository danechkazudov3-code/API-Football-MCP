"""Collect a read-only snapshot of upcoming top-five-league Pari-feed quotes.

The output is intended for inspection only. It never writes to the prediction
journal, creates forecasts, or treats stale/incomplete markets as usable.
"""
from __future__ import annotations

import argparse
import json
import math
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

BASE = "https://api.sstats.net"
API_KEY = os.getenv("SSTATS_API_KEY", "").strip()
SOURCE = "SStats.net Pari.ru feed (third-party; experimental)"
MAX_CHANGE_AGE_SECONDS = 900
REQUEST_INTERVAL_SECONDS = 2.05
_LAST_REQUEST_AT: float | None = None
LOOKAHEAD_DAYS = 14
DETAIL_LOOKAHEAD_HOURS = 48
MAX_DETAIL_REQUESTS = 40
TARGET_LEAGUES = [
    {"country": "England", "country_aliases": ["England", "United Kingdom"], "league_alias": "Premier League"},
    {"country": "Spain", "country_aliases": ["Spain"], "league_alias": "Primera Division"},
    {"country": "Italy", "country_aliases": ["Italy"], "league_alias": "Serie A"},
    {"country": "Germany", "country_aliases": ["Germany"], "league_alias": "Bundesliga"},
    {"country": "France", "country_aliases": ["France"], "league_alias": "Ligue 1"},
]


def get_json(path: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
    query = dict(params or {})
    if API_KEY:
        query["apikey"] = API_KEY
    url = BASE + path
    if query:
        url += "?" + urllib.parse.urlencode(query)
    request = urllib.request.Request(
        url, headers={"Accept": "application/json", "User-Agent": "MyAnalytics-Pari-Snapshot/1.0"}
    )
    last_error = "request failed"
    for attempt in range(3):
        global _LAST_REQUEST_AT
        if _LAST_REQUEST_AT is not None:
            wait = REQUEST_INTERVAL_SECONDS - (time.monotonic() - _LAST_REQUEST_AT)
            if wait > 0:
                time.sleep(wait)
        _LAST_REQUEST_AT = time.monotonic()
        try:
            with urllib.request.urlopen(request, timeout=20) as response:
                if response.status != 200:
                    raise RuntimeError(f"{path}: HTTP {response.status}")
                payload = json.loads(response.read().decode("utf-8"))
            if not isinstance(payload, dict) or str(payload.get("status", "")).casefold() not in {"ok", "success", ""}:
                raise RuntimeError(f"{path}: provider returned an invalid or error response")
            return payload
        except urllib.error.HTTPError as exc:
            last_error = f"HTTP {exc.code}"
            if exc.code not in {408, 425, 429, 500, 502, 503, 504} or attempt == 2:
                raise RuntimeError(f"{path}: {last_error}") from None
        except (urllib.error.URLError, TimeoutError):
            last_error = "connection failed or timed out"
            if attempt == 2:
                raise RuntimeError(f"{path}: {last_error}") from None
        except (UnicodeDecodeError, json.JSONDecodeError):
            raise RuntimeError(f"{path}: invalid JSON response") from None
        time.sleep(2 ** attempt)
    raise RuntimeError(f"{path}: {last_error}")


def parse_time(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            return None
        return parsed.astimezone(timezone.utc)
    except (TypeError, ValueError, OverflowError):
        return None


def history_index(history_payload: dict[str, Any], now: datetime) -> dict[str, dict[str, Any]]:
    """Index the latest recorded change per exact outcome ID.

    SStats history is a change log, not a quote heartbeat. Its timestamp is
    retained as last_change_at and is never mislabelled as a quote refresh time.
    """
    latest: dict[str, dict[str, Any]] = {}
    for snapshot in history_payload.get("data", []) or []:
        if not isinstance(snapshot, dict):
            continue
        created = parse_time(snapshot.get("createdAt"))
        if created is None:
            continue
        for quote in snapshot.get("odds", []) or []:
            if not isinstance(quote, dict) or quote.get("id") is None:
                continue
            outcome_id = str(quote["id"])
            existing = latest.get(outcome_id)
            if existing and existing["_created"] >= created:
                continue
            try:
                history_value = float(quote.get("value"))
            except (TypeError, ValueError):
                history_value = None
            age = int((now - created).total_seconds())
            latest[outcome_id] = {
                "_created": created,
                "last_change_at": created.isoformat(),
                "last_change_age_seconds": max(age, 0) if age >= 0 else None,
                "last_change_status": (
                    "UNKNOWN" if age < 0 else
                    "RECENT_CHANGE" if age <= MAX_CHANGE_AGE_SECONDS else
                    "NO_RECENT_CHANGE"
                ),
                "history_value": history_value,
                "is_suspended": bool(snapshot.get("isSuspended")),
                "is_live": bool(snapshot.get("isLive")),
                "is_blocked": bool(quote.get("isBlocked")),
            }
    for value in latest.values():
        value.pop("_created", None)
    return latest


def attach_history_to_quotes(
    quotes: list[dict[str, Any]],
    history_by_outcome: dict[str, dict[str, Any]],
) -> list[dict[str, Any]]:
    """Attach last-change metadata and compare history price with currentOdds."""
    for quote in quotes:
        history = history_by_outcome.get(quote["outcome_id"])
        if not history:
            quote["history_status"] = "UNKNOWN"
            quote["history_value_matches_current"] = None
            continue
        quote.update({
            "last_change_at": history["last_change_at"],
            "last_change_age_seconds": history["last_change_age_seconds"],
            "last_change_status": history["last_change_status"],
            "last_change_suspended": history["is_suspended"],
            "last_change_live": history["is_live"],
            "last_change_blocked": history["is_blocked"],
        })
        history_value = history.get("history_value")
        matches = (
            history_value is not None
            and math.isclose(float(quote["odds"]), history_value, rel_tol=0.0, abs_tol=1e-9)
        )
        quote["history_value_matches_current"] = matches
        quote["history_status"] = (
            "VALUE_MISMATCH" if history_value is not None and not matches
            else history["last_change_status"]
        )
    return quotes


def market_update_quality(
    quotes: list[dict[str, Any]],
    descriptors: dict[str, dict[str, Any]],
) -> dict[str, Any]:
    """Summarize last-change evidence without treating it as a quote heartbeat."""
    by_id = {row["outcome_id"]: row for row in quotes}

    def quality_for(required_ids: set[str]) -> dict[str, Any]:
        if not required_ids:
            return {"status": "UNMAPPED"}
        if not required_ids <= set(by_id):
            return {
                "status": "INCOMPLETE",
                "quoted_count": len(required_ids & set(by_id)),
                "required_count": len(required_ids),
            }
        rows = [by_id[oid] for oid in required_ids]
        if any(row.get("history_status") in {"UNKNOWN", "SKIPPED"} for row in rows):
            status = "HISTORY_UNKNOWN" if any(row.get("history_status") == "UNKNOWN" for row in rows) else "HISTORY_SKIPPED"
        elif any(row.get("history_status") == "VALUE_MISMATCH" for row in rows):
            status = "VALUE_MISMATCH"
        elif any(row.get("last_change_suspended") for row in rows):
            status = "SUSPENDED"
        elif any(row.get("last_change_blocked") for row in rows):
            status = "BLOCKED"
        elif any(row.get("last_change_status") == "UNKNOWN" for row in rows):
            status = "UNKNOWN"
        else:
            ages = [row["last_change_age_seconds"] for row in rows if row.get("last_change_age_seconds") is not None]
            status = "RECENT_CHANGE" if len(ages) == len(rows) and max(ages) <= MAX_CHANGE_AGE_SECONDS else "NO_RECENT_CHANGE"
        timestamps = [row.get("last_change_at") for row in rows if row.get("last_change_at")]
        ages = [row.get("last_change_age_seconds") for row in rows if row.get("last_change_age_seconds") is not None]
        return {
            "status": status,
            "oldest_outcome_last_change_at": min(timestamps) if timestamps else None,
            "oldest_outcome_change_age_seconds": max(ages) if ages else None,
            "outcome_last_changes": {
                row["outcome_id"]: {
                    "last_change_at": row.get("last_change_at"),
                    "last_change_age_seconds": row.get("last_change_age_seconds"),
                    "history_status": row.get("history_status"),
                }
                for row in rows
            },
        }

    one_x_two_ids = {
        oid for oid, desc in descriptors.items()
        if str(desc.get("market", "")).casefold() == "1x2"
        and str(desc.get("period", "")).casefold() == "fulltime"
    }
    totals: dict[str, set[str]] = {}
    for oid, desc in descriptors.items():
        if str(desc.get("market", "")).casefold() not in {"total", "totals"}:
            continue
        if str(desc.get("period", "")).casefold() != "fulltime" or desc.get("parameter") is None:
            continue
        if str(desc.get("name", "")).casefold() in {"over", "under"}:
            totals.setdefault(str(desc["parameter"]), set()).add(oid)

    return {
        "one_x_two_full_time": quality_for(one_x_two_ids),
        "totals_full_time": [
            {"line": descriptors[next(iter(ids))].get("parameter"), **quality_for(ids)}
            for _, ids in sorted(totals.items(), key=lambda item: float(item[0]))
            if ids & set(by_id)
        ],
        "interpretation": (
            "last_change_at is the latest recorded price change, not a provider heartbeat "
            "or proof that a bookmaker still accepts the quote"
        ),
    }


def descriptor_index(market_payload: dict[str, Any]) -> dict[str, dict[str, Any]]:
    result: dict[str, dict[str, Any]] = {}
    for market in market_payload.get("data", []):
        if not isinstance(market, dict):
            continue
        meta = {
            "market_id": market.get("id"),
            "market": market.get("name"),
            "market_description": market.get("description"),
        }
        for outcome in market.get("outcomes", []):
            if isinstance(outcome, dict) and outcome.get("id") is not None:
                result[str(outcome["id"])] = {**meta, **outcome}
    return result


def map_quotes(raw_quotes: Any, descriptors: dict[str, dict[str, Any]]) -> list[dict[str, Any]]:
    result = []
    if not isinstance(raw_quotes, list):
        return result
    for quote in raw_quotes:
        # /pari/matches returns {id, value}; /pari/match/{eventId} may
        # additionally include a human-readable name. The exact dictionary
        # descriptor is the authoritative label when the list name is absent.
        if not isinstance(quote, dict) or quote.get("id") is None or quote.get("value") is None:
            continue
        try:
            price = float(quote.get("value"))
        except (TypeError, ValueError):
            continue
        if not math.isfinite(price) or price <= 1.0:
            continue
        outcome_id = str(quote["id"])
        row = {
            "outcome_id": outcome_id,
            "odds": price,
            "market_descriptor": descriptors.get(outcome_id),
            "descriptor_matched": outcome_id in descriptors,
        }
        if isinstance(quote.get("name"), str):
            row["source_name"] = quote["name"]
        result.append(row)
    return result


def hydrate_match_detail(
    event_id: Any,
    fallback_quotes: list[dict[str, Any]],
    descriptors: dict[str, dict[str, Any]],
) -> tuple[list[dict[str, Any]], dict[str, Any] | None, str, str | None]:
    """Fetch one current event snapshot, retaining list quotes if detail is empty."""
    if event_id is None:
        return fallback_quotes, None, "SKIPPED_NO_EVENT_ID", None
    try:
        payload = get_json(f"/pari/match/{int(event_id)}")
    except (ValueError, RuntimeError) as exc:
        return fallback_quotes, None, "FAILED", str(exc)[:240]

    detail = payload.get("data") if isinstance(payload, dict) else None
    if not isinstance(detail, dict):
        return fallback_quotes, None, "EMPTY", "Detail endpoint returned no match data."
    detail_info = detail.get("matchInfo")
    detail_info = detail_info if isinstance(detail_info, dict) else None
    detail_quotes = map_quotes(detail.get("currentOdds"), descriptors)
    if not detail_quotes:
        return fallback_quotes, detail_info, "EMPTY", "Detail endpoint returned no current odds."
    return detail_quotes, detail_info, "FETCHED", None


def market_completeness(quotes: list[dict[str, Any]], descriptors: dict[str, dict[str, Any]]) -> dict[str, Any]:
    quoted = {row["outcome_id"] for row in quotes}
    one_x_two = {
        oid for oid, desc in descriptors.items()
        if str(desc.get("market", "")).casefold() == "1x2"
        and str(desc.get("period", "")).casefold() == "fulltime"
    }
    totals: dict[str, dict[str, Any]] = {}
    for oid, desc in descriptors.items():
        if str(desc.get("market", "")).casefold() not in {"total", "totals"}:
            continue
        if str(desc.get("period", "")).casefold() != "fulltime" or desc.get("parameter") is None:
            continue
        side = str(desc.get("name", "")).casefold()
        if side not in {"over", "under"}:
            continue
        line = str(desc["parameter"])
        group = totals.setdefault(line, {"line": desc["parameter"], "required": set(), "quoted_sides": set()})
        group["required"].add(oid)
        if oid in quoted:
            group["quoted_sides"].add(side)
    return {
        "one_x_two_full_time": {
            "complete": bool(one_x_two) and one_x_two <= quoted,
            "quoted_count": len(one_x_two & quoted),
            "required_count": len(one_x_two),
            "missing_outcome_ids": sorted(one_x_two - quoted),
        },
        "totals_full_time": [
            {
                "line": group["line"],
                "complete": bool(group["required"]) and group["required"] <= quoted,
                "quoted_sides": sorted(group["quoted_sides"]),
                "missing_outcome_ids": sorted(group["required"] - quoted),
            }
            for _, group in sorted(totals.items(), key=lambda item: float(item[0]))
            if group["required"] & quoted
        ],
    }


def select_leagues(country_payload: dict[str, Any], league_payload: dict[str, Any], target: dict[str, Any]) -> tuple[dict[str, Any] | None, list[dict[str, Any]]]:
    country_names = {x.casefold() for x in target["country_aliases"]}
    country = next(
        (row for row in country_payload.get("data", []) if str(row.get("name", "")).casefold() in country_names),
        None,
    )
    if not country:
        return None, []
    leagues = league_payload.get("data", [])
    alias = target["league_alias"].casefold()
    current = [
        row for row in leagues
        if row.get("isCurrent") is True and alias in str(row.get("name", "")).casefold()
    ]
    candidates = current or [
        row for row in leagues if alias in str(row.get("name", "")).casefold()
    ]
    # Prefer the exact top-flight naming pattern and a current season suffix.
    candidates.sort(key=lambda row: (
        0 if str(row.get("name", "")).casefold().startswith(
            (str(country.get("name", "")) + ". " + alias).casefold()
        ) else 1,
        0 if "season" in str(row.get("name", "")).casefold() else 1,
        str(row.get("name", "")),
    ))
    return country, candidates[:1]


def select_detail_priority(
    candidates: list[tuple[datetime, Any]],
    max_requests: int = MAX_DETAIL_REQUESTS,
) -> list[str]:
    """Select the globally earliest event IDs for detail hydration."""
    ordered = sorted(
        ((kickoff, str(event_id)) for kickoff, event_id in candidates if event_id is not None),
        key=lambda item: item[0],
    )
    selected: list[str] = []
    seen: set[str] = set()
    for _kickoff, event_id in ordered:
        if event_id in seen:
            continue
        selected.append(event_id)
        seen.add(event_id)
        if len(selected) >= max_requests:
            break
    return selected


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", help="Write the JSON snapshot to this path; omit for stdout.")
    parser.add_argument("--skip-history", action="store_true", help="Skip per-event odds history calls for fast smoke checks.")
    args = parser.parse_args()

    now = datetime.now(timezone.utc)
    countries = get_json("/pari/countries")
    markets = get_json("/pari/odds/market-types")
    descriptors = descriptor_index(markets)
    snapshot = {
        "generated_at": now.isoformat(),
        "source": SOURCE,
        "last_change_recency_threshold_seconds": MAX_CHANGE_AGE_SECONDS,
        "lookahead_days": LOOKAHEAD_DAYS,
        "coverage": [],
        "matches": [],
        "detail_hydration": {
            "lookahead_hours": DETAIL_LOOKAHEAD_HOURS,
            "max_requests_per_run": MAX_DETAIL_REQUESTS,
            "requested": 0,
            "fetched": 0,
            "empty": 0,
            "failed": 0,
            "skipped_limit": 0,
            "selected_event_ids": [],
        },
        "limitations": [
            "Third-party SStats.net Pari.ru feed; not an official PARI API.",
            "Only current top-flight leagues in England, Spain, Italy, Germany, and France are queried.",
            "matchInfo.lastUpdate is event-level metadata, not a per-quote refresh timestamp.",
            "Odds history timestamps represent last recorded price changes, not quote heartbeats or proof of book availability.",
            "Up to 40 globally nearest fixtures within 48 hours are hydrated from the single-match current-odds endpoint per run.",
            "List-endpoint prices remain visible for other fixtures; detail endpoint prices replace them only when a valid current snapshot is returned.",
            "No-vig, EV, forecasts, or journal writes are performed by this collector.",
        ],
    }

    # Fetch every target league's match list first so detail hydration can be
    # allocated globally by kickoff, rather than favouring the first country.
    league_match_sets: list[tuple[dict[str, Any], dict[str, Any], dict[str, Any], str]] = []
    for target in TARGET_LEAGUES:
        aliases = {x.casefold() for x in target["country_aliases"]}
        country = next(
            (row for row in countries.get("data", []) if str(row.get("name", "")).casefold() in aliases),
            None,
        )
        if not country:
            snapshot["coverage"].append({"country": target["country"], "status": "COUNTRY_NOT_FOUND"})
            continue

        country_id = country.get("id")
        leagues_payload = get_json(
            "/pari/leagues",
            {"countryId": country_id, "limit": 200, "offset": 0},
        )
        _selected_country, leagues = select_leagues(countries, leagues_payload, target)
        if not leagues:
            snapshot["coverage"].append({
                "country": target["country"],
                "country_id": country_id,
                "status": "TARGET_LEAGUE_NOT_FOUND",
                "league_alias": target["league_alias"],
            })
            continue

        coverage_item = {
            "country": target["country"],
            "country_id": country_id,
            "status": "OK",
            "leagues": [],
        }
        for league in leagues:
            league_id = league.get("id")
            if not league_id:
                continue
            coverage_item["leagues"].append({"id": league_id, "name": league.get("name")})
            matches_payload = get_json(
                "/pari/matches",
                {
                    "leagueId": league_id,
                    "live": "false",
                    "includeOdds": "true",
                    "limit": 100,
                    "offset": 0,
                },
            )
            list_observed_at = datetime.now(timezone.utc).isoformat()
            league_match_sets.append((target, league, matches_payload, list_observed_at))
        snapshot["coverage"].append(coverage_item)

    detail_candidates: list[tuple[datetime, Any]] = []
    for _target, _league, matches_payload, _list_observed_at in league_match_sets:
        for event in matches_payload.get("data", []) or []:
            info = event.get("matchInfo", {}) if isinstance(event, dict) else {}
            if str(info.get("status", "")).casefold() not in {"notstarted", "scheduled", "pending"}:
                continue
            kickoff = parse_time(info.get("startDate"))
            event_id = info.get("eventId")
            if (
                kickoff is not None
                and event_id is not None
                and now - timedelta(hours=1) <= kickoff <= now + timedelta(hours=DETAIL_LOOKAHEAD_HOURS)
            ):
                detail_candidates.append((kickoff, event_id))

    selected_detail_ids = select_detail_priority(detail_candidates, MAX_DETAIL_REQUESTS)
    selected_detail_set = set(selected_detail_ids)
    snapshot["detail_hydration"]["selected_event_ids"] = selected_detail_ids

    for target, league, matches_payload, list_observed_at in league_match_sets:
        for event in matches_payload.get("data", []) or []:
            info = event.get("matchInfo", {}) if isinstance(event, dict) else {}
            if str(info.get("status", "")).casefold() not in {"notstarted", "scheduled", "pending"}:
                continue
            kickoff = parse_time(info.get("startDate"))
            if kickoff is None or kickoff < now - timedelta(hours=1) or kickoff > now + timedelta(days=LOOKAHEAD_DAYS):
                continue

            event_id = info.get("eventId")
            quotes = map_quotes(event.get("currentOdds"), descriptors)
            detail_status = "NOT_REQUESTED"
            detail_error = None
            detail_info = None
            quote_source_endpoint = "pari/matches"
            quote_observed_at = list_observed_at

            if event_id is not None and str(event_id) in selected_detail_set:
                snapshot["detail_hydration"]["requested"] += 1
                quotes, detail_info, detail_status, detail_error = hydrate_match_detail(
                    event_id, quotes, descriptors
                )
                if detail_status == "FETCHED":
                    snapshot["detail_hydration"]["fetched"] += 1
                    quote_source_endpoint = "pari/match"
                    quote_observed_at = datetime.now(timezone.utc).isoformat()
                elif detail_status == "EMPTY":
                    snapshot["detail_hydration"]["empty"] += 1
                elif detail_status == "FAILED":
                    snapshot["detail_hydration"]["failed"] += 1
            elif kickoff <= now + timedelta(hours=DETAIL_LOOKAHEAD_HOURS):
                detail_status = "SKIPPED_LIMIT"
                snapshot["detail_hydration"]["skipped_limit"] += 1

            if not args.skip_history and detail_status == "FETCHED" and event_id and quotes:
                history_payload = get_json(f"/pari/odds/history/{event_id}")
                history_observed_now = datetime.now(timezone.utc)
                history_by_outcome = history_index(history_payload, history_observed_now)
                quotes = attach_history_to_quotes(quotes, history_by_outcome)
            else:
                history_status = (
                    "SKIPPED"
                    if args.skip_history or detail_status in {"NOT_REQUESTED", "SKIPPED_LIMIT"}
                    else "UNKNOWN"
                )
                for quote in quotes:
                    quote["history_status"] = history_status
                    quote["history_value_matches_current"] = None

            snapshot["matches"].append({
                "event_id": event_id,
                "kickoff": info.get("startDate"),
                "status": info.get("status"),
                "league": league.get("name"),
                "league_id": league.get("id"),
                "country": target["country"],
                "home_team": (info.get("homeTeam") or {}).get("name"),
                "away_team": (info.get("awayTeam") or {}).get("name"),
                "home_team_id": (info.get("homeTeam") or {}).get("id"),
                "away_team_id": (info.get("awayTeam") or {}).get("id"),
                "event_last_update": info.get("lastUpdate"),
                "detail_last_update": (detail_info or {}).get("lastUpdate"),
                "detail_hydration_status": detail_status,
                "detail_error": detail_error,
                "quote_source_endpoint": quote_source_endpoint,
                "quotes_observed_at": quote_observed_at,
                "current_odds": quotes,
                "market_completeness": market_completeness(quotes, descriptors),
                "market_update_quality": market_update_quality(quotes, descriptors),
                "source": SOURCE,
            })

    snapshot["matches"].sort(key=lambda row: row.get("kickoff") or "")
    rendered = json.dumps(snapshot, ensure_ascii=False, indent=2, sort_keys=True)
    if args.output:
        output = Path(args.output)
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(rendered + "\n", encoding="utf-8")
        print(json.dumps({
            "output": str(output),
            "match_count": len(snapshot["matches"]),
            "coverage": snapshot["coverage"],
            "generated_at": snapshot["generated_at"],
            "detail_hydration": snapshot["detail_hydration"],
        }, ensure_ascii=False))
    else:
        print(rendered)
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except RuntimeError as exc:
        print(str(exc), file=sys.stderr)
        sys.exit(1)
