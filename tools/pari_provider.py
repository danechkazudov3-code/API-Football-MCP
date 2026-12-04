"""Read-only access to the SStats.net Pari.ru data feed.

This is a third-party feed, not an official PARI API. Keep its prices clearly
attributed and do not route them into model recommendations until live payloads,
market mappings, event matching, and timestamps have been independently verified.
"""

from __future__ import annotations

import os
from datetime import datetime, timezone
from typing import Any

import httpx

from server import mcp

BASE_URL = "https://api.sstats.net"
TIMEOUT = 20.0
MAX_QUOTE_AGE_SECONDS = 900
SOURCE = "SStats.net Pari.ru feed (third-party; experimental)"
_SENSITIVE_KEYS = {"apikey", "api_key", "token", "access_token", "authorization", "secret"}


def _redact_secrets(value: Any, api_key: str = "") -> Any:
    """Redact credential-shaped fields and literal configured key values."""
    if isinstance(value, dict):
        return {
            key: (
                "[REDACTED]"
                if str(key).casefold().replace("-", "") in _SENSITIVE_KEYS
                or str(key).casefold().replace("-", "").replace("_", "") in {
                    "apikey", "token", "accesstoken", "authorization", "secret"
                }
                else _redact_secrets(item, api_key)
            )
            for key, item in value.items()
        }
    if isinstance(value, list):
        return [_redact_secrets(item, api_key) for item in value]
    if isinstance(value, str) and api_key:
        return value.replace(api_key, "[REDACTED]")
    return value


def _response(
    *,
    success: bool,
    data: Any = None,
    error: str | None = None,
    retrieved_at: str | None = None,
) -> dict[str, Any]:
    result: dict[str, Any] = {
        "success": success,
        "source": SOURCE,
        "retrieved_at": retrieved_at or datetime.now(timezone.utc).isoformat(),
        "data": data,
    }
    if error:
        result["error"] = error
    return result


