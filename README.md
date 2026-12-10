# API-Football MCP Server

An [MCP (Model Context Protocol)](https://modelcontextprotocol.io/) server that wraps the [API-Football v3](https://www.api-football.com/) REST API, exposing football/soccer data as MCP tools. Built with Python and [FastMCP](https://github.com/jlowin/fastmcp).

## Features

- 48 MCP tools covering teams, players, fixtures, standings, transfers, odds, automatic pre-match picks, live picks, and historical backtesting
- Authenticated Streamable HTTP and local stdio transports
- Async HTTP client with rate-limit tracking and error handling
- Docker support for easy deployment

## Prerequisites

- Python 3.13+
- An API-Football API key (get one at [api-football.com](https://www.api-football.com/))

## Setup

1. **Clone the repository:**
   ```bash
   git clone https://github.com/YOUR_USERNAME/API-Football.git
   cd API-Football
   ```

2. **Install dependencies:**
   ```bash
   pip install -r requirements.txt
   ```

3. **Configure your API key:**
   ```bash
   cp .env.example .env
   ```
   Edit `.env` and add your API-Football key:
   ```
   API_FOOTBALL_KEY=your_api_key_here
   MCP_AUTH_TOKEN=replace_with_a_long_random_secret
   ```
   Generate a unique high-entropy token for `MCP_AUTH_TOKEN`. Do not commit it or share it publicly. Remote Streamable HTTP requests must send it as a Bearer token.

## Running the Server

```bash
# Default: streamable-http on port 8111
python server.py

# Stdio transport (for direct MCP client piping)
python server.py --transport stdio

# Custom host and port
python server.py --host 127.0.0.1 --port 3000
```

The MCP endpoint will be available at `http://localhost:8111/mcp`. It rejects requests without a valid `Authorization: Bearer ...` header. Local stdio connections do not use HTTP bearer authentication; their security boundary is the local process.

### Docker

```bash
# Using docker compose
docker compose up -d

# Or build and run manually
docker build -t api-football-mcp .
docker run -d -p 8111:8111 --env-file .env --name api-football-mcp api-football-mcp

# Or use the deploy script (builds, runs, and health-checks)
./deploy.sh
```

## MCP Client Configuration

To connect this server to an MCP client, add it to your MCP config:

**Streamable HTTP (remote/Docker):**
```json
{
  "mcpServers": {
    "api-football": {
      "type": "streamable-http",
      "url": "http://localhost:8111/mcp",
      "headers": {
        "Authorization": "Bearer replace_with_the_same_MCP_AUTH_TOKEN"
      }
    }
  }
}
```

**Stdio (local):**
```json
{
  "mcpServers": {
    "api-football": {
      "type": "stdio",
      "command": "python",
      "args": ["server.py", "--transport", "stdio"],
      "cwd": "/path/to/API-Football",
      "env": {
        "API_FOOTBALL_KEY": "your_api_key_here"
      }
    }
  }
}
```

## Available Tools

### Search / Name Resolution

Use these first to find IDs by name, then pass IDs to other tools.

| Tool | Description |
|------|-------------|
| `search_team` | Search for a team by name (e.g., "Manchester", "Barcelona") |
| `search_player` | Search for a player by name (optionally within a league or team) |
| `search_league` | Search for a league/competition by name |
| `search_coach` | Search for a coach/manager by name |
| `search_venue` | Search for a stadium/venue by name |

### Reference Data

| Tool | Description |
|------|-------------|
| `get_timezones` | List all supported timezones |
| `get_countries` | List or search countries |
| `get_seasons` | List all available seasons |
| `get_leagues` | Get league info by ID, name, country, season, or team |
| `get_api_status` | Account plan and today's request usage (free, doesn't count against quota) |

### Teams

| Tool | Description |
|------|-------------|
| `get_teams` | Get team info by ID, name, league, country, or search |
| `get_team_statistics` | Detailed team stats for a league and season (form, goals, cards, lineups) |
| `get_team_seasons` | List available seasons for a team |
| `get_team_countries` | List all countries with teams |

### Players

| Tool | Description |
|------|-------------|
| `get_players` | Get player info and season statistics |
| `get_player_squads` | Get current squad for a team, or find a player's team |
| `get_player_seasons` | List available seasons for a player |
| `get_player_profiles` | Player bios across all leagues, searchable by last name |
| `get_player_teams` | Every team a player has played for, with seasons |
| `get_top_scorers` | Top goal scorers for a league and season |
| `get_top_assists` | Top assist providers for a league and season |
| `get_top_yellow_cards` | Players with most yellow cards in a league and season |
| `get_top_red_cards` | Players with most red cards in a league and season |

### Fixtures (Matches)

| Tool | Description |
|------|-------------|
| `get_fixtures` | Get matches by ID, date, league, team, live status, or date range |
| `get_rounds` | Get available rounds for a league and season |
| `get_head_to_head` | Head-to-head history between two teams |
| `get_fixture_statistics` | Match stats (shots, possession, passes, corners, etc.) |
| `get_fixture_events` | Match events (goals, cards, substitutions, VAR) |
| `get_fixture_lineups` | Starting XI, substitutes, formation, and coach |
| `get_fixture_player_stats` | Detailed per-player stats for a match |

### Standings

| Tool | Description |
|------|-------------|
| `get_standings` | League table with points, wins, draws, losses, goals, form |

### Coaches

| Tool | Description |
|------|-------------|
| `get_coaches` | Get coach info by ID, team, or search (includes career history) |

### Venues

| Tool | Description |
|------|-------------|
| `get_venues` | Get stadium info by ID, name, city, country, or search |

### Transfers

| Tool | Description |
|------|-------------|
| `get_transfers` | Transfer history for a player or team |

### Trophies

| Tool | Description |
|------|-------------|
| `get_trophies` | Trophies won by a player or coach |

### Sidelined

| Tool | Description |
|------|-------------|
| `get_sidelined` | Injury/absence history for a player or coach |

### Injuries

| Tool | Description |
|------|-------------|
| `get_injuries` | Current injuries filtered by league, team, player, fixture(s), or date |

### Predictions

| Tool | Description |
|------|-------------|
| `get_predictions` | API-Football's match prediction with win/draw probabilities, advice, and team comparison |
| `predict_match_by_names` | Resolve an upcoming fixture from home/away team names, fetch bookmaker odds automatically, and run the experimental forecast; ambiguous matches fail closed |\n| `predict_match_bet` | Experimental automatic pre-match pick using available bookmaker prices, fair odds, EV, no-vig edge, and visible candidate ranking |
| `scan_best_bets` | Automatically scan upcoming fixtures and rank their primary betting opportunities with a quota-safe fixture cap |
| `predict_live_match_bet` | Separate in-play model using current score, elapsed time, live shots, red cards, and live odds |
| `backtest_league` | Chronological walk-forward probability evaluation on historical league fixtures (no ROI without historical odds) |

### Odds

| Tool | Description |
|------|-------------|
| `get_odds` | Pre-match betting odds from various bookmakers |
| `get_live_odds` | Live/in-play betting odds |
| `get_odds_mapping` | List of fixtures with available odds data |
| `get_bookmakers` | List or search available bookmakers |
| `get_bet_types` | List or search available pre-match bet types |
| `get_live_bet_types` | List or search available in-play bet types |

## Common League IDs

| League | ID |
|--------|----|
| Premier League (England) | 39 |
| La Liga (Spain) | 140 |
| Serie A (Italy) | 135 |
| Bundesliga (Germany) | 78 |
| Ligue 1 (France) | 61 |
| Champions League | 2 |
| Europa League | 3 |

## Testing

```bash
# Run unit tests (mocked, no API calls)
pytest tests/ -v --ignore=tests/test_integration.py

# Run a single test file
pytest tests/test_teams.py -v

# Run a single test
pytest tests/test_teams.py::test_get_teams_by_id -v

# Run integration tests (uses live API, counts against daily limit)
pytest tests/test_integration.py -v
```

## Project Structure

```
API-Football/
├── server.py           # MCP server entrypoint (FastMCP instance + CLI)
├── api_client.py       # Shared async HTTP client, auth, error handling
├── tools/              # MCP tool modules (one per API domain)
│   ├── __init__.py     # Bulk-registers all tool modules
│   ├── search.py       # Name→ID resolution tools
│   ├── reference.py    # Timezones, countries, seasons, leagues
│   ├── teams.py        # Team info and statistics
│   ├── players.py      # Player info, squads, top scorers/assists/cards
│   ├── fixtures.py     # Matches, H2H, stats, events, lineups
│   ├── standings.py    # League tables
│   ├── coaches.py      # Coach info and career history
│   ├── venues.py       # Stadium info
│   ├── transfers.py    # Transfer history
│   ├── trophies.py     # Player/coach trophies
│   ├── sidelined.py    # Injury/absence history
│   ├── injuries.py     # Current injuries
│   ├── predictions.py  # Match predictions
│   ├── odds.py         # Betting odds, bookmakers, bet types
│   ├── poisson_model.py # Experimental league-adjusted Poisson model
│   ├── live_model.py    # Separate remaining-time in-play model
│   ├── live_recommendation.py # Live MCP recommendation workflow
│   └── backtesting.py   # Chronological walk-forward backtest
├── tests/              # Test suite
│   ├── conftest.py     # Shared fixtures and mock helpers
│   ├── test_*.py       # Unit tests (mocked)
│   └── test_integration.py  # Live API integration tests
├── .env.example        # Environment variable template
├── Dockerfile          # Container image definition
├── docker-compose.yml  # Docker compose config
├── deploy.sh           # Build + deploy + health-check script
└── requirements.txt    # Python dependencies
```

## License

MIT


## Prediction Journal

Pre-match scans can append immutable forecast snapshots, candidates, timestamped odds observations and settled outcomes. The journal is disabled by default until `PREDICTION_JOURNAL_DB_PATH` points to durable storage. See [`docs/PREDICTION_JOURNAL.md`](docs/PREDICTION_JOURNAL.md) before enabling it on Render; the current Free service filesystem is ephemeral.

## MyAnalytics Prediction Engine

The prediction engine requirements and implementation roadmap are documented in [`docs/PREDICTION_ENGINE_SPEC.md`](docs/PREDICTION_ENGINE_SPEC.md). The first pure pricing/ranking utilities are in `tools/prediction.py`, with unit tests in `tests/test_prediction.py`. The experimental Poisson baseline now uses league goal baselines and home/away team scoring and conceding rates when available, with a shrunk recent-form fallback. A separate in-play model estimates goals remaining from match time, score, live shots and red cards. A chronological walk-forward backtest reports probability metrics without inventing ROI when historical odds are unavailable. The MCP tool `predict_match_by_names(home_team, away_team, match_date=None)` resolves a unique upcoming fixture from team names and hands it to `predict_match_bet(fixture_id)`, which fetches current odds from The Odds API first, uses API-Football odds only as an explicitly labelled fallback, and keeps all candidates visible. Ambiguous team or fixture matches return candidate lists instead of guessing. The model is not calibrated or backtested: positive point-estimate EV is capped at LEAN, and VALUE_BET remains disabled until validation. See `docs/RECOMMENDATION_TOOL.md` and `docs/BACKTESTING_AND_LIVE.md`.


### Browser Backtest Interface

A small password-protected browser interface is available at `/tester` on the deployed service. Set the Render environment variable `ANALYTICS_DASHBOARD_TOKEN` to a private access code. The page sends it only as a Bearer token to the same service; the API-Football key remains server-side. The `/api/backtest` endpoint runs the same chronological walk-forward evaluator as `backtest_league`. Keep the access code private. Each run consumes API-Football request quota and reports probability metrics only, not ROI.


## Optional odds source: The Odds API

A separate read-only adapter is available through `get_the_odds_api_soccer_sports`
and `get_the_odds_api_soccer_odds`. Configure `THE_ODDS_API_KEY` to use it.
The provider publishes a free tier with 500 credits/month; a default h2h + totals
request in one region costs two credits. Historical odds are not included in the
free tier. For mapped pre-match leagues, the recommendation tool tries The Odds API first.
If API-Football cannot resolve current fixtures, it can use Open-Matchday's
daily current-season fixture/results snapshot for the five major European
leagues, paired with The Odds API prices. Event matching is exact and
fail-closed. Open-Matchday is informational/non-commercial and supplies no xG,
injuries or lineups. The model remains experimental.
See [`docs/THE_ODDS_API_PROVIDER.md`](docs/THE_ODDS_API_PROVIDER.md).

## Optional xG source: PitchAPI

Configure `PITCHAPI_API_KEY` to enable the optional PitchAPI shot-level xG
provider. Its published Free plan advertises 15,000 requests/day and access to
the current and previous season. The initial integration is limited to UEFA
Champions League forecasts: it aggregates each shot's xG into team xG/xGA
for the five most recent covered matches. When both teams meet the minimum
coverage, the experimental recent-form component blends xG/xGA (70%) with recent
actual goals (30%) before any available season-rate blend. If coverage is missing or the key is not configured, the
forecast falls back to the existing goals-only path; missing xG is never
replaced with zero or goals. PitchAPI is an alternative provider, not StatZ,
and its xG data/model blend has not been independently validated.

For a read-only live check of the Champions League xG feed, call the MCP tool
`test_pitchapi_xg_connection(home_team, away_team, history_matches=5)` with
two club names. It reports the provider response, per-team xG/xGA coverage and
data-quality counts. It does not generate a forecast, evaluate odds, or write
to the prediction journal. The diagnostic is limited to 5–10 recent matches
per team to bound provider requests.


### Production status (4 Dec 2026)

The Odds API has been live-verified on the free tier, and Open-Matchday provides
a current-season fallback for five major European leagues when API-Football
Free cannot access 2026/27. Successful user-requested forecasts are now
automatically appended to the Neon journal. The model remains experimental:
historical holdout results show it underperforms the no-vig closing market,
so `VALUE_BET` is disabled and no profitability claim is made.

## Data-source policy

The approved provider hierarchy, current integration status, quote-integrity requirements and excluded sources are documented in [docs/DATA_SOURCE_POLICY.md](docs/DATA_SOURCE_POLICY.md).
