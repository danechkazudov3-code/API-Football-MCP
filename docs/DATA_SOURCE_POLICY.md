# Data-source policy

This document is the repository's operational source-of-truth policy. Provider substitution must never be silent.

## Approved architecture

| Data domain | Primary source | Fallback | Operational rule |
|---|---|---|---|
| Bookmaker odds | The Odds API | API-Football, only when actually available | Preserve bookmaker, provider, original decimal price, provider update time and retrieval time. Explicitly label API-Football fallback quotes. Never synthesize a market across bookmakers. |
| Match results and basic football statistics | Sportradar Soccer v4 | Open-Matchday only while the Sportradar key is absent | Use exact Sportradar event IDs and validate competition coverage. The temporary fallback is explicitly labelled; if Sportradar is configured but fails, propagate the error. Never use API-Football as a result/statistics fallback. |
| xG/xGA | StatZ, only when raw observations are available and verified | None | Do not infer xG from model projections or substitute PitchAPI. If unavailable, use goals-only inputs and report xG as unavailable. |

## Current implementation status — 10 December 2026

### Odds

- The Odds API adapter is implemented and deployed.
- It reports x-requests-remaining, x-requests-used, and x-requests-last when the provider supplies them.
- The latest verified Render diagnostic (2026-12-04 19:11 UTC) reported 489 credits remaining / 11 used. This is historical, not a current balance. Before credit-consuming requests, the adapter refreshes quota through the free /sports catalogue; requests are blocked if the current balance cannot be verified or is below estimated cost.
- The 15-minute freshness gate is deployed. Stale prices remain visible for audit but are not actionable; missing or unverifiable update timestamps cannot support LEAN/VALUE_BET.
- API-Football odds are only a labelled fallback. No PARI integration is permitted.

### Results and basic statistics

- A read-only Sportradar Soccer v4 adapter is implemented and deployed for daily schedules and match summaries.
- Render does not currently have SPORTRADAR_API_KEY; the scan uses the explicitly labelled temporary Open-Matchday fallback. The adapter returns NOT_CONFIGURED and makes no request without the key.
- Sportradar event IDs (`sr:sport_event:<id>`) are not API-Football numeric fixture IDs. Legacy numeric-ID analyzer/fixture tools remain disabled until a verified event-mapping and coverage layer exists; approved Sportradar schedule and match-summary tools are available now.
- The automatic `scan_best_bets` and name-resolved `predict_match_by_names` paths use the approved results-source selector: Sportradar when configured, explicitly labelled Open-Matchday only when the key is absent. These paths do not query API-Football fixtures or results.
- Legacy API-Football fixture/analyzer MCP tools are disabled and return `SOURCE_NOT_APPROVED` without making a provider request. Use `scan_best_bets`, `predict_match_by_names`, `get_sportradar_daily_schedule`, and `get_sportradar_match_summary` instead. API-Football remains eligible only as an explicitly labelled odds fallback.

### Live data and historical validation
- The former automated historical evaluation workflow is disabled. It used Football-Data.co.uk results/odds and OpenPlay xG, neither of which is approved for the production model. Its scripts now emit `SOURCE_NOT_APPROVED` reports without downloading data. The only approved future inputs are Sportradar historical results and StatZ xG/xGA.

- The legacy `predict_live_match_bet` tool is disabled. Its implementation queried API-Football for live statistics, events and in-play odds, which is outside the approved source policy.
- Live prediction remains a required project capability, but it is not production-ready until Sportradar live match-state/statistics coverage and The Odds API in-play market availability are verified. Until then, return `SOURCE_NOT_APPROVED`; do not fall back to API-Football.
- The legacy `backtest_league` tool is disabled because it queried Football-Data or API-Football results. Historical evaluation remains unavailable until a verified Sportradar historical-results feed is configured.
- Do not claim model validation or profitability while historical outcomes and chronological out-of-sample evaluation are unavailable.

### xG/xGA

- StatZ is the designated provider, but its currently documented public connector exposes model projections and general statistics, not a verified raw team-match xG/xGA feed.
- The production forecast no longer calls PitchAPI. It uses actual-goals form and reports StatZ xG/xGA as unavailable.
- PitchAPI research scripts and historical artifacts are not production xG inputs.
- Do not use a model's expected-goals projection as if it were an observed team xG/xGA statistic.

## Excluded providers

- PARI is excluded from source code, configuration, tools, tests, and automated workflows.
- SStats.net is excluded from source code, configuration, tools, tests, and automated workflows.
- Do not reintroduce either provider without a separate explicit decision by the project owner.

## Quote integrity and historical data

Every stored quote must retain provider/source name, bookmaker name/key, original decimal odds, provider market update timestamp, local retrieval timestamp, and market/selection identity.

No quote may be replaced by another bookmaker's price without an explicit, visible selection rule. No cross-bookmaker no-vig market may be synthesized. Missing quotes must remain missing; never create placeholders or estimated prices.

Historical journal observations are append-only. Source migrations, model changes and validation jobs must not delete, overwrite, re-key, or silently recalculate existing snapshots or odds observations.

## Change control

- All source/provider changes must be implemented on a dedicated Git branch and delivered through a Pull Request.
- Before merge, inspect dependencies, configuration, tests, source identity, fixture mapping and historical-record behavior.
- Do not run live provider smoke tests when the free quota is exhausted.
- Do not enable VALUE_BET until independent chronological out-of-sample validation supports it. A positive point-estimate EV is not proof of edge or profitability.