async def _get(path: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
    """GET an SStats Pari endpoint without exposing credentials in output."""
    query = {key: value for key, value in (params or {}).items() if value is not None}
    api_key = os.getenv("SSTATS_API_KEY", "").strip()
    if api_key:
        # SStats documents the API key as a query parameter.
        query["apikey"] = api_key

    try:
        async with httpx.AsyncClient(base_url=BASE_URL, timeout=TIMEOUT) as client:
            response = await client.get(path, params=query)
    except httpx.TimeoutException:
        return _response(success=False, error="SStats.net request timed out.")
    except httpx.HTTPError:
        return _response(success=False, error="Could not connect to SStats.net.")

    retrieved_at = datetime.now(timezone.utc).isoformat()
    if response.status_code == 429:
        return _response(
            success=False,
            error="SStats.net rate limit reached. Retry later.",
            retrieved_at=retrieved_at,
        )
    if response.status_code >= 400:
        return _response(
            success=False,
            error=f"SStats.net returned HTTP {response.status_code}.",
            retrieved_at=retrieved_at,
        )
    try:
        payload = response.json()
    except ValueError:
        return _response(
            success=False,
            error="SStats.net returned invalid JSON.",
            retrieved_at=retrieved_at,
        )

    safe_payload = _redact_secrets(payload, api_key)
    if isinstance(safe_payload, dict) and str(safe_payload.get("status", "")).casefold() in {
        "error", "failed", "fail"
    }:
        message = safe_payload.get("message")
        safe_message = str(message)[:300] if message else "SStats.net reported an API error."
        return _response(
            success=False, data=safe_payload, error=safe_message, retrieved_at=retrieved_at
        )

    return _response(success=True, data=safe_payload, retrieved_at=retrieved_at)


@mcp.tool()
async def get_pari_countries() -> dict[str, Any]:
    """List countries available in the third-party SStats.net Pari.ru feed."""
    return await _get("/pari/countries")


@mcp.tool()
async def get_pari_leagues(
    country_id: int | None = None,
    limit: int = 100,
    offset: int = 0,
) -> dict[str, Any]:
    """List Pari.ru-feed leagues, optionally filtered by country ID."""
    if not 1 <= limit <= 200 or offset < 0:
        return _response(success=False, error="limit must be 1..200 and offset must be non-negative.")
    return await _get("/pari/leagues", {
        "countryId": country_id,
        "limit": limit,
        "offset": offset,
    })


@mcp.tool()
async def get_pari_matches(
    league_id: int,
    live: bool = False,
    include_odds: bool = False,
    limit: int = 50,
    offset: int = 0,
) -> dict[str, Any]:
    """List matches from a Pari.ru-feed league; optionally include returned prices."""
    if league_id <= 0:
        return _response(success=False, error="league_id must be positive.")
    if not 1 <= limit <= 100 or offset < 0:
        return _response(success=False, error="limit must be 1..100 and offset must be non-negative.")
    return await _get("/pari/matches", {
        "leagueId": league_id,
        "live": str(live).lower(),
        "includeOdds": str(include_odds).lower(),
        "limit": limit,
        "offset": offset,
    })


@mcp.tool()
async def get_pari_match(event_id: int) -> dict[str, Any]:
    """Get one Pari.ru-feed event and its currently published prices."""
    if event_id <= 0:
        return _response(success=False, error="event_id must be positive.")
    return await _get(f"/pari/match/{event_id}")


@mcp.tool()
async def get_pari_odds_history(
    event_id: int,
    odds_type: str | None = None,
) -> dict[str, Any]:
    """Get read-only price-change history for a Pari.ru event.

    Optionally filter by the provider's oddsType value. Historical quote
    snapshots are source data only; this tool does not journal them or use
    them in model recommendations.
    """
    if event_id <= 0:
        return _response(success=False, error="event_id must be positive.")
    if odds_type is not None and (not odds_type.strip() or len(odds_type) > 80):
        return _response(success=False, error="odds_type must be 1..80 non-whitespace characters.")
    return await _get(
        f"/pari/odds/history/{event_id}",
        {"oddsType": odds_type.strip() if odds_type else None},
    )


@mcp.tool()
async def get_pari_market_types() -> dict[str, Any]:
    """Get the SStats dictionary mapping Pari.ru outcome IDs to market descriptions."""
    return await _get("/pari/odds/market-types")


def _iter_dicts(value: Any):
    """Yield dictionaries recursively without assuming one provider envelope."""
    if isinstance(value, dict):
        yield value
        for child in value.values():
            yield from _iter_dicts(child)
    elif isinstance(value, list):
        for child in value:
            yield from _iter_dicts(child)


def _outcome_descriptor_index(market_types: Any) -> dict[str, dict[str, Any]]:
    """Index explicit outcome IDs from the observed SStats market dictionary.

    Live SStats payloads use data=[{id, name, description, outcomes:[{id,
    name, period, parameter}]}]. Older/alternate explicit-ID envelopes are
    retained as a compatibility path. No outcome labels are inferred.
    """
    index: dict[str, dict[str, Any]] = {}

    def visit(value: Any, parent: dict[str, Any] | None = None) -> None:
        if isinstance(value, dict):
            # Observed production schema: a market row owns a list of outcomes.
            outcomes = value.get("outcomes")
            if isinstance(outcomes, list):
                market_meta = {
                    "market_id": value.get("id"),
                    "market": value.get("name"),
                    "market_description": value.get("description"),
                    "has_parameter": value.get("hasParameter"),
                }
                for outcome in outcomes:
                    if not isinstance(outcome, dict):
                        continue
                    outcome_id = outcome.get("id", outcome.get("outcomeId"))
                    if outcome_id is not None:
                        index[str(outcome_id)] = {**market_meta, **outcome}
            explicit_id = value.get("outcomeId")
            if explicit_id is not None:
                index[str(explicit_id)] = value
            elif parent and parent.get("key") and str(parent["key"]).isdigit():
                # Conservative support for older numeric-keyed descriptor maps.
                descriptor_fields = {
                    "market", "marketname", "period", "periodname",
                    "parameter", "parametername", "outcome", "outcomename",
                    "name", "description", "type",
                }
                if any(str(key).casefold().replace("_", "") in descriptor_fields for key in value):
                    index.setdefault(str(parent["key"]), value)
            for key, child in value.items():
                visit(child, {"key": str(key)})
        elif isinstance(value, list):
            for child in value:
                visit(child)

    visit(market_types)
    return index


def _extract_pari_outcomes(match_data: Any) -> list[dict[str, Any]]:
    """Extract explicit SStats odds rows; reject malformed/non-finite prices."""
    import math

    outcomes: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()
    for item in _iter_dicts(match_data):
        # Live SStats uses currentOdds:[{id, name, value}]. Keep compatibility
        # with explicit outcomeId/value pairs, but never infer an ID from a label.
        raw_id = item.get("outcomeId")
        if raw_id is None:
            # The observed SStats row is {id, name, value}; requiring name
            # prevents unrelated match metadata IDs from being treated as odds.
            if item.get("id") is None or not isinstance(item.get("name"), str):
                continue
            raw_id = item["id"]
        if item.get("value") is None:
            continue
        try:
            price = float(item["value"])
        except (TypeError, ValueError):
            continue
        if not math.isfinite(price) or price <= 1.0:
            continue
        outcome_id = str(raw_id)
        identity = (outcome_id, str(item["value"]))
        if identity in seen:
            continue
        seen.add(identity)
        row = {"outcome_id": outcome_id, "odds": price}
        if isinstance(item.get("name"), str):
            row["source_outcome_name"] = item["name"]
        outcomes.append(row)
    return outcomes


def _quote_freshness(match_data: Any, *, now: datetime | None = None) -> dict[str, Any]:
    """Evaluate the provider's matchInfo.lastUpdate timestamp conservatively."""
    match_info = match_data.get("matchInfo", {}) if isinstance(match_data, dict) else {}
    raw_timestamp = match_info.get("lastUpdate") if isinstance(match_info, dict) else None
    if not isinstance(raw_timestamp, str) or not raw_timestamp.strip():
        return {
            "status": "UNKNOWN",
            "last_update": None,
            "age_seconds": None,
            "max_age_seconds": MAX_QUOTE_AGE_SECONDS,
            "reason": "SStats did not provide matchInfo.lastUpdate.",
        }
    try:
        parsed = datetime.fromisoformat(raw_timestamp.replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            return {
                "status": "UNKNOWN",
                "last_update": raw_timestamp,
                "age_seconds": None,
                "max_age_seconds": MAX_QUOTE_AGE_SECONDS,
                "reason": "SStats lastUpdate has no timezone.",
            }
        current = now or datetime.now(timezone.utc)
        age = int((current.astimezone(timezone.utc) - parsed.astimezone(timezone.utc)).total_seconds())
    except (TypeError, ValueError, OverflowError):
        return {
            "status": "UNKNOWN",
            "last_update": raw_timestamp,
            "age_seconds": None,
            "max_age_seconds": MAX_QUOTE_AGE_SECONDS,
            "reason": "SStats lastUpdate could not be parsed.",
        }
    if age < 0:
        status = "UNKNOWN"
        reason = "SStats lastUpdate is in the future; timestamp sanity check failed."
    elif age > MAX_QUOTE_AGE_SECONDS:
        status = "STALE"
        reason = "Quote update is older than the 15-minute freshness threshold."
    else:
        status = "FRESH"
        reason = None
    return {
        "status": status,
        "last_update": parsed.isoformat(),
        "age_seconds": max(age, 0),
        "max_age_seconds": MAX_QUOTE_AGE_SECONDS,
        "reason": reason,
    }


def _market_completeness(
    descriptors: dict[str, dict[str, Any]],
    outcomes: list[dict[str, Any]],
) -> dict[str, Any]:
    """Report exact current quote coverage for FullTime 1X2 and totals markets."""
    quoted_ids = {row["outcome_id"] for row in outcomes}
    one_x_two = {
        outcome_id: descriptor
        for outcome_id, descriptor in descriptors.items()
        if str(descriptor.get("market", "")).casefold() == "1x2"
        and str(descriptor.get("period", "")).casefold() == "fulltime"
    }
    one_x_two_ids = set(one_x_two)
    one_x_two_quoted = one_x_two_ids & quoted_ids

    total_groups: dict[str, dict[str, Any]] = {}
    for outcome_id, descriptor in descriptors.items():
        if str(descriptor.get("market", "")).casefold() not in {"total", "totals"}:
            continue
        if str(descriptor.get("period", "")).casefold() != "fulltime":
            continue
        side = str(descriptor.get("name", "")).casefold()
        if side not in {"over", "under"} or descriptor.get("parameter") is None:
            continue
        line = str(descriptor["parameter"])
        group = total_groups.setdefault(line, {"line": descriptor["parameter"], "required_ids": set(), "quoted_sides": set()})
        group["required_ids"].add(outcome_id)
        if outcome_id in quoted_ids:
            group["quoted_sides"].add(side)

    totals = []
    for line, group in sorted(total_groups.items(), key=lambda item: float(item[0])):
        required = group["required_ids"]
        quoted = required & quoted_ids
        if not quoted:
            continue
        totals.append({
            "line": group["line"],
            "complete": bool(required) and required <= quoted_ids,
            "quoted_sides": sorted(group["quoted_sides"]),
            "missing_outcome_ids": sorted(required - quoted_ids, key=lambda x: int(x) if x.isdigit() else x),
        })

    return {
        "one_x_two_full_time": {
            "complete": bool(one_x_two_ids) and one_x_two_ids <= quoted_ids,
            "quoted_count": len(one_x_two_quoted),
            "required_count": len(one_x_two_ids),
            "missing_outcome_ids": sorted(one_x_two_ids - quoted_ids, key=lambda x: int(x) if x.isdigit() else x),
        },
        "totals_full_time": totals,
    }



@mcp.tool()
async def get_pari_match_market_map(event_id: int) -> dict[str, Any]:
    """Fetch a Pari feed event and attach dictionary descriptions to its outcome IDs.

    This is a conservative normalization layer: it only joins exact outcomeId
    matches. It does not infer 1X2/totals labels, calculate no-vig probabilities,
    or send these third-party prices into prediction recommendations.
    """
    if event_id <= 0:
        return _response(success=False, error="event_id must be positive.")

    import asyncio

    match_response, types_response = await asyncio.gather(
        _get(f"/pari/match/{event_id}"),
        _get("/pari/odds/market-types"),
    )
    if not match_response.get("success"):
        return _response(
            success=False,
            error="Could not retrieve the Pari event.",
            data={"match_error": match_response.get("error")},
        )
    if not types_response.get("success"):
        return _response(
            success=False,
            error="Could not retrieve the Pari market dictionary.",
            data={"market_types_error": types_response.get("error")},
        )

    match_data = match_response.get("data")
    market_types = types_response.get("data")
    descriptors = _outcome_descriptor_index(market_types)
    outcomes = _extract_pari_outcomes(match_data)
    for outcome in outcomes:
        outcome["market_descriptor"] = descriptors.get(outcome["outcome_id"])
    freshness = _quote_freshness(match_data)
    completeness = _market_completeness(descriptors, outcomes)

    return _response(
        success=True,
        retrieved_at=match_response.get("retrieved_at"),
        data={
            "event_id": event_id,
            "source": SOURCE,
            "match": match_data,
            "outcomes": outcomes,
            "matched_outcome_count": sum(
                outcome["market_descriptor"] is not None for outcome in outcomes
            ),
            "unmatched_outcome_ids": sorted({
                outcome["outcome_id"] for outcome in outcomes
                if outcome["market_descriptor"] is None
            }),
            "market_types_raw": market_types,
            "normalization_status": (
                "DESCRIPTORS_ATTACHED" if outcomes and all(
                    outcome["market_descriptor"] is not None for outcome in outcomes
                ) else "PARTIAL_OR_UNVERIFIED"
            ),
            "quote_freshness": freshness,
            "market_completeness": completeness,
            "limitations": [
                "Current quotes are not recommendation-eligible unless quote_freshness.status is FRESH.",
                "Incomplete markets must not be used for no-vig calculations.",

                "Third-party SStats.net Pari.ru feed; not an official PARI API.",
                "Market labels and periods are not inferred.",
                "No-vig probabilities and EV are not calculated.",
                "Not connected to production prediction recommendations or journal.",
            ],
        },
    )


@mcp.tool()
async def get_pari_league(league_id: int) -> dict[str, Any]:
    """Get metadata for one league in the third-party Pari.ru feed."""
    if league_id <= 0:
        return _response(success=False, error="league_id must be positive.")
    return await _get(f"/pari/league/{league_id}")


@mcp.tool()
async def get_pari_teams(
    country_id: int | None = None,
    limit: int = 100,
    offset: int = 0,
) -> dict[str, Any]:
    """List teams known to the Pari.ru feed, optionally filtered by country."""
    if not 1 <= limit <= 200 or offset < 0:
        return _response(success=False, error="limit must be 1..200 and offset must be non-negative.")
    return await _get("/pari/teams", {
        "countryId": country_id,
        "limit": limit,
        "offset": offset,
    })


@mcp.tool()
async def get_pari_match_events(event_id: int) -> dict[str, Any]:
    """Get event timeline (such as goals and cards) for one Pari.ru-feed match."""
    if event_id <= 0:
        return _response(success=False, error="event_id must be positive.")
    return await _get(f"/pari/events/{event_id}")


@mcp.tool()
async def get_pari_event_types() -> dict[str, Any]:
    """Get the SStats dictionary of event types used by the Pari.ru feed."""
    return await _get("/pari/events/types")
