"""Optional PitchAPI shot-level xG provider.

The provider is disabled unless PITCHAPI_API_KEY is configured. It never
substitutes goals for missing xG and reports coverage explicitly.
"""
from __future__ import annotations

import asyncio
import copy
import hashlib
import math
import os
import re
import threading
import time
import unicodedata
from typing import Any

import httpx

from server import mcp


BASE_URL = "https://api.pitchapi.dev/v1"
_TIMEOUT_SECONDS = 20.0
_CACHE: dict[str, tuple[float, Any]] = {}
_AUTH_FAILURE_CACHE: dict[str, tuple[float, dict[str, Any]]] = {}
# A 401 invalidates the credential for every endpoint, not just one URL.
_AUTH_FAILURE_CREDENTIAL_CACHE: dict[str, tuple[float, dict[str, Any]]] = {}
_AUTH_FAILURE_LOCKS: dict[str, asyncio.Lock] = {}
_AUTH_FAILURE_TTL_SECONDS = 900
_CACHE_LOCK = threading.RLock()


_TEAM_NAME_ALIASES = {
    "man city": "manchester city",
    "man utd": "manchester united",
    "paris": "paris saint germain",
    "leipzig": "rb leipzig",
    "bayern munchen": "bayern munich",
    "atletico": "atletico madrid",
}


def _normalize_name(value: str) -> str:
    decomposed = unicodedata.normalize("NFKD", str(value or ""))
    ascii_value = decomposed.encode("ascii", "ignore").decode("ascii").casefold()
    normalized = " ".join(re.sub(r"[^a-z0-9]+", " ", ascii_value).split())
    return _TEAM_NAME_ALIASES.get(normalized, normalized)


def _cache_key(path: str, params: dict[str, Any] | None, api_key: str) -> str:
    fingerprint = hashlib.sha256(api_key.encode("utf-8")).hexdigest()[:12]
    query = tuple(sorted((str(k), str(v)) for k, v in (params or {}).items()))
    return f"{fingerprint}:{path}:{query!r}"


def _cache_get(key: str) -> Any | None:
    now = time.monotonic()
    with _CACHE_LOCK:
        entry = _CACHE.get(key)
        if entry is None:
            return None
        expires_at, value = entry
        if expires_at <= now:
            _CACHE.pop(key, None)
            return None
        return copy.deepcopy(value)


def _cache_set(key: str, value: Any, ttl_seconds: int) -> None:
    with _CACHE_LOCK:
        _CACHE[key] = (time.monotonic() + ttl_seconds, copy.deepcopy(value))


def _auth_failure_get(key: str) -> dict[str, Any] | None:
    now = time.monotonic()
    with _CACHE_LOCK:
        entry = _AUTH_FAILURE_CACHE.get(key)
        if entry is None:
            return None
        expires_at, value = entry
        if expires_at <= now:
            _AUTH_FAILURE_CACHE.pop(key, None)
            return None
        return {**copy.deepcopy(value), "cached": True}


def _auth_failure_set(key: str, value: dict[str, Any], credential_key: str | None = None) -> None:
    expires_at = time.monotonic() + _AUTH_FAILURE_TTL_SECONDS
    with _CACHE_LOCK:
        _AUTH_FAILURE_CACHE[key] = (expires_at, copy.deepcopy(value))
        if credential_key:
            _AUTH_FAILURE_CREDENTIAL_CACHE[credential_key] = (expires_at, copy.deepcopy(value))


def _credential_auth_failure_get(credential_key: str) -> dict[str, Any] | None:
    now = time.monotonic()
    with _CACHE_LOCK:
        entry = _AUTH_FAILURE_CREDENTIAL_CACHE.get(credential_key)
        if entry is None:
            return None
        expires_at, value = entry
        if expires_at <= now:
            _AUTH_FAILURE_CREDENTIAL_CACHE.pop(credential_key, None)
            return None
        return {**copy.deepcopy(value), "cached": True}



