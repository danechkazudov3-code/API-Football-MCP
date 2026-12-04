"""Evaluate a historical xG-driven Poisson model using the openplay CC-BY dataset.

This is an offline research pipeline only. It does not feed live predictions or
write to the prediction journal. Data is downloaded by the pinned openplay
package, which verifies the release checksums.
"""
from __future__ import annotations

import asyncio
import math
import re
import sys
import unicodedata
from pathlib import Path
from collections import defaultdict
from datetime import date
from typing import Any


ROOT_DIR = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = ROOT_DIR / "scripts"
for _path in (str(ROOT_DIR), str(SCRIPTS_DIR)):
    if _path not in sys.path:
        sys.path.insert(0, _path)

from run_historical_evaluation import (
    OUTCOME_KEYS,
    SEASONS,
    _evaluate_predictions,
    _fit_temperature_1x2,
    _fit_temperature_over25,
    _paired_bootstrap_mean_ci,
    _temperature_scale_1x2,
    _temperature_scale_binary,
)
from tools.backtesting import _no_vig_1x2, run_walk_forward_backtest
from tools.football_data_provider import DIVISIONS, fetch_football_data_fixtures


COMPETITIONS = {
    39: "eng",
    140: "esp",
    135: "ita",
    78: "ger",
    61: "fra",
}
OPENPLAY_TO_LEAGUE = {value: key for key, value in COMPETITIONS.items()}
TARGET_SEASONS = (2023, 2024, 2025)

# Exact aliases only. Unmatched names are deliberately left without market odds.
TEAM_ALIASES = {
    "man united": "manchester united",
    "man utd": "manchester united",
    "man city": "manchester city",
    "wolves": "wolverhampton wanderers",
    "west ham": "west ham united",
    "brighton": "brighton and hove albion",
    "tottenham": "tottenham hotspur",
    "newcastle": "newcastle united",
    "leicester": "leicester city",
    "norwich": "norwich city",
    "stoke": "stoke city",
    "swansea": "swansea city",
    "qpr": "queens park rangers",
    "nottm forest": "nottingham forest",
    "notts forest": "nottingham forest",
    "west brom": "west bromwich albion",
    "ath madrid": "atletico madrid",
    "ath bilbao": "athletic club",
    "bilbao": "athletic club",
    "la coruna": "deportivo la coruna",
    "sociedad": "real sociedad",
    "inter milan": "inter",
    "internazionale": "inter",
    "ac milan": "milan",
    "as roma": "roma",
    "hellas verona": "verona",
    "bayern": "bayern munich",
    "borussia dortmund": "dortmund",
    "borussia monchengladbach": "monchengladbach",
    "m gladbach": "monchengladbach",
    "mgladbach": "monchengladbach",
    "mainz 05": "mainz",
    "fc koln": "cologne",
    "koln": "cologne",
    "ein frankfurt": "eintracht frankfurt",
    "leverkusen": "bayer leverkusen",
    "paris saint germain": "paris sg",
    "psg": "paris sg",
    "olympique lyonnais": "lyon",
    "olympique marseille": "marseille",
    "st etienne": "saint etienne",
    "saint-etienne": "saint etienne",
}


def _team_key(value: Any) -> str:
    decomposed = unicodedata.normalize("NFKD", str(value or ""))
    ascii_value = decomposed.encode("ascii", "ignore").decode("ascii").casefold()
    normalized = " ".join(re.sub(r"[^a-z0-9]+", " ", ascii_value).split())
    return TEAM_ALIASES.get(normalized, normalized)


def _records(frame: Any) -> list[dict[str, Any]]:
    if hasattr(frame, "to_dict"):
        return frame.to_dict("records")
    return list(frame or [])


def _date_key(value: Any) -> str:
    return str(value or "")[:10]


def _finite_nonnegative(value: Any, *, maximum: float = 10.0) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(number) or not 0.0 <= number <= maximum:
        return None
    return number


