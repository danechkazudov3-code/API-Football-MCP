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