def _auth_failure_lock(key: str) -> asyncio.Lock:
    """Return a per-event-loop, per-request lock to coalesce concurrent auth failures."""
    loop_key = f"{id(asyncio.get_running_loop())}:{key}"
    with _CACHE_LOCK:
        lock = _AUTH_FAILURE_LOCKS.get(loop_key)
        if lock is None:
            # Bound lock bookkeeping across short-lived event loops and unique requests.
            if len(_AUTH_FAILURE_LOCKS) >= 1024:
                for stale_key, stale_lock in list(_AUTH_FAILURE_LOCKS.items()):
                    if not stale_lock.locked():
                        _AUTH_FAILURE_LOCKS.pop(stale_key, None)
                    if len(_AUTH_FAILURE_LOCKS) < 768:
                        break
            lock = asyncio.Lock()
            _AUTH_FAILURE_LOCKS[loop_key] = lock
        return lock


async def _get_json(
    path: str,
    *,
    params: dict[str, Any] | None = None,
    ttl_seconds: int = 0,
) -> dict[str, Any]:
    api_key = os.getenv("PITCHAPI_API_KEY", "").strip()
    if not api_key:
        return {
            "success": False,
            "status": "DISABLED",
            "error": "PITCHAPI_API_KEY is not configured.",
        }
    if not api_key.startswith("pk_live_"):
        return {
            "success": False,
            "status": "INVALID_KEY_FORMAT",
            "error": "PitchAPI keys must use the pk_live_ prefix; no request was made.",
        }

    credential_key = hashlib.sha256(api_key.encode("utf-8")).hexdigest()[:16]
    credential_failure = _credential_auth_failure_get(credential_key)
    if credential_failure is not None:
        return credential_failure

    key = _cache_key(path, params, api_key)
    async with _auth_failure_lock(key):
        credential_failure = _credential_auth_failure_get(credential_key)
        if credential_failure is not None:
            return credential_failure
        auth_failure = _auth_failure_get(key)
        if auth_failure is not None:
            return auth_failure
        if ttl_seconds:
            cached = _cache_get(key)
            if cached is not None:
                return {"success": True, "status": "OK", "data": cached, "cached": True}

        try:
            async with httpx.AsyncClient(timeout=_TIMEOUT_SECONDS) as client:
                response = await client.get(
                    f"{BASE_URL}{path}",
                    headers={"X-API-KEY": api_key},
                    params=params,
                )
        except httpx.TimeoutException:
            return {"success": False, "status": "TIMEOUT", "error": "PitchAPI request timed out."}
        except httpx.HTTPError as exc:
            return {"success": False, "status": "NETWORK_ERROR", "error": str(exc)}

        try:
            payload = response.json()
        except ValueError:
            return {
                "success": False,
                "status": "INVALID_RESPONSE",
                "http_status": response.status_code,
                "error": "PitchAPI returned a non-JSON response.",
            }

        if response.status_code >= 400:
            error = payload.get("error") if isinstance(payload, dict) else {}
            error = error if isinstance(error, dict) else {}
            code = str(error.get("code") or f"HTTP_{response.status_code}")
            message = str(error.get("message") or "PitchAPI request failed.")
            failure = {
                "success": False,
                "status": code,
                "http_status": response.status_code,
                "error": message,
            }
            if response.status_code == 401 or code == "UNAUTHORIZED":
                _auth_failure_set(key, failure, credential_key)
            return failure

        data = payload.get("data") if isinstance(payload, dict) else None
        if data is None:
            return {
                "success": False,
                "status": "INVALID_RESPONSE",
                "http_status": response.status_code,
                "error": "PitchAPI success response did not contain data.",
            }

        if ttl_seconds:
            _cache_set(key, data, ttl_seconds)
        return {"success": True, "status": "OK", "data": data, "cached": False}