def _build_market_index(fixtures: list[dict[str, Any]]) -> tuple[dict[tuple[int, str, str, str], dict[str, Any]], set[tuple[int, str, str, str]]]:
    index: dict[tuple[int, str, str, str], dict[str, Any]] = {}
    duplicates: set[tuple[int, str, str, str]] = set()
    for item in fixtures:
        parts = item.get("fixture") or {}
        teams = item.get("teams") or {}
        home = teams.get("home") or {}
        away = teams.get("away") or {}
        league_id = (item.get("league") or {}).get("id")
        if league_id is None:
            continue
        key = (
            int(league_id),
            _date_key(parts.get("date")),
            _team_key(home.get("name")),
            _team_key(away.get("name")),
        )
        if not all(key):
            continue
        if key in index:
            duplicates.add(key)
            index.pop(key, None)
        elif key not in duplicates:
            index[key] = item
    return index, duplicates


def build_xg_fixtures(
    match_rows: list[dict[str, Any]],
    team_rows: list[dict[str, Any]],
    issue_rows: list[dict[str, Any]],
    market_fixtures: list[dict[str, Any]],
) -> dict[str, Any]:
    """Build leakage-safe fixtures; exclude known event issues and invalid xG."""
    target_season_codes = {f"{year % 100:02d}{(year + 1) % 100:02d}" for year in TARGET_SEASONS}
    issues = {
        (str(row.get("comp") or ""), str(row.get("season") or ""), str(row.get("match_id")))
        for row in issue_rows
        if row.get("match_id") is not None
        and str(row.get("comp") or "") in OPENPLAY_TO_LEAGUE
        and str(row.get("season") or "") in target_season_codes
    }
    team_by_match: dict[tuple[str, str, str], dict[str, dict[str, Any]]] = defaultdict(dict)
    for row in team_rows:
        match_key = (
            str(row.get("comp") or ""),
            str(row.get("season") or ""),
            str(row.get("match_id") or ""),
        )
        side = str(row.get("side") or "").casefold()
        if all(match_key) and side in {"home", "away"}:
            team_by_match[match_key][side] = row

    market_index, duplicate_market_keys = _build_market_index(market_fixtures)
    stable_ids: dict[tuple[int, str], int] = {}
    output = []
    skipped = {
        "known_data_issue": 0,
        "missing_team_stats": 0,
        "invalid_xg": 0,
        "score_mismatch": 0,
        "market_score_mismatch": 0,
        "duplicate_market_key": 0,
    }
    coverage: dict[str, int] = defaultdict(int)
    odds_matched = 0
    odds_complete = 0

    for row in match_rows:
        comp = str(row.get("comp") or "")
        league_id = OPENPLAY_TO_LEAGUE.get(comp)
        if league_id is None:
            continue
        season_code = str(row.get("season") or "")
        if season_code not in {f"{year % 100:02d}{(year + 1) % 100:02d}" for year in TARGET_SEASONS}:
            continue
        if row.get("in_v1_scope") is not None and not bool(row.get("in_v1_scope")):
            continue
        match_id = str(row.get("match_id") or "")
        if not match_id:
            continue
        match_key = (comp, season_code, match_id)
        if match_key in issues:
            skipped["known_data_issue"] += 1
            continue
        sides = team_by_match.get(match_key, {})
        home_stats, away_stats = sides.get("home"), sides.get("away")
        if not home_stats or not away_stats:
            skipped["missing_team_stats"] += 1
            continue

        xg_home = _finite_nonnegative(home_stats.get("xg"))
        xg_away = _finite_nonnegative(away_stats.get("xg"))
        xga_home = _finite_nonnegative(home_stats.get("xg_against"))
        xga_away = _finite_nonnegative(away_stats.get("xg_against"))
        if None in (xg_home, xg_away, xga_home, xga_away):
            skipped["invalid_xg"] += 1
            continue
        if abs(xga_home - xg_away) > 0.02 or abs(xga_away - xg_home) > 0.02:
            skipped["invalid_xg"] += 1
            continue

        try:
            home_goals = int(row.get("home_score_90"))
            away_goals = int(row.get("away_score_90"))
        except (TypeError, ValueError):
            skipped["score_mismatch"] += 1
            continue
        try:
            home_stats_goals = int(home_stats.get("goals_for"))
            away_stats_goals = int(away_stats.get("goals_for"))
        except (TypeError, ValueError):
            skipped["score_mismatch"] += 1
            continue
        if home_stats_goals != home_goals or away_stats_goals != away_goals:
            skipped["score_mismatch"] += 1
            continue

        home_name = str(row.get("home_team") or "")
        away_name = str(row.get("away_team") or "")
        if not home_name or not away_name:
            continue
        home_key = (league_id, _team_key(home_name))
        away_key = (league_id, _team_key(away_name))
        for key in (home_key, away_key):
            if key not in stable_ids:
                stable_ids[key] = len(stable_ids) + 1

        match_date = _date_key(row.get("date"))
        market_key = (league_id, match_date, _team_key(home_name), _team_key(away_name))
        historical_odds = None
        market_match = market_index.get(market_key)
        if market_key in duplicate_market_keys:
            skipped["duplicate_market_key"] += 1
        elif market_match:
            market_score = market_match.get("goals") or {}
            if (
                market_score.get("home") == home_goals
                and market_score.get("away") == away_goals
            ):
                historical_odds = market_match.get("historical_odds")
                if historical_odds:
                    odds_matched += 1
                    if _no_vig_1x2(historical_odds):
                        odds_complete += 1
            else:
                skipped["market_score_mismatch"] += 1

        coverage[f"{league_id}:{season_code}"] += 1
        output.append({
            "fixture": {
                "id": match_id,
                "date": match_date + "T12:00:00+00:00",
                "status": {"short": "FT"},
            },
            "league": {"id": league_id, "name": row.get("competition")},
            "teams": {
                "home": {"id": stable_ids[home_key], "name": home_name},
                "away": {"id": stable_ids[away_key], "name": away_name},
            },
            "goals": {"home": home_goals, "away": away_goals},
            "xg_home": xg_home,
            "xg_away": xg_away,
            "historical_odds": historical_odds,
            "data_source": "openplay data-v0.1.0",
        })

    return {
        "fixtures": output,
        "coverage": dict(sorted(coverage.items())),
        "odds_matched": odds_matched,
        "odds_complete_1x2": odds_complete,
        "odds_coverage": f"{odds_complete}/{len(output)}",
        "skipped": skipped,
        "known_issue_match_ids": len(issues),
    }


