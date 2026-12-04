"""Historical match data adapter for Football-Data.co.uk CSV files."""
from __future__ import annotations

import csv
import io
import re
from datetime import datetime, date
from typing import Any

import httpx

BASE_URL = "https://www.football-data.co.uk/mmz4281"
# API-Football league IDs mapped to Football-Data.co.uk division codes.
# These five top divisions also have current-season Open-Matchday coverage.
DIVISIONS = {
    39: "E0",   # English Premier League
    140: "SP1", # Spanish La Liga
    135: "I1",  # Italian Serie A
    78: "D1",   # German Bundesliga
    61: "F1",   # French Ligue 1
}
LEAGUE_NAMES = {
    39: "Premier League",
    140: "La Liga",
    135: "Serie A",
    78: "Bundesliga",
    61: "Ligue 1",
}
SOURCE_NAME = "football-data.co.uk"


def _team_key(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", (name or "").strip().lower())


def _parse_match_date(raw: str) -> date | None:
    """Accept Football-Data's usual DD/MM/YY plus common four-digit/ISO variants."""
    value = (raw or "").strip()
    if not value:
        return None
    for fmt in ("%d/%m/%y", "%d/%m/%Y", "%Y-%m-%d", "%d-%m-%Y"):
        try:
            return datetime.strptime(value, fmt).date()
        except ValueError:
            continue
    return None


def _number(row: dict[str, str], key: str) -> float | None:
    raw = (row.get(key) or "").strip()
    if not raw:
        return None
    try:
        value = float(raw)
    except ValueError:
        return None
    return value if value > 1.0 else None


_ODDS_COLUMN_PRIORITY = (
    ("avg_closing", ("AvgCH", "AvgCD", "AvgCA")),
    ("bet365_closing", ("B365CH", "B365CD", "B365CA")),
    ("avg_opening", ("AvgH", "AvgD", "AvgA")),
    ("bet365_opening", ("B365H", "B365D", "B365A")),
    # Legacy Football-Data average-price columns used by older seasons/files.
    ("legacy_average", ("BbAvH", "BbAvD", "BbAvA")),
)


_TOTALS_ODDS_COLUMN_PRIORITY = (
    ("avg_closing", ("AvgC>2.5", "AvgC<2.5")),
    ("bet365_closing", ("B365C>2.5", "B365C<2.5")),
    ("avg_opening", ("Avg>2.5", "Avg<2.5")),
    ("bet365_opening", ("B365>2.5", "B365<2.5")),
    ("legacy_average", ("BbAv>2.5", "BbAv<2.5")),
)


def _extract_historical_total_odds(row: dict[str, str]) -> dict[str, Any] | None:
    """Select one complete over/under 2.5 market; never mix sources or times."""
    for source, columns in _TOTALS_ODDS_COLUMN_PRIORITY:
        prices = [_number(row, column) for column in columns]
        if all(price is not None for price in prices):
            return {
                "over": prices[0],
                "under": prices[1],
                "source": f"Football-Data.co.uk {source} total-goals odds",
                "source_columns": {"over": columns[0], "under": columns[1]},
                "odds_timing": "closing" if source.endswith("closing") else (
                    "opening" if source.endswith("opening") else "legacy_unspecified"
                ),
            }
    return None



def _extract_historical_odds(row: dict[str, str]) -> dict[str, Any]:
    """Select one complete 1X2 market snapshot; never mix sources or timestamps."""
    for source, columns in _ODDS_COLUMN_PRIORITY:
        prices = [_number(row, column) for column in columns]
        if all(price is not None for price in prices):
            return {
                "home": prices[0],
                "draw": prices[1],
                "away": prices[2],
                "source": f"Football-Data.co.uk {source} odds",
                "source_columns": {
                    "home": columns[0], "draw": columns[1], "away": columns[2],
                },
                "odds_timing": "closing" if source.endswith("closing") else (
                    "opening" if source.endswith("opening") else "legacy_unspecified"
                ),
            }
    return {
        "home": None, "draw": None, "away": None,
        "source": None, "source_columns": {},
        "odds_timing": None,
    }


def parse_football_data_csv(
    content: str,
    *,
    league_id: int,
    from_date: str,
    to_date: str,
) -> list[dict[str, Any]]:
    """Convert Football-Data.co.uk rows into API-Football-like finished fixtures."""
    start, end = date.fromisoformat(from_date), date.fromisoformat(to_date)
    reader = csv.DictReader(io.StringIO(content.lstrip("\ufeff")))
    required = {"Date", "HomeTeam", "AwayTeam", "FTHG", "FTAG"}
    if not reader.fieldnames or not required.issubset(set(reader.fieldnames)):
        raise ValueError("CSV schema mismatch: required match result columns are missing.")

    parsed: list[tuple[date, dict[str, str], int, int]] = []
    team_names: set[str] = set()
    for row in reader:
        match_date = _parse_match_date(row.get("Date") or "")
        if match_date is None:
            continue
        try:
            home_goals = int(row["FTHG"])
            away_goals = int(row["FTAG"])
        except (ValueError, TypeError, KeyError):
            continue
        home_name = (row.get("HomeTeam") or "").strip()
        away_name = (row.get("AwayTeam") or "").strip()
        if not home_name or not away_name or not (start <= match_date <= end):
            continue
        parsed.append((match_date, row, home_goals, away_goals))
        team_names.update((home_name, away_name))

    team_ids = {name: index + 1 for index, name in enumerate(sorted(team_names, key=_team_key))}
    fixtures: list[dict[str, Any]] = []
    for index, (match_date, row, home_goals, away_goals) in enumerate(
        sorted(parsed, key=lambda item: item[0]), start=1
    ):
        home_name = row["HomeTeam"].strip()
        away_name = row["AwayTeam"].strip()
        odds = _extract_historical_odds(row)
        total_odds = _extract_historical_total_odds(row)
        if total_odds:
            odds["totals_2_5"] = total_odds
        fixtures.append({
            "fixture": {
                "id": index,
                "date": datetime.combine(match_date, datetime.min.time()).isoformat() + "Z",
                "status": {"short": "FT"},
            },
            "league": {"id": league_id, "name": LEAGUE_NAMES.get(league_id, f"League {league_id}")},
            "teams": {
                "home": {"id": team_ids[home_name], "name": home_name},
                "away": {"id": team_ids[away_name], "name": away_name},
            },
            "goals": {"home": home_goals, "away": away_goals},
            "historical_odds": odds,
            "data_source": SOURCE_NAME,
        })
    return fixtures


async def fetch_football_data_fixtures(
    *,
    league_id: int,
    season: int,
    from_date: str,
    to_date: str,
) -> dict[str, Any]:
    """Fetch one season/division CSV and return normalized finished fixtures."""
    division = DIVISIONS.get(league_id)
    if not division:
        return {
            "success": False,
            "error": f"Football-Data.co.uk mapping is not configured for league_id={league_id}.",
        }
    if season < 1993 or season > 2098:
        return {"success": False, "error": "Season must be a four-digit starting year."}
    season_code = f"{season % 100:02d}{(season + 1) % 100:02d}"
    url = f"{BASE_URL}/{season_code}/{division}.csv"
    try:
        async with httpx.AsyncClient(timeout=25.0, follow_redirects=True) as client:
            response = await client.get(url, headers={"User-Agent": "MyAnalytics-Football/1.0"})
            response.raise_for_status()
        try:
            content = response.content.decode("utf-8-sig")
        except UnicodeDecodeError:
            content = response.content.decode("latin-1")
        fixtures = parse_football_data_csv(
            content, league_id=league_id, from_date=from_date, to_date=to_date
        )
        diagnostic_reader = csv.DictReader(io.StringIO(content.lstrip("\ufeff")))
        diagnostic_rows = list(diagnostic_reader)
        date_samples = list(dict.fromkeys((row.get("Date") or "").strip() for row in diagnostic_rows if (row.get("Date") or "").strip()))[:5]
        rows_with_parseable_dates = sum(_parse_match_date(row.get("Date") or "") is not None for row in diagnostic_rows)
    except httpx.HTTPStatusError as exc:
        return {
            "success": False,
            "error": f"Historical CSV returned HTTP {exc.response.status_code}.",
            "source": SOURCE_NAME,
            "url": url,
        }
    except (httpx.HTTPError, ValueError) as exc:
        return {"success": False, "error": f"Could not load historical CSV: {exc}", "source": SOURCE_NAME, "url": url}
    if not fixtures:
        return {
            "success": False,
            "error": "CSV was downloaded but no completed matches were parsed in the requested date range.",
            "source": SOURCE_NAME,
            "url": url,
            "diagnostics": {
                "csv_rows": len(diagnostic_rows),
                "rows_with_parseable_dates": rows_with_parseable_dates,
                "date_samples": date_samples,
                "requested_from": from_date,
                "requested_to": to_date,
                "csv_columns": diagnostic_reader.fieldnames,
            },
        }
    return {
        "success": True,
        "source": SOURCE_NAME,
        "url": url,
        "data": fixtures,
        "fixtures_count": len(fixtures),
        "csv_rows": len(diagnostic_rows),
        "rows_with_parseable_dates": rows_with_parseable_dates,
        "date_samples": date_samples,
        "odds_available": sum(
            all((item.get("historical_odds") or {}).get(key) for key in ("home", "draw", "away"))
            for item in fixtures
        ),
        "totals_odds_available": sum(
            bool((item.get("historical_odds") or {}).get("totals_2_5"))
            for item in fixtures
        ),
    }
