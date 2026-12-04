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
| `get_team_statistics` | Detailed team statistics (form, goals, cards, lineups) |
| `get_team_seasons` | List available seasons for a team |
| `get_team_countries` | List all countries with teams |

### Players

| Tool | Description |
|------|-------------|
| `get_players` | Get player info and season statistics |
| `get_player_squads` | Current squad for a team, or find a player's team |
| `get_player_seasons` | List available seasons for a player |
| `get_player_profiles` | Player bios across seasons |
| `get_player_teams` | Every team a player has played for, with seasons |
| `get_top_scorers` | Top goal scorers in a league |
| `get_top_assists` | Top assist providers in a league |

### Fixtures, Standings, and Team Data

The server includes fixture, event, statistics, lineup, standings, injury, transfer,
coach, venue, and player tools. See the tool descriptions returned by MCP for
arguments and supported filters.

### Odds and Recommendations

| Tool | Description |
|------|-------------|
| `get_odds` | Pre-match odds from API-Football bookmakers |
| `get_live_odds` | Live/in-play odds from API-Football bookmakers |
| `get_odds_mapping` | Fixtures with available API-Football odds |
| `get_bookmakers` | Available API-Football bookmakers |
| `get_bet_types` | Available pre-match bet types |
| `get_the_odds_api_soccer_sports` | Soccer competitions available from The Odds API |
| `get_the_odds_api_soccer_odds` | Read-only upcoming/live soccer odds from The Odds API |
| `predict_match_bet` | Experimental pre-match evaluation with fair odds, EV, no-vig edge, and visible candidates |
| `scan_best_bets` | Scan upcoming fixtures and rank supported betting opportunities |
| `predict_live_match_bet` | Separate in-play model |

The Odds API adapter is an independent odds source and requires the optional
`THE_ODDS_API_KEY` environment variable. Its published free plan has 500 credits
per month. The default request for h2h + totals in one region costs two credits.
The sports catalogue endpoint does not consume odds credits. Historical odds
snapshots are not included in the free plan. See
[`docs/THE_ODDS_API_PROVIDER.md`](docs/THE_ODDS_API_PROVIDER.md). The new adapter
is read-only and is not connected to production recommendations until live
bookmaker/league coverage, quote freshness, and deterministic fixture matching
have been verified.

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
pytest tests/ -v --ignore=tests/test_integration.py
```

## Project Structure

```
API-Football/
├── server.py
├── api_client.py
├── tools/
├── tests/
├── docs/
├── .env.example
├── Dockerfile
├── docker-compose.yml
└── requirements.txt
```

## Prediction Journal

Pre-match scans can append immutable forecast snapshots, candidates, timestamped
odds observations and settled outcomes. The journal is disabled by default until
its PostgreSQL connection is configured. See
[`docs/PREDICTION_JOURNAL.md`](docs/PREDICTION_JOURNAL.md).

## MyAnalytics Prediction Engine

The experimental Poisson baseline uses league goal baselines and home/away team
scoring and conceding rates when available, with a shrunk recent-form fallback.
A chronological walk-forward backtest reports probability metrics without
inventing ROI when historical odds are unavailable. The model is not calibrated
or backtested: positive point-estimate EV is capped at LEAN, and VALUE_BET
remains disabled until validation. See
[`docs/PREDICTION_ENGINE_SPEC.md`](docs/PREDICTION_ENGINE_SPEC.md),
[`docs/RECOMMENDATION_TOOL.md`](docs/RECOMMENDATION_TOOL.md), and
[`docs/BACKTESTING_AND_LIVE.md`](docs/BACKTESTING_AND_LIVE.md).
