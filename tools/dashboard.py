"""Password-free status page for the retired historical backtest dashboard.

Historical backtesting is unavailable until verified Sportradar results are
configured. The routes remain registered to provide an explicit status.
"""
from __future__ import annotations

from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse

from server import mcp


_PAGE = """<!doctype html>
<html lang="ru">
<head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>MyAnalytics — бэктест недоступен</title></head>
<body>
<main>
<h1>MyAnalytics Football — историческая проверка</h1>
<p>Бэктест временно отключён. Для него нужны проверенные исторические результаты Sportradar и xG/xGA StatZ.</p>
<p>Football-Data.co.uk и OpenPlay не используются в производственной модели.</p>
<p>Пока источники не настроены, метрики валидации и доходности не рассчитываются.</p>
</main>
</body></html>"""


@mcp.custom_route("/tester", methods=["GET"], include_in_schema=False)
async def backtest_page(request: Request) -> HTMLResponse:
    return HTMLResponse(_PAGE, headers={"Cache-Control": "no-store"})


@mcp.custom_route("/api/backtest", methods=["POST"], include_in_schema=False)
async def run_backtest_route(request: Request) -> JSONResponse:
    return JSONResponse(
        {
            "success": False,
            "status": "SOURCE_NOT_APPROVED",
            "historical_results_source": "UNAVAILABLE",
            "required_results_source": "Sportradar",
            "required_xg_source": "StatZ",
            "error": (
                "Historical backtesting is disabled until approved historical Sportradar "
                "results and StatZ xG/xGA are configured and verified. No provider request was sent."
            ),
        },
        status_code=503,
    )
