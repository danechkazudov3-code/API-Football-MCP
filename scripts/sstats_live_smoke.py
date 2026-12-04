"""Read-only live SStats Pari API schema probe for GitHub Actions."""
from __future__ import annotations

import json
import os
import sys
from datetime import datetime, timezone
import urllib.error
import urllib.parse
import urllib.request

BASE = "https://api.sstats.net"
API_KEY = os.getenv("SSTATS_API_KEY", "").strip()


def redact(value):
    if isinstance(value, dict):
        return {
            key: "[REDACTED]" if str(key).casefold().replace("-", "").replace("_", "") in {
                "apikey", "token", "accesstoken", "authorization", "secret"
            } else redact(item)
            for key, item in value.items()
        }
    if isinstance(value, list):
        return [redact(x) for x in value[:2]]
    if isinstance(value, str) and API_KEY:
        return value.replace(API_KEY, "[REDACTED]")
    return value


def shape(value):
    if isinstance(value, dict):
        return {"type": "object", "keys": sorted(map(str, value.keys()))[:80]}
    if isinstance(value, list):
        return {"type": "array", "length": len(value), "first_items": [shape(x) for x in value[:2]]}
    return {"type": type(value).__name__}


def get_json(path, params=None):
    query = dict(params or {})
    if API_KEY:
        query["apikey"] = API_KEY
    url = BASE + path
    if query:
        url += "?" + urllib.parse.urlencode(query)
    request = urllib.request.Request(
        url, headers={"Accept": "application/json", "User-Agent": "MyAnalytics-SStats-Smoke/1.0"}
    )
    payload = None
    status = None
    last_error = "connection failed or timed out"
    for attempt in range(3):
        try:
            with urllib.request.urlopen(request, timeout=25) as response:
                status = response.status
                payload = json.loads(response.read().decode("utf-8"))
                break
        except urllib.error.HTTPError as exc:
            last_error = f"HTTP {exc.code}"
            if exc.code not in {408, 425, 429, 500, 502, 503, 504} or attempt == 2:
                raise RuntimeError(f"{path}: {last_error}") from None
        except (urllib.error.URLError, TimeoutError):
            last_error = "connection failed or timed out"
            if attempt == 2:
                raise RuntimeError(f"{path}: {last_error}") from None
        except (UnicodeDecodeError, json.JSONDecodeError):
            raise RuntimeError(f"{path}: response was not valid UTF-8 JSON") from None
        time.sleep(2 ** attempt)
    if status != 200:
        raise RuntimeError(f"{path}: unexpected HTTP {status}")
    if isinstance(payload, dict) and str(payload.get("status", "")).casefold() not in {"ok", "success", ""}:
        raise RuntimeError(f"{path}: provider returned an API error")
    print(json.dumps({
        "endpoint": path,
        "params": {k: v for k, v in query.items() if k != "apikey"},
        "http_status": status,
        "payload_shape": shape(payload),
        "redacted_sample": redact(payload),
    }, ensure_ascii=False))
    return payload


def main():
    countries = get_json("/pari/countries")
    market_types = get_json("/pari/odds/market-types")
    if isinstance(market_types, dict):
        rows = market_types.get("data", [])
        selected = [
            {"market": row.get("name"), "description": row.get("description"),
             "outcomes": row.get("outcomes", [])}
            for row in rows if str(row.get("name", "")).casefold() in {"1x2", "total"}
        ]
        print(json.dumps({"market_dictionary_detail": selected}, ensure_ascii=False))
    country_rows = countries.get("data", []) if isinstance(countries, dict) else []
    spain = next((x for x in country_rows if str(x.get("name", "")).casefold() == "spain"), None)
    if not spain:
        print("No Spain country record returned; base endpoints still live.")
        return 0

    leagues_response = get_json("/pari/leagues", {"countryId": spain["id"], "limit": 100, "offset": 0})
    leagues = leagues_response.get("data", []) if isinstance(leagues_response, dict) else []
    found_matches = False
    current_leagues = [x for x in leagues if x.get("isCurrent") is True]
    candidates = current_leagues[:5] if current_leagues else leagues[:5]
    for league in candidates:
        league_id = league.get("id")
        if not league_id:
            continue
        matches_response = get_json(
            "/pari/matches",
            {"leagueId": league_id, "live": "false", "includeOdds": "true", "limit": 50, "offset": 0},
        )
        events = matches_response.get("data", []) if isinstance(matches_response, dict) else []
        if events:
            found_matches = True
            upcoming = []
            for event in events:
                info = event.get("matchInfo", {}) if isinstance(event, dict) else {}
                if str(info.get("status", "")).casefold() not in {"finished", "ended", "cancelled"}:
                    upcoming.append(event)
            print(json.dumps({
                "endpoint": "event_sample",
                "league": {"id": league_id, "name": league.get("name"), "isCurrent": league.get("isCurrent")},
                "event_count": len(events),
                "not_finished_event_count": len(upcoming),
                "sample_events": redact(upcoming[:2] or events[:2]),
            }, ensure_ascii=False))
            if upcoming:
                def kickoff_key(event):
                    raw = ((event.get("matchInfo") or {}).get("startDate") or "")
                    try:
                        return datetime.fromisoformat(raw.replace("Z", "+00:00")).astimezone(timezone.utc)
                    except (TypeError, ValueError):
                        return datetime.max.replace(tzinfo=timezone.utc)

                upcoming.sort(key=kickoff_key)
                selected = upcoming[0]
                match_info = selected.get("matchInfo") or {}
                event_id = match_info.get("eventId")
                if event_id:
                    detail = get_json(f"/pari/match/{event_id}")
                    history = get_json(f"/pari/odds/history/{event_id}")
                    history_rows = history.get("data", []) if isinstance(history, dict) else []
                    history_rows = sorted(
                        history_rows,
                        key=lambda row: row.get("createdAt") or "",
                        reverse=True,
                    )
                    latest = history_rows[0] if history_rows else None
                    target_ids = {"8250", "8253", "8256", "217", "292"}
                    latest_by_outcome = {}
                    for history_row in history_rows:
                        created_at = history_row.get("createdAt")
                        for quote in history_row.get("odds", []) or []:
                            outcome_id = str(quote.get("id"))
                            if outcome_id in target_ids and outcome_id not in latest_by_outcome:
                                latest_by_outcome[outcome_id] = {
                                    "created_at": created_at,
                                    "value": quote.get("value"),
                                    "is_suspended": history_row.get("isSuspended"),
                                    "is_live": history_row.get("isLive"),
                                    "is_blocked": quote.get("isBlocked"),
                                }
                    print(json.dumps({
                        "nearest_upcoming_event": {
                            "event_id": event_id,
                            "kickoff": match_info.get("startDate"),
                            "home": (match_info.get("homeTeam") or {}).get("name"),
                            "away": (match_info.get("awayTeam") or {}).get("name"),
                            "match_last_update": match_info.get("lastUpdate"),
                            "detail_current_odds": (detail.get("data") or {}).get("currentOdds", []),
                            "latest_history_snapshot": latest,
                            "history_snapshot_count": len(history_rows),
                            "latest_market_outcome_updates": latest_by_outcome,
                        },
                    }, ensure_ascii=False))
                break

    if not found_matches:
        print("No events in selected Spanish leagues; live endpoint schemas verified only for countries/leagues/market-types.")
    else:
        print("Event sample returned. Upcoming-event and odds availability still require inspection before normalization.")
    print("SStats Pari read-only live smoke check: PASS (HTTP + JSON; normalization remains gated)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
