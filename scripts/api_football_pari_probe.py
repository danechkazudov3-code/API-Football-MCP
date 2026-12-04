"""Read-only check whether API-Football exposes current PARI pre-match odds.

The probe uses at most three API-Football requests, never prints credentials,
never writes to the prediction journal, and does not create forecasts.
"""
from __future__ import annotations

import json
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

BASE = "https://v3.football.api-sports.io"
API_KEY = os.getenv("API_FOOTBALL_KEY", "").strip()
TEST_DATE = "2026-12-14"
LEAGUE_ID = 140
SEASON = 2026
HOME_TEAM = "Espanyol"
AWAY_TEAM = "Celta"


def normalized(value: Any) -> str:
    return re.sub(r"[^a-z0-9]", "", str(value or "").casefold())


def get_json(path: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
    query = urllib.parse.urlencode({k: v for k, v in (params or {}).items() if v is not None})
    url = BASE + path + (("?" + query) if query else "")
    request = urllib.request.Request(
        url,
        headers={
            "x-apisports-key": API_KEY,
            "Accept": "application/json",
            "User-Agent": "MyAnalytics-PARI-availability-probe/1.0",
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=20) as response:
            payload = json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        raise RuntimeError(f"{path}: HTTP {exc.code}") from None
    except (urllib.error.URLError, TimeoutError):
        raise RuntimeError(f"{path}: connection failed or timed out") from None
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise RuntimeError(f"{path}: invalid JSON response") from None
    if not isinstance(payload, dict):
        raise RuntimeError(f"{path}: unexpected response envelope")
    errors = payload.get("errors")
    if errors:
        # Keep diagnostics useful while redacting credential-shaped strings.
        safe_errors = {}
        if isinstance(errors, dict):
            for key, value in errors.items():
                message = str(value).replace(API_KEY, "[REDACTED]") if API_KEY else str(value)
                message = re.sub(
                    r"(?i)(api[_ -]?key|token|authorization)(\\s*[:=]\\s*)[^\\s,;]+",
                    r"\\1\\2[REDACTED]",
                    message,
                )
                safe_errors[str(key)[:40]] = message[:180]
        elif isinstance(errors, list):
            safe_errors = {"items": [
                (str(value).replace(API_KEY, "[REDACTED]") if API_KEY else str(value))[:180]
                for value in errors[:5]
            ]}
        else:
            safe_errors = {"type": type(errors).__name__}
        raise RuntimeError(f"{path}: API-Football error details: {json.dumps(safe_errors, ensure_ascii=False)}")
    return payload


def main() -> int:
    if not API_KEY:
        print(json.dumps({
            "status": "SKIPPED_KEY_NOT_CONFIGURED",
            "required_environment_variable": "API_FOOTBALL_KEY",
            "message": "No GitHub Actions secret is configured; no external request was made.",
        }))
        return 0

    bookmaker_payload = get_json("/odds/bookmakers", {"search": "PARI"})
    bookmakers = bookmaker_payload.get("response") or []
    pari_bookmakers = [
        {"id": row.get("id"), "name": row.get("name")}
        for row in bookmakers
        if isinstance(row, dict) and normalized(row.get("name")) == "pari"
    ]
    result: dict[str, Any] = {
        "status": "CHECKED",
        "source": "API-Football",
        "bookmaker_search": "PARI",
        "pari_bookmakers": pari_bookmakers,
        "test_fixture": {
            "date": TEST_DATE,
            "league_id": LEAGUE_ID,
            "season": SEASON,
            "home": HOME_TEAM,
            "away": AWAY_TEAM,
        },
        "fixture_found": False,
        "odds_returned": False,
        "pari_odds": [],
    }
    if not pari_bookmakers:
        result["status"] = "PARI_NOT_LISTED_BY_API_FOOTBALL"
        print(json.dumps(result, ensure_ascii=False))
        return 0

    fixtures_payload = get_json("/fixtures", {
        "date": TEST_DATE,
        "league": LEAGUE_ID,
        "season": SEASON,
    })
    fixtures = fixtures_payload.get("response") or []
    target = [
        row for row in fixtures
        if normalized((row.get("teams") or {}).get("home", {}).get("name")) == normalized(HOME_TEAM)
        and normalized((row.get("teams") or {}).get("away", {}).get("name")) == normalized(AWAY_TEAM)
    ]
    if not target:
        result["status"] = "PARI_LISTED_FIXTURE_NOT_FOUND"
        result["fixtures_checked"] = len(fixtures)
        print(json.dumps(result, ensure_ascii=False))
        return 0

    fixture = target[0]
    fixture_id = (fixture.get("fixture") or {}).get("id")
    result["fixture_found"] = bool(fixture_id)
    result["api_football_fixture_id"] = fixture_id
    if not fixture_id:
        result["status"] = "FIXTURE_ID_MISSING"
        print(json.dumps(result, ensure_ascii=False))
        return 0

    odds_payload = get_json("/odds", {"fixture": fixture_id})
    odds_rows = odds_payload.get("response") or []
    result["odds_returned"] = bool(odds_rows)
    allowed_ids = {row["id"] for row in pari_bookmakers}
    for event in odds_rows:
        for bookmaker in event.get("bookmakers") or []:
            if bookmaker.get("id") not in allowed_ids and normalized(bookmaker.get("name")) != "pari":
                continue
            for bet in bookmaker.get("bets") or []:
                market_name = str(bet.get("name") or "")
                for value in bet.get("values") or []:
                    result["pari_odds"].append({
                        "bookmaker_id": bookmaker.get("id"),
                        "bookmaker": bookmaker.get("name"),
                        "market_id": bet.get("id"),
                        "market": market_name,
                        "selection": value.get("value"),
                        "handicap": value.get("handicap"),
                        "odds": value.get("odd"),
                        "suspended": value.get("suspended"),
                    })
            result["odds_updated_at"] = event.get("update")
    if result["pari_odds"]:
        result["status"] = "PARI_ODDS_FOUND"
    elif odds_rows:
        result["status"] = "PARI_LISTED_BUT_NO_QUOTES_FOR_FIXTURE"
    else:
        result["status"] = "PARI_LISTED_BUT_API_RETURNED_NO_ODDS"
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except RuntimeError as exc:
        # Provider coverage/plan errors are diagnostic outcomes, not code-test failures.
        print(json.dumps({"status": "API_ERROR", "error": str(exc)}, ensure_ascii=False))
        sys.exit(0)