def _previous_season(season: str) -> str | None:
    league_season = re.fullmatch(r"(\d{4})/(\d{4})", str(season))
    if league_season:
        return f"{int(league_season.group(1)) - 1}/{int(league_season.group(2)) - 1}"
    calendar_season = re.fullmatch(r"(\d{4})", str(season))
    if calendar_season:
        return str(int(calendar_season.group(1)) - 1)
    return None


def _league_rows(data: Any) -> list[dict[str, Any]]:
    if isinstance(data, list):
        return [row for row in data if isinstance(row, dict)]
    if isinstance(data, dict):
        rows = data.get("leagues") or data.get("items") or []
        return [row for row in rows if isinstance(row, dict)]
    return []


def _match_rows(data: Any) -> list[dict[str, Any]]:
    if isinstance(data, list):
        return [row for row in data if isinstance(row, dict)]
    if isinstance(data, dict):
        rows = data.get("matches") or []
        return [row for row in rows if isinstance(row, dict)]
    return []


def _extract_xg_from_shots(
    shots_data: dict[str, Any],
    home_team_id: str,
    away_team_id: str,
) -> dict[str, Any] | None:
    """Aggregate shot xG and non-penalty xG for both sides."""
    periods = shots_data.get("periods")
    if not isinstance(periods, list):
        return None

    totals = {
        "home_xg": 0.0,
        "away_xg": 0.0,
        "home_npxg": 0.0,
        "away_npxg": 0.0,
        "shots": 0,
        "home_shots": 0,
        "away_shots": 0,
        "shots_without_xg": 0,
        "own_goals_excluded": 0,
        "unassigned_shots": 0,
    }
    for period in periods:
        if not isinstance(period, dict):
            continue
        for shot in period.get("shots") or []:
            if not isinstance(shot, dict):
                continue
            if shot.get("is_own_goal"):
                totals["own_goals_excluded"] += 1
                continue
            team_id = str(shot.get("team_id") or "")
            if team_id not in {home_team_id, away_team_id}:
                totals["unassigned_shots"] += 1
                continue
            try:
                xg = float(shot["expected_goals"])
            except (KeyError, TypeError, ValueError):
                totals["shots_without_xg"] += 1
                continue
            if not math.isfinite(xg) or not 0.0 <= xg <= 1.0:
                totals["shots_without_xg"] += 1
                continue

            totals["shots"] += 1
            side = "home" if team_id == home_team_id else "away"
            totals[f"{side}_shots"] += 1
            totals[f"{side}_xg"] += xg
            if str(shot.get("situation") or "").casefold() != "penalty":
                totals[f"{side}_npxg"] += xg

    if totals["shots"] == 0:
        return None
    return totals


def _team_form(
    team_name: str,
    team_id: str,
    selected_matches: list[dict[str, Any]],
    match_xg: dict[str, dict[str, Any]],
) -> dict[str, Any]:
    records = []
    for match in selected_matches:
        match_id = str(match.get("id") or "")
        stats = match_xg.get(match_id)
        if not stats:
            continue
        home = match.get("home_team") or {}
        away = match.get("away_team") or {}
        is_home = str(home.get("id") or "") == team_id
        own_side = "home" if is_home else "away"
        opp_side = "away" if is_home else "home"
        records.append({
            "match_id": match_id,
            "date": match.get("time_utc") or match.get("date"),
            "venue": "home" if is_home else "away",
            "opponent": (away if is_home else home).get("name"),
            "goals_for": match.get("score_home") if is_home else match.get("score_away"),
            "goals_against": match.get("score_away") if is_home else match.get("score_home"),
            "xg_for": round(stats[f"{own_side}_xg"], 4),
            "xg_against": round(stats[f"{opp_side}_xg"], 4),
            "npxg_for": round(stats[f"{own_side}_npxg"], 4),
            "npxg_against": round(stats[f"{opp_side}_npxg"], 4),
            "shots_for": stats[f"{own_side}_shots"],
        })
    records.sort(key=lambda row: str(row.get("date") or ""), reverse=True)
    if not records:
        return {
            "team": team_name,
            "sample_size": 0,
            "xg_for_per_match": None,
            "xg_against_per_match": None,
            "npxg_for_per_match": None,
            "npxg_against_per_match": None,
            "recent_matches": [],
        }

    def mean(key: str) -> float | None:
        values = [float(row[key]) for row in records if row.get(key) is not None]
        return round(sum(values) / len(values), 4) if values else None

    return {
        "team": team_name,
        "sample_size": len(records),
        "xg_for_per_match": mean("xg_for"),
        "xg_against_per_match": mean("xg_against"),
        "npxg_for_per_match": mean("npxg_for"),
        "npxg_against_per_match": mean("npxg_against"),
        "goals_for_per_match": mean("goals_for"),
        "goals_against_per_match": mean("goals_against"),
        "recent_matches": records,
    }