async def _fetch_market_fixtures() -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    requests = [
        (league_id, season, dates)
        for season, dates in SEASONS.items()
        if season in TARGET_SEASONS
        for league_id in sorted(COMPETITIONS)
    ]
    results = await asyncio.gather(*(
        fetch_football_data_fixtures(
            league_id=league_id,
            season=season,
            from_date=dates[0],
            to_date=dates[1],
        )
        for league_id, season, dates in requests
    ))
    fixtures: list[dict[str, Any]] = []
    failures = []
    for (league_id, season, _dates), result in zip(requests, results):
        if not result.get("success"):
            failures.append({
                "league_id": league_id,
                "season": season,
                "error": result.get("error"),
            })
            continue
        fixtures.extend(result.get("data") or [])
    return fixtures, failures


def _model_pair_differences(
    xg_rows: list[dict[str, Any]],
    goals_rows: list[dict[str, Any]],
    *,
    xg_temperature: float,
    goals_temperature: float,
    xg_over_temperature: float,
    goals_over_temperature: float,
) -> dict[str, Any]:
    goals_by_id = {str(row.get("fixture_id")): row for row in goals_rows}
    xg_by_id = {str(row.get("fixture_id")): row for row in xg_rows}
    common = sorted(set(xg_by_id) & set(goals_by_id))
    if len(common) != len(xg_by_id) or len(common) != len(goals_by_id):
        raise ValueError("Goals and xG models did not evaluate the exact same fixture set.")
    ll_differences = []
    brier_differences = []
    over_ll_differences = []
    over_brier_differences = []
    for fixture_id in common:
        xg_row, goals_row = xg_by_id[fixture_id], goals_by_id[fixture_id]
        actual = xg_row["actual_result"]
        if actual != goals_row["actual_result"]:
            raise ValueError(f"Outcome mismatch for fixture {fixture_id}.")
        if bool(xg_row["actual_over_2_5"]) != bool(goals_row["actual_over_2_5"]):
            raise ValueError(f"Total-goals outcome mismatch for fixture {fixture_id}.")
        xg_probs = _temperature_scale_1x2(xg_row["probabilities"], xg_temperature)
        goals_probs = _temperature_scale_1x2(goals_row["probabilities"], goals_temperature)
        ll_differences.append(
            -math.log(max(1e-9, xg_probs[actual]))
            + math.log(max(1e-9, goals_probs[actual]))
        )
        xg_brier = sum(
            (xg_probs[key] - float(actual == key)) ** 2 for key in OUTCOME_KEYS
        )
        goals_brier = sum(
            (goals_probs[key] - float(actual == key)) ** 2 for key in OUTCOME_KEYS
        )
        brier_differences.append(xg_brier - goals_brier)
        xg_over = _temperature_scale_binary(
            xg_row["probabilities"]["over_2_5"], xg_over_temperature
        )
        goals_over = _temperature_scale_binary(
            goals_row["probabilities"]["over_2_5"], goals_over_temperature
        )
        actual_over = bool(xg_row["actual_over_2_5"])
        over_ll_differences.append(
            -math.log(max(1e-9, xg_over if actual_over else 1.0 - xg_over))
            + math.log(max(1e-9, goals_over if actual_over else 1.0 - goals_over))
        )
        over_brier_differences.append(
            (xg_over - float(actual_over)) ** 2
            - (goals_over - float(actual_over)) ** 2
        )
    return {
        "matches_compared": len(common),
        "interpretation": "Positive xG-minus-goals differences mean the xG model is worse for the corresponding 1X2 or totals metric.",
        "model_minus_goals_log_loss": (
            sum(ll_differences) / len(ll_differences) if ll_differences else None
        ),
        "model_minus_goals_log_loss_paired_bootstrap_95ci": _paired_bootstrap_mean_ci(
            ll_differences, seed=20261206
        ),
        "model_minus_goals_brier": (
            sum(brier_differences) / len(brier_differences) if brier_differences else None
        ),
        "model_minus_goals_brier_paired_bootstrap_95ci": _paired_bootstrap_mean_ci(
            brier_differences, seed=20261207
        ),
        "model_minus_goals_over_2_5_log_loss": (
            sum(over_ll_differences) / len(over_ll_differences) if over_ll_differences else None
        ),
        "model_minus_goals_over_2_5_log_loss_paired_bootstrap_95ci": _paired_bootstrap_mean_ci(
            over_ll_differences, seed=20261208
        ),
        "model_minus_goals_over_2_5_brier": (
            sum(over_brier_differences) / len(over_brier_differences) if over_brier_differences else None
        ),
        "model_minus_goals_over_2_5_brier_paired_bootstrap_95ci": _paired_bootstrap_mean_ci(
            over_brier_differences, seed=20261209
        ),
    }


