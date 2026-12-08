"""Read-only live PitchAPI diagnostic; never forecasts or writes to the journal."""
import asyncio
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from tools.pitchapi_provider import (
    get_pitchapi_xg_provider_status,
    test_pitchapi_xg_connection,
)


async def main() -> int:
    if not os.getenv("PITCHAPI_API_KEY", "").strip():
        print("PITCHAPI_RESULT=" + json.dumps({
            "status": "MISSING_GITHUB_SECRET",
            "key_configured": False,
            "forecast_generated": False,
            "journal_write_performed": False,
        }))
        return 2

    status = await get_pitchapi_xg_provider_status()
    print("PITCHAPI_STATUS=" + json.dumps(status, ensure_ascii=False, default=str))
    if not status.get("enabled") or status.get("status") != "CONNECTED":
        return 1

    diagnostic = await test_pitchapi_xg_connection(
        home_team="Bayern Munich",
        away_team="Arsenal",
        history_matches=5,
    )
    print("PITCHAPI_XG_DIAGNOSTIC=" + json.dumps(
        diagnostic, ensure_ascii=False, default=str
    ))
    if diagnostic.get("status") in {"UNAUTHORIZED", "HTTP_401", "DISABLED"}:
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