async def _fetch_team_xg_form(
    league_name: str,
    home_team: str,
    away_team: str,
    *,
    country_code: str | None = None,
    season: str | None = None,
    history_matches: int = 10,
) -> dict[str, Any]:
    if not os.getenv("PITCHAPI_API_KEY", "").strip():
        return {
            "success": False,
            "status": "DISABLED",
            "provider": "PitchAPI",
            "error": "PITCHAPI_API_KEY is not configured; no xG data was requested.",
        }
    if not league_name.strip() or not home_team.strip() or not away_team.strip():
        return {"success": False, "status": "INVALID_INPUT", "error": "League and team names are required."}
    if not 5 <= history_matches <= 20:
        return {
            "success": False,
            "status": "INVALID_INPUT",
            "error": "history_matches must be between 5 and 20.",
        }

    league_result = await _get_json("/leagues", ttl_seconds=21600)
    if not league_result.get("success"):
        return {
            "success": False,
            "status": league_result.get("status"),
            "provider": "PitchAPI",
            "error": league_result.get("error"),
        }
    leagues = _league_rows(league_result["data"])
    matching = [
        row for row in leagues
        if _normalize_name(row.get("name", "")) == _normalize_name(league_name)
        and (
            not country_code
            or str(row.get("country_code", "")).casefold() == country_code.casefold()
        )
    ]
    if not matching:
        return {
            "success": False,
            "status": "LEAGUE_NOT_FOUND",
            "provider": "PitchAPI",
            "error": "No exact league name/country match was found in the PitchAPI catalogue.",
        }
    if len(matching) > 1:
        return {
            "success": False,
            "status": "AMBIGUOUS_LEAGUE",
            "provider": "PitchAPI",
            "candidates": [
                {"id": row.get("id"), "name": row.get("name"), "country_code": row.get("country_code")}
                for row in matching
            ],
            "error": "Multiple leagues share this name; supply the exact country_code.",
        }

    league = matching[0]
    selected_season = season or league.get("season")
    if not selected_season:
        detail_result = await _get_json(f"/leagues/{league['id']}", ttl_seconds=21600)
        if not detail_result.get("success"):
            return {
                "success": False,
                "status": detail_result.get("status"),
                "provider": "PitchAPI",
                "error": detail_result.get("error"),
            }
        detail = detail_result["data"]
        selected_season = detail.get("season") if isinstance(detail, dict) else None
    if not selected_season:
        return {
            "success": False,
            "status": "SEASON_UNAVAILABLE",
            "provider": "PitchAPI",
            "error": "PitchAPI did not provide the league's current season.",
        }

    seasons_queried = [selected_season]
    if season is None:
        previous = _previous_season(selected_season)
        if previous:
            seasons_queried.append(previous)

    all_matches: list[dict[str, Any]] = []
    season_warnings = []
    for season_label in seasons_queried:
        matches_result = await _get_json(
            f"/leagues/{league['id']}/matches",
            params={"season": season_label},
            ttl_seconds=1800,
        )
        if not matches_result.get("success"):
            if season_label == selected_season:
                return {
                    "success": False,
                    "status": matches_result.get("status"),
                    "provider": "PitchAPI",
                    "league": {"id": league.get("id"), "name": league.get("name"), "season": selected_season},
                    "error": matches_result.get("error"),
                }
            season_warnings.append({
                "season": season_label,
                "status": matches_result.get("status"),
                "error": matches_result.get("error"),
            })
            continue
        all_matches.extend(_match_rows(matches_result["data"]))

    matches = [
        row for row in all_matches
        if row.get("score_home") is not None and row.get("score_away") is not None
    ]
    home_key = _normalize_name(home_team)
    away_key = _normalize_name(away_team)
    home_matches = [
        row for row in matches
        if _normalize_name((row.get("home_team") or {}).get("name", "")) == home_key
        or _normalize_name((row.get("away_team") or {}).get("name", "")) == home_key
    ]
    away_matches = [
        row for row in matches
        if _normalize_name((row.get("home_team") or {}).get("name", "")) == away_key
        or _normalize_name((row.get("away_team") or {}).get("name", "")) == away_key
    ]
    sort_key = lambda row: str(row.get("time_utc") or row.get("date") or "")
    home_matches = sorted(home_matches, key=sort_key)[-history_matches:]
    away_matches = sorted(away_matches, key=sort_key)[-history_matches:]
    if len(home_matches) < 5 or len(away_matches) < 5:
        return {
            "success": False,
            "status": "INSUFFICIENT_DATA",
            "provider": "PitchAPI",
            "league": {"id": league.get("id"), "name": league.get("name"), "season": selected_season},
            "available_matches": {"home_team": len(home_matches), "away_team": len(away_matches)},
            "error": "At least five finished matches per team are required for xG form.",
        }

    selected_by_id: dict[str, dict[str, Any]] = {}
    for match in home_matches + away_matches:
        if match.get("id"):
            selected_by_id[str(match["id"])] = match

    semaphore = asyncio.Semaphore(8)

    async def fetch_shots(match_id: str) -> tuple[str, dict[str, Any]]:
        async with semaphore:
            return match_id, await _get_json(
                f"/matches/{match_id}/shots",
                ttl_seconds=86400,
            )

    shot_results = await asyncio.gather(*(
        fetch_shots(match_id) for match_id in selected_by_id
    ))
    match_xg: dict[str, dict[str, Any]] = {}
    missing_match_ids = []
    quality = {
        "matches_requested": len(selected_by_id),
        "matches_with_shots": 0,
        "shots_with_xg": 0,
        "shots_without_xg": 0,
        "own_goals_excluded": 0,
        "unassigned_shots": 0,
    }
    for match_id, result in shot_results:
        if not result.get("success"):
            missing_match_ids.append({"match_id": match_id, "status": result.get("status")})
            continue
        match = selected_by_id[match_id]
        home_id = str((match.get("home_team") or {}).get("id") or "")
        away_id = str((match.get("away_team") or {}).get("id") or "")
        if not home_id or not away_id:
            missing_match_ids.append({"match_id": match_id, "status": "TEAM_ID_MISSING"})
            continue
        stats = _extract_xg_from_shots(result["data"], home_id, away_id)
        if not stats:
            missing_match_ids.append({"match_id": match_id, "status": "NO_SHOT_XG"})
            continue
        match_xg[match_id] = stats
        quality["matches_with_shots"] += 1
        quality["shots_with_xg"] += stats["shots"]
        quality["shots_without_xg"] += stats["shots_without_xg"]
        quality["own_goals_excluded"] += stats["own_goals_excluded"]
        quality["unassigned_shots"] += stats["unassigned_shots"]

    home_id = next(
        (
            str((row.get("home_team") or {}).get("id"))
            if _normalize_name((row.get("home_team") or {}).get("name", "")) == home_key
            else str((row.get("away_team") or {}).get("id"))
            for row in home_matches
            if (
                _normalize_name((row.get("home_team") or {}).get("name", "")) == home_key
                or _normalize_name((row.get("away_team") or {}).get("name", "")) == home_key
            )
        ),
        "",
    )
    away_id = next(
        (
            str((row.get("home_team") or {}).get("id"))
            if _normalize_name((row.get("home_team") or {}).get("name", "")) == away_key
            else str((row.get("away_team") or {}).get("id"))
            for row in away_matches
            if (
                _normalize_name((row.get("home_team") or {}).get("name", "")) == away_key
                or _normalize_name((row.get("away_team") or {}).get("name", "")) == away_key
            )
        ),
        "",
    )
    home_form = _team_form(home_team, home_id, home_matches, match_xg)
    away_form = _team_form(away_team, away_id, away_matches, match_xg)
    required_matches = max(5, math.ceil(history_matches * 0.8))
    coverage_ok = (
        home_form["sample_size"] >= required_matches
        and away_form["sample_size"] >= required_matches
    )
    return {
        "success": coverage_ok,
        "status": "OK" if coverage_ok else "INSUFFICIENT_DATA",
        "provider": "PitchAPI",
        "league": {
            "id": league.get("id"),
            "name": league.get("name"),
            "country_code": league.get("country_code"),
            "season": selected_season,
        },
        "history_matches_requested": history_matches,
        "seasons_queried": seasons_queried,
        "season_warnings": season_warnings,
        "minimum_matches_required": required_matches,
        "teams": {"home": home_form, "away": away_form},
        "data_quality": {
            **quality,
            "matches_missing_xg": len(missing_match_ids),
            "missing_match_ids": missing_match_ids,
            "home_coverage_rate": round(home_form["sample_size"] / len(home_matches), 3) if home_matches else 0.0,
            "away_coverage_rate": round(away_form["sample_size"] / len(away_matches), 3) if away_matches else 0.0,
        },
        "source_note": (
            "xG is summed from shot-level expected_goals. npxG excludes shots with "
            "situation=Penalty. Own goals are excluded. Missing shot data is never "
            "replaced with zero or actual goals."
        ),
        "warning": (
            "PitchAPI is an optional secondary xG source. The forecast may use these "
            "xG/xGA rates when coverage is sufficient; they are not validated against "
            "StatZ or calibrated as a profitable betting model."
        ),
    }


