"""MyAnalytics Football MCP Server with policy-controlled data providers."""

import argparse
import os
import sys

from mcp.server.fastmcp import FastMCP

mcp = FastMCP(
    "API-Football",
    instructions=(
        "Football/soccer data and betting analytics server with an explicit provider hierarchy. "
        "For current-season fixtures, results and recent form, Sportradar Soccer API v4 is primary when "
        "SPORTRADAR_API_KEY is configured. If that key is absent, current-season name-based and batch scans "
        "use the explicitly labelled temporary Open-Matchday fallback. If Sportradar is configured but its "
        "feed fails, propagate the error; never silently switch results providers. "
        "For bookmaker odds, The Odds API is primary. Before credit-consuming requests, the provider refreshes "
        "quota through the free /sports catalogue and blocks requests if the balance cannot be verified or is "
        "below estimated cost. API-Football is only an explicitly labelled odds fallback when a verified quote "
        "is actually available. Never invent prices or silently substitute another bookmaker; preserve bookmaker, "
        "source, retrieval time and original decimal odds. "
        "StatZ is the only approved xG/xGA source, and verified raw team-match xG/xGA is currently unavailable. "
        "Never infer xG from goals or shots and never substitute an unverified provider for StatZ. "
        "For a match specified by team names, call predict_match_by_names(home_team, away_team, match_date); "
        "ambiguous teams or fixtures return candidates instead of guessing. For batch upcoming opportunities, "
        "call scan_best_bets; it follows the same Sportradar/Open-Matchday fixture hierarchy and keeps "
        "NO_BET/insufficient-data matches visible. "
        "Do not use legacy API-Football fixture/analyzer tools: they return SOURCE_NOT_APPROVED and make no provider request. "
        "Sportradar IDs such as sr:sport_event:... are not numeric API-Football fixture IDs. "
        "Use search_team, search_player, search_league, search_coach or search_venue to find IDs by name. "
        "For a known Sportradar event ID, use get_sportradar_match_summary. "
        "Do not use predict_live_match_bet: the legacy live path returns SOURCE_NOT_APPROVED until Sportradar live coverage and The Odds API in-play markets are verified. "
        "Do not use backtest_league: historical evaluation remains unavailable until verified Sportradar historical results are integrated. "
        "All betting probabilities are experimental and unvalidated: never describe a pick as a proven "
        "profitable bet or imply VALUE_BET is enabled. Explain missing odds/data and uncertainty."
    ),
    host="0.0.0.0",
    port=8111,
)

# Ensure this module is available as 'server' in sys.modules even when run as __main__,
# so that tool modules doing 'from server import mcp' get the same mcp instance.
if __name__ == "__main__" and "server" not in sys.modules:
    sys.modules["server"] = sys.modules[__name__]


def register_tools():
    """Register all tools — called after mcp is created to avoid circular imports."""
    import tools  # noqa: F401


def main():
    parser = argparse.ArgumentParser(description="API-Football MCP Server")
    parser.add_argument(
        "--transport",
        choices=["stdio", "streamable-http"],
        default="streamable-http",
        help="Transport protocol (stdio or authenticated streamable-http)",
    )
    parser.add_argument("--host", default="0.0.0.0", help="Host to bind to (default: 0.0.0.0)")
    parser.add_argument("--port", type=int, default=8111, help="Port to bind to (default: 8111)")
    args = parser.parse_args()

    mcp._host = args.host
    mcp._port = args.port

    register_tools()

    if os.environ.get("MYANALYTICS_STARTUP_DIAGNOSTICS", "").strip().lower() in {"1", "true", "yes"}:
        import asyncio
        from tools.startup_diagnostics import run_startup_diagnostics

        asyncio.run(run_startup_diagnostics())

    print(f"Starting API-Football MCP Server on {args.host}:{args.port} ({args.transport})")
    if args.transport == "streamable-http":
        # Wrap the Starlette app with raw ASGI middleware. BaseHTTPMiddleware is
        # intentionally avoided because MCP streaming responses require ASGI passthrough.
        import uvicorn

        from mcp_auth import MCPBearerAuthMiddleware

        app = MCPBearerAuthMiddleware(mcp.streamable_http_app())
        uvicorn.run(app, host=args.host, port=args.port, log_level="info")
    else:
        # stdio remains protected by the local process boundary. The legacy
        # unauthenticated SSE transport is deliberately not exposed.
        mcp.run(transport="stdio")


if __name__ == "__main__":
    main()
