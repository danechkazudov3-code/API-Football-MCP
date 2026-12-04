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
MAX_AGE_SECONDS = 900
LOOKAHEAD_DAYS = 14
DETAIL_LOOKAHEAD_HOURS = 48
MAX_DETAIL_REQUESTS = 12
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


def quote_freshness(last_update: Any, now: datetime) -> dict[str, Any]:
    parsed = parse_time(last_update)
    if parsed is None:
        return {"status": "UNKNOWN", "last_update": last_update, "age_seconds": None}
    age = int((now - parsed).total_seconds())
    if age < 0:
        status = "UNKNOWN"
    elif age > MAX_AGE_SECONDS:
        status = "STALE"
    else:
        status = "FRESH"
    return {
        "status": status,
        "last_update": parsed.isoformat(),
        "age_seconds": max(age, 0),
        "max_age_seconds": MAX_AGE_SECONDS,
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
) -> tuple[list[dict[str, Any]], dict[str, Any] | None, str, str | None, str | None]:
    """Fetch one current event snapshot, keeping list quotes as a safe fallback."""
    if event_id is None:
        return fallback_quotes, None, "SKIPPED_NO_EVENT_ID", None, None
    try:
        payload = get_json(f"/pari/match/{int(event_id)}")
    except (ValueError, RuntimeError) as exc:
        return fallback_quotes, None, "FAILED", str(exc)[:240], None

    detail = payload.get("data") if isinstance(payload, dict) else None
    if not isinstance(detail, dict):
        return fallback_quotes, None, "EMPTY", "Detail endpoint returned no match data.", None
    detail_info = detail.get("matchInfo")
    detail_info = detail_info if isinstance(detail_info, dict) else None
    detail_quotes = map_quotes(detail.get("currentOdds"), descriptors)
    if not detail_quotes:
        return fallback_quotes, detail_info, "EMPTY", "Detail endpoint returned no current odds.", None
    observed_at = datetime.now(timezone.utc).isoformat()
    return detail_quotes, detail_info, "FETCHED", None, observed_at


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


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", help="Write the JSON snapshot to this path; omit for stdout.")
    args = parser.parse_args()

    now = datetime.now(timezone.utc)
    countries = get_json("/pari/countries")
    markets = get_json("/pari/odds/market-types")
    descriptors = descriptor_index(markets)
    snapshot = {
        "generated_at": now.isoformat(),
        "source": SOURCE,
        "freshness_threshold_seconds": MAX_AGE_SECONDS,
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
        },
        "limitations": [
            "Third-party SStats.net Pari.ru feed; not an official PARI API.",
            "Only current top-flight leagues in England, Spain, Italy, Germany, and France are queried.",
            "The 12 nearest fixtures within 48 hours are hydrated from the single-match current-odds endpoint per run.",
            "List-endpoint prices remain visible, but only current detail-endpoint snapshots with complete markets are marked recommendation-eligible.",
            "Provider matchInfo.lastUpdate is preserved separately as metadata; it is not treated as the quote observation timestamp.",
            "No-vig, EV, forecasts, or journal writes are performed by this collector.",
        ],
    }

    for target in TARGET_LEAGUES:
        # Country and market dictionary are reused; one league lookup per target.
        country_payload = countries
        country_id_guess = None
        aliases = {x.casefold() for x in target["country_aliases"]}
        country = next(
            (row for row in country_payload.get("data", []) if str(row.get("name", "")).casefold() in aliases),
            None,
        )
        if not country:
            snapshot["coverage"].append({"country": target["country"], "status": "COUNTRY_NOT_FOUND"})
            continue
        country_id_guess = country.get("id")
        leagues_payload = get_json("/pari/leagues", {"countryId": country_id_guess, "limit": 200, "offset": 0})
        selected_country, leagues = select_leagues(countries, leagues_payload, target)
        if not leagues:
            snapshot["coverage"].append({
                "country": target["country"],
                "country_id": country_id_guess,
                "status": "TARGET_LEAGUE_NOT_FOUND",
                "league_alias": target["league_alias"],
            })
            continue

        coverage_item = {
            "country": target["country"],
            "country_id": country_id_guess,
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
            for event in matches_payload.get("data", []):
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
                quote_observed_at = list_observed_at
                quote_endpoint = "pari/matches"
                if kickoff <= now + timedelta(hours=DETAIL_LOOKAHEAD_HOURS):
                    if snapshot["detail_hydration"]["requested"] < MAX_DETAIL_REQUESTS:
                        snapshot["detail_hydration"]["requested"] += 1
                        quotes, detail_info, detail_status, detail_error, detail_observed_at = hydrate_match_detail(
                            event_id, quotes, descriptors
                        )
                        if detail_status == "FETCHED":
                            snapshot["detail_hydration"]["fetched"] += 1
                            quote_observed_at = detail_observed_at or list_observed_at
                            quote_endpoint = "pari/match"
                        elif detail_status == "EMPTY":
                            snapshot["detail_hydration"]["empty"] += 1
                        elif detail_status == "FAILED":
                            snapshot["detail_hydration"]["failed"] += 1
                    else:
                        detail_status = "SKIPPED_LIMIT"
                        snapshot["detail_hydration"]["skipped_limit"] += 1

                metadata_info = detail_info or info
                provider_last_update = metadata_info.get("lastUpdate")
                observed_now = datetime.now(timezone.utc)
                freshness = quote_freshness(quote_observed_at, observed_now)
                provider_freshness = quote_freshness(provider_last_update, observed_now)
                completeness = market_completeness(quotes, descriptors)
                market_complete = (
                    completeness["one_x_two_full_time"]["complete"]
                    or any(row["complete"] for row in completeness["totals_full_time"])
                )
                recommendation_eligible = (
                    detail_status == "FETCHED"
                    and freshness["status"] == "FRESH"
                    and market_complete
                )
                recommendation_eligibility_reason = (
                    "CURRENT_DETAIL_ENDPOINT_AND_COMPLETE_MARKET"
                    if recommendation_eligible else
                    "REQUIRES_CURRENT_DETAIL_AND_COMPLETE_MARKET"
                )
                snapshot["matches"].append({
                    "event_id": event_id,
                    "kickoff": info.get("startDate"),
                    "status": info.get("status"),
                    "league": league.get("name"),
                    "league_id": league_id,
                    "country": target["country"],
                    "home_team": (info.get("homeTeam") or {}).get("name"),
                    "away_team": (info.get("awayTeam") or {}).get("name"),
                    "home_team_id": (info.get("homeTeam") or {}).get("id"),
                    "away_team_id": (info.get("awayTeam") or {}).get("id"),
                    "provider_last_update": provider_last_update,
                    "provider_update_freshness": provider_freshness,
                    "quote_observed_at": quote_observed_at,
                    "quote_freshness": freshness,
                    "quote_endpoint": quote_endpoint,
                    "detail_hydration_status": detail_status,
                    "detail_error": detail_error,
                    "current_odds": quotes,
                    "market_completeness": completeness,
                    "recommendation_eligible": recommendation_eligible,
                    "recommendation_eligibility_reason": recommendation_eligibility_reason,
                    "source": SOURCE,
                })
        snapshot["coverage"].append(coverage_item)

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