@mcp.tool()
async def get_pitchapi_xg_provider_status() -> dict[str, Any]:
    """Check whether the optional PitchAPI xG provider is configured and reachable."""
    if not os.getenv("PITCHAPI_API_KEY", "").strip():
        return {
            "enabled": False,
            "status": "DISABLED",
            "provider": "PitchAPI",
            "key_configured": False,
            "error": "Set PITCHAPI_API_KEY in the Render environment to enable this optional provider.",
        }
    result = await _get_json("/leagues", ttl_seconds=21600)
    if not result.get("success"):
        return {
            "enabled": False,
            "status": result.get("status"),
            "provider": "PitchAPI",
            "key_configured": True,
            "error": result.get("error"),
            "action_required": (
                "Generate a replacement PitchAPI key and update PITCHAPI_API_KEY in both GitHub Actions repository secrets and the existing Render service environment. The current credential is rejected; do not paste it into chat."
                if result.get("status") in {"UNAUTHORIZED", "HTTP_401"} else None
            ),
        }
    leagues = _league_rows(result["data"])
    return {
        "enabled": True,
        "status": "CONNECTED",
        "provider": "PitchAPI",
        "key_configured": True,
        "available_leagues": len(leagues),
        "competitions": [
            {
                "id": row.get("id"),
                "name": row.get("name"),
                "country_code": row.get("country_code"),
                "available_seasons": row.get("seasons") or [],
            }
            for row in leagues
        ],
        "secret_values_returned": False,
    }