async def main() -> None:
    import openplay as op

    print("Loading the pinned openplay data release (CC-BY 4.0)...")
    match_rows = _records(op.matches())
    team_rows = _records(op.team_match_stats())
    issue_rows = _records(op.data_issues())
    market_fixtures, market_failures = await _fetch_market_fixtures()

    built = build_xg_fixtures(match_rows, team_rows, issue_rows, market_fixtures)
    fixtures = built["fixtures"]
    if len(fixtures) < 1000:
        raise SystemExit(f"Insufficient clean xG fixtures: {len(fixtures)}.")

    goals = run_walk_forward_backtest(fixtures, history_feature="goals")
    xg = run_walk_forward_backtest(fixtures, history_feature="xg")
    goals_predictions = goals.get("predictions") or []
    xg_predictions = xg.get("predictions") or []
    if not goals_predictions or not xg_predictions:
        raise SystemExit("Insufficient walk-forward prediction samples.")

    training_goals = [
        row for row in goals_predictions
        if "2023-08-01" <= str(row.get("date", ""))[:10] <= "2025-06-30"
    ]
    holdout_goals = [
        row for row in goals_predictions
        if "2025-08-01" <= str(row.get("date", ""))[:10] <= "2026-06-30"
    ]
    training_xg = [
        row for row in xg_predictions
        if "2023-08-01" <= str(row.get("date", ""))[:10] <= "2025-06-30"
    ]
    holdout_xg = [
        row for row in xg_predictions
        if "2025-08-01" <= str(row.get("date", ""))[:10] <= "2026-06-30"
    ]
    if min(len(training_goals), len(holdout_goals), len(training_xg), len(holdout_xg)) < 100:
        raise SystemExit("Training or holdout sample is too small for a meaningful xG evaluation.")

    goals_temp = _fit_temperature_1x2(training_goals)
    goals_over_temp = _fit_temperature_over25(training_goals)
    xg_temp = _fit_temperature_1x2(training_xg)
    xg_over_temp = _fit_temperature_over25(training_xg)

    output = {
        "status": "EXPERIMENTAL_RESEARCH_ONLY",
        "data_provider": "openplay data-v0.1.0 (CC-BY 4.0; credit openplay (Noah Bair))",
        "source_release": "https://github.com/nlbair/openplay/releases/tag/data-v0.1.0",
        "source_license": "CC-BY 4.0",
        "source_limitations": [
            "Preview release; snapshot through 2025/26, not a live feed.",
            "Only matches with event data are available; known gaps are excluded.",
            "All matches listed in data_issues.csv are excluded.",
            "The openplay xG model is a separate provider model and has not been validated against StatZ.",
            "Football-Data.co.uk odds are historical market references, not PARI prices.",
        ],
        "method": {
            "goal_model": "Existing chronological goals-based Poisson baseline.",
            "xg_model": "Same Poisson engine with prior-match xG/xGA replacing goals-for/goals-against history; actual goals remain the target.",
            "history": "Chronological; all fixtures on the same calendar day are forecast before any same-day result is added.",
            "calibration": "Separate one-parameter temperature scaling fitted on 2023/24 and 2024/25 only.",
            "holdout": "2025/26; no holdout outcomes used for fitting.",
            "comparison": "Same clean openplay fixture sample and same-match market prices where available.",
        },
        "fixtures": {
            "clean_xg_fixtures": len(fixtures),
            "goals_model_predictions": len(goals_predictions),
            "xg_model_predictions": len(xg_predictions),
            "training_goals": len(training_goals),
            "training_xg": len(training_xg),
            "holdout_goals": len(holdout_goals),
            "holdout_xg": len(holdout_xg),
            "market_odds_coverage_complete_1x2": built["odds_coverage"],
            "market_odds_matched_any": built["odds_matched"],
            "coverage_by_league_season": built["coverage"],
            "skipped": built["skipped"],
            "known_issue_match_ids": built["known_issue_match_ids"],
            "market_data_failures": market_failures,
        },
        "calibration": {
            "goals_temperature_1x2": goals_temp,
            "goals_temperature_over_2_5": goals_over_temp,
            "xg_temperature_1x2": xg_temp,
            "xg_temperature_over_2_5": xg_over_temp,
        },
        "holdout_goals_raw": _evaluate_predictions(holdout_goals),
        "holdout_goals_calibrated": _evaluate_predictions(
            holdout_goals,
            temperature_1x2=goals_temp,
            temperature_over25=goals_over_temp,
        ),
        "holdout_xg_raw": _evaluate_predictions(holdout_xg),
        "holdout_xg_calibrated": _evaluate_predictions(
            holdout_xg,
            temperature_1x2=xg_temp,
            temperature_over25=xg_over_temp,
        ),
        "holdout_xg_vs_goals_calibrated": _model_pair_differences(
            holdout_xg,
            holdout_goals,
            xg_temperature=xg_temp,
            goals_temperature=goals_temp,
            xg_over_temperature=xg_over_temp,
            goals_over_temperature=goals_over_temp,
        ),
        "profitability_evaluated": False,
        "warning": (
            "Research comparison only. No ROI, CLV or PARI strategy is evaluated. "
            "Do not enable VALUE_BET based on this report."
        ),
    }
    import json
    from pathlib import Path

    Path("xg_historical_backtest_report.json").write_text(
        json.dumps(output, ensure_ascii=False, indent=2, default=str),
        encoding="utf-8",
    )
    print(json.dumps(output, ensure_ascii=False, indent=2, default=str))


if __name__ == "__main__":
    asyncio.run(main())