@mcp.tool()
async def get_team_xg_form(
    league_name: str,
    home_team: str,
    away_team: str,
    country_code: str | None = None,
    season: str | None = None,
    history_matches: int = 10,
) -> dict[str, Any]:
    """Fetch recent team xG/xGA and npxG/npxGA from PitchAPI shot data.

    Requires PITCHAPI_API_KEY. Returns INSUFFICIENT_DATA rather than filling
    missing xG with goals or zeros.
    """
    return await _fetch_team_xg_form(
        league_name,
        home_team,
        away_team,
        country_code=country_code,
        season=season,
        history_matches=history_matches,
    )


@mcp.tool()
async def test_pitchapi_xg_connection(
    home_team: str,
    away_team: str,
    history_matches: int = 5,
) -> dict[str, Any]:
    """Run a read-only PitchAPI xG coverage diagnostic for two Champions League clubs.

    Fetches real Champions League match and shot data from PitchAPI. It does not
    generate a match forecast, evaluate betting markets, or write to the journal.
    Requires PITCHAPI_API_KEY. Use exact club names where possible.
    """
    home_team = str(home_team or "").strip()
    away_team = str(away_team or "").strip()
    if not home_team or not away_team or home_team.casefold() == away_team.casefold():
        return {
            "success": False,
            "status": "INVALID_INPUT",
            "provider": "PitchAPI",
            "competition": "Champions League",
            "error": "Provide two different, non-empty Champions League club names.",
            "forecast_generated": False,
            "journal_write_performed": False,
        }
    if not 5 <= history_matches <= 10:
        return {
            "success": False,
            "status": "INVALID_INPUT",
            "provider": "PitchAPI",
            "competition": "Champions League",
            "error": "history_matches must be between 5 and 10 for this diagnostic.",
            "forecast_generated": False,
            "journal_write_performed": False,
        }

    key_configured = bool(os.getenv("PITCHAPI_API_KEY", "").strip())
    if not key_configured:
        return {
            "success": False,
            "status": "DISABLED",
            "provider": "PitchAPI",
            "competition": "Champions League",
            "key_configured": False,
            "error": "PITCHAPI_API_KEY is not configured; no external request was made.",
            "forecast_generated": False,
            "journal_write_performed": False,
        }

    try:
        result = await _fetch_team_xg_form(
            "Champions League",
            home_team,
            away_team,
            history_matches=history_matches,
        )
    except Exception as exc:
        return {
            "success": False,
            "status": "PROVIDER_ERROR",
            "provider": "PitchAPI",
            "competition": "Champions League",
            "key_configured": True,
            "error": f"PitchAPI diagnostic failed ({type(exc).__name__}).",
            "forecast_generated": False,
            "journal_write_performed": False,
        }

    teams = result.get("teams") or {}
    home = teams.get("home") or {}
    away = teams.get("away") or {}
    return {
        "success": bool(result.get("success")),
        "status": result.get("status", "UNKNOWN"),
        "provider": "PitchAPI",
        "competition": "Champions League",
        "key_configured": True,
        "league": result.get("league"),
        "history_matches_requested": history_matches,
        "teams": {
            "home": {
                "name": home_team,
                "matches_with_xg": home.get("sample_size", 0),
                "xg_for_per_match": home.get("xg_for_per_match"),
                "xg_against_per_match": home.get("xg_against_per_match"),
                "npxg_for_per_match": home.get("npxg_for_per_match"),
                "npxg_against_per_match": home.get("npxg_against_per_match"),
            },
            "away": {
                "name": away_team,
                "matches_with_xg": away.get("sample_size", 0),
                "xg_for_per_match": away.get("xg_for_per_match"),
                "xg_against_per_match": away.get("xg_against_per_match"),
                "npxg_for_per_match": away.get("npxg_for_per_match"),
                "npxg_against_per_match": away.get("npxg_against_per_match"),
            },
        },
        "data_quality": result.get("data_quality"),
        "error": result.get("error"),
        "warning": result.get("warning"),
        "forecast_generated": False,
        "journal_write_performed": False,
        "secret_values_returned": False,
    }
