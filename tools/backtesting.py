"""Chronological walk-forward evaluation for historical football fixtures.

Every forecast is made before the fixture is added to team/league history.
This evaluates probability quality only; profitability requires historical odds.
"""
from __future__ import annotations
import math
from typing import Any
from tools.poisson_model import (
    forecast_from_recent_form,
    adjust_recent_form_for_opponents,
    adjust_recent_xg_form,
)
from tools.football_data_provider import fetch_football_data_fixtures


FINISHED = {"FT", "AET", "PEN"}


def _fixture_parts(item: dict[str, Any]) -> tuple[str, int, int, int, int] | None:
    fixture = item.get("fixture") or {}
    if (fixture.get("status") or {}).get("short") not in FINISHED:
        return None
    teams = item.get("teams") or {}
    home = (teams.get("home") or {}).get("id")
    away = (teams.get("away") or {}).get("id")
    goals = item.get("goals") or {}
    hg, ag = goals.get("home"), goals.get("away")
    if home is None or away is None or hg is None or ag is None:
        return None
    return str(fixture.get("date") or ""), int(home), int(away), int(hg), int(ag)


def _form(
    history: list[dict[str, Any]],
    team_name: str,
    limit: int,
    *,
    venue_specific: bool = False,
    venue_filter: str | None = None,
    include_xg: bool = False,
) -> dict[str, Any]:
    recent = history[-limit:]
    if not recent:
        return {"available": False, "team": team_name, "matches_played": 0, "matches": []}
    form = {
        "available": True, "team": team_name, "matches_played": len(recent),
        "venue_specific": venue_specific,
        "venue_filter": venue_filter,
        "average_goals_scored": sum(x["scored"] for x in recent) / len(recent),
        "average_goals_conceded": sum(x["conceded"] for x in recent) / len(recent),
        "matches": recent,
    }
    if include_xg:
        # Use the same time decay, minimum coverage and venue filtering as the
        # live PitchAPI enrichment. xG is blended later by forecast_from_recent_form.
        form.update(adjust_recent_xg_form(
            {"recent_matches": recent}, venue=venue_filter
        ))
    return form


def _season_team_rates(
    history: list[dict[str, Any]],
    *,
    league_baseline: float | None = None,
    prior_matches: float = 5.0,
    min_venue_matches: int = 3,
) -> dict[str, Any]:
    """Build leakage-free, venue-specific rates with a league-prior shrinkage."""
    home_rows = [row for row in history if row.get("venue") == "home"]
    away_rows = [row for row in history if row.get("venue") == "away"]
    if prior_matches < 0 or min_venue_matches < 1:
        raise ValueError("prior_matches must be non-negative and min_venue_matches positive.")
    try:
        baseline = float(league_baseline)
    except (TypeError, ValueError):
        baseline = 1.35
    if not math.isfinite(baseline) or not 0.5 <= baseline <= 2.5:
        baseline = 1.35
    if len(home_rows) < min_venue_matches or len(away_rows) < min_venue_matches:
        return {
            "available": False,
            "home_matches": len(home_rows),
            "away_matches": len(away_rows),
            "minimum_venue_matches": min_venue_matches,
            "prior_goals_per_team_match": baseline,
        }

    def shrunk_average(rows: list[dict[str, Any]], key: str) -> float:
        observed_total = sum(float(row[key]) for row in rows)
        return (observed_total + baseline * prior_matches) / (len(rows) + prior_matches)

    return {
        "available": True,
        "scored_home": shrunk_average(home_rows, "scored"),
        "conceded_home": shrunk_average(home_rows, "conceded"),
        "scored_away": shrunk_average(away_rows, "scored"),
        "conceded_away": shrunk_average(away_rows, "conceded"),
        "home_matches": len(home_rows),
        "away_matches": len(away_rows),
        "prior_matches": prior_matches,
        "prior_goals_per_team_match": baseline,
        "minimum_venue_matches": min_venue_matches,
    }


def _historical_opponent_strengths(
    team_history: dict[tuple[str, int], list[dict[str, Any]]],
    league_id: str,
    league_baseline: float,
) -> dict[int, dict[str, float]]:
    """Estimate shrunk opponent indices using only results before the forecast date."""
    strengths = {}
    for (history_league, team_id), history in team_history.items():
        if history_league != league_id or not history:
            continue
        count = len(history)
        attack_rate = sum(row["scored"] for row in history) / count
        defence_rate = sum(row["conceded"] for row in history) / count
        shrink = count / (count + 5.0)
        strengths[team_id] = {
            "attack_index": 1.0 + (attack_rate / league_baseline - 1.0) * shrink,
            "defence_index": 1.0 + (defence_rate / league_baseline - 1.0) * shrink,
        }
    return strengths


def _no_vig_total_2_5(odds: dict[str, Any] | None) -> dict[str, float] | None:
    """Remove overround from a complete, single-source O/U 2.5 market."""
    totals = (odds or {}).get("totals_2_5") or {}
    try:
        over = float(totals["over"])
        under = float(totals["under"])
    except (KeyError, TypeError, ValueError):
        return None
    if not (
        math.isfinite(over) and math.isfinite(under)
        and over > 1.0 and under > 1.0
    ):
        return None
    implied_over, implied_under = 1.0 / over, 1.0 / under
    total = implied_over + implied_under
    if not math.isfinite(total) or total <= 0.0:
        return None
    return {
        "over_2_5": implied_over / total,
        "under_2_5": implied_under / total,
    }


def _no_vig_1x2(odds: dict[str, Any] | None) -> dict[str, float] | None:
    """Normalize a complete same-source 1X2 price triplet to no-vig probabilities."""
    if not odds:
        return None
    try:
        decimal_odds = {key: float(odds[key]) for key in ("home", "draw", "away")}
    except (KeyError, TypeError, ValueError):
        return None
    if not all(math.isfinite(value) and value > 1.0 for value in decimal_odds.values()):
        return None
    inverse = {key: 1.0 / value for key, value in decimal_odds.items()}
    if not all(math.isfinite(value) and value > 0 for value in inverse.values()):
        return None
    overround = sum(inverse.values())
    if overround <= 0:
        return None
    return {key: value / overround for key, value in inverse.items()}


def _safe_log(value: float) -> float:
    return math.log(max(1e-12, min(1.0, value)))


def _calibration_bins(
    predicted: list[float],
    observed: list[int],
    *,
    bin_count: int = 10,
) -> dict[str, Any]:
    """Summarize reliability by equal-width probability bins (descriptive, not proof)."""
    if bin_count < 1:
        raise ValueError("bin_count must be at least 1.")
    if len(predicted) != len(observed):
        raise ValueError("predicted and observed must have equal lengths.")
    buckets: list[list[tuple[float, int]]] = [[] for _ in range(bin_count)]
    for probability, outcome in zip(predicted, observed):
        try:
            p, y_value = float(probability), float(outcome)
        except (TypeError, ValueError):
            continue
        if (
            not math.isfinite(p) or not 0.0 <= p <= 1.0
            or not math.isfinite(y_value) or y_value not in (0.0, 1.0)
        ):
            continue
        index = min(int(p * bin_count), bin_count - 1)
        buckets[index].append((p, int(y_value)))
    valid_count = sum(len(bucket) for bucket in buckets)
    if not valid_count:
        return {"count": 0, "expected_calibration_error": None, "bins": []}
    bins = []
    weighted_gap = 0.0
    for index, bucket in enumerate(buckets):
        if not bucket:
            continue
        mean_probability = sum(item[0] for item in bucket) / len(bucket)
        observed_frequency = sum(item[1] for item in bucket) / len(bucket)
        gap = abs(mean_probability - observed_frequency)
        weighted_gap += len(bucket) / valid_count * gap
        bins.append({
            "lower_bound": index / bin_count,
            "upper_bound": (index + 1) / bin_count,
            "count": len(bucket),
            "mean_predicted_probability": round(mean_probability, 6),
            "observed_frequency": round(observed_frequency, 6),
            "absolute_gap": round(gap, 6),
        })
    return {
        "count": valid_count,
        "expected_calibration_error": round(weighted_gap, 6),
        "bins": bins,
    }




def run_walk_forward_backtest(
    fixtures: list[dict[str, Any]],
    *,
    min_history: int = 5,
    history_window: int = 10,
    home_advantage: float = 1.08,
    history_feature: str = "goals",
) -> dict[str, Any]:
    """Evaluate goals, xG-only, or the production 70/30 xG/goals recent-form blend."""
    if min_history < 1 or history_window < min_history:
        raise ValueError("Require 1 <= min_history <= history_window.")
    if history_feature not in {"goals", "xg", "xg_blend"}:
        raise ValueError("history_feature must be goals, xg, or xg_blend.")

    def feature_values(item: dict[str, Any]) -> tuple[float, float] | None:
        parts = _fixture_parts(item)
        if parts is None:
            return None
        if history_feature in {"goals", "xg_blend"}:
            if history_feature == "xg_blend":
                try:
                    home_xg = float(item["xg_home"])
                    away_xg = float(item["xg_away"])
                except (KeyError, TypeError, ValueError):
                    return None
                if not (
                    math.isfinite(home_xg) and math.isfinite(away_xg)
                    and 0.0 <= home_xg <= 10.0 and 0.0 <= away_xg <= 10.0
                ):
                    return None
            return float(parts[3]), float(parts[4])
        try:
            home_xg = float(item["xg_home"])
            away_xg = float(item["xg_away"])
        except (KeyError, TypeError, ValueError):
            return None
        if not (math.isfinite(home_xg) and math.isfinite(away_xg)):
            return None
        if not (0.0 <= home_xg <= 10.0 and 0.0 <= away_xg <= 10.0):
            return None
        return home_xg, away_xg

    valid_items = [item for item in fixtures if _fixture_parts(item)]
    skipped_missing_feature = sum(feature_values(item) is None for item in valid_items)
    ordered = sorted(
        (item for item in valid_items if feature_values(item) is not None),
        key=lambda item: _fixture_parts(item)[0],
    )
    team_history: dict[tuple[str, int], list[dict[str, Any]]] = {}
    league_history: dict[str, list[tuple[float, float]]] = {}
    predictions: list[dict[str, Any]] = []

    # Group by calendar day. Football-Data CSVs contain dates but no kickoff
    # times, so results from one matchday must not influence another forecast
    # from the same day.
    from itertools import groupby

    for match_day, day_iter in groupby(
        ordered,
        key=lambda item: (_fixture_parts(item) or ("", 0, 0, 0, 0))[0][:10],
    ):
        day_items = list(day_iter)
        day_results: list[tuple[str, int, int, int, int, dict[str, Any], float, float, float | None, float | None]] = []

        # Generate every forecast for this date using history strictly before it.
        for item in day_items:
            parts = _fixture_parts(item)
            if parts is None:
                continue
            date_value, home_id, away_id, hg, ag = parts
            feature_pair = feature_values(item)
            if feature_pair is None:
                continue
            history_home, history_away = feature_pair
            league_id = str((item.get("league") or {}).get("id", "unknown"))
            home_key, away_key = (league_id, home_id), (league_id, away_id)
            home_hist = team_history.get(home_key, [])
            away_hist = team_history.get(away_key, [])
            league_hist = league_history.get(league_id, [])

            if len(home_hist) >= min_history and len(away_hist) >= min_history and league_hist:
                total_feature = sum(h + a for h, a in league_hist)
                league_baseline = total_feature / (2 * len(league_hist))
                strengths = _historical_opponent_strengths(team_history, league_id, league_baseline)
                # Mirror the live analyzer: fetch the last N matches first, then
                # choose a venue split only when that recent window has >=3 games.
                home_recent = home_hist[-history_window:]
                away_recent = away_hist[-history_window:]
                home_venue = [row for row in home_recent if row.get("venue") == "home"]
                away_venue = [row for row in away_recent if row.get("venue") == "away"]
                home_uses_venue = len(home_venue) >= 3
                away_uses_venue = len(away_venue) >= 3
                home_source = home_venue if home_uses_venue else home_recent
                away_source = away_venue if away_uses_venue else away_recent
                include_xg = history_feature == "xg_blend"
                home_form = adjust_recent_form_for_opponents(
                    _form(
                        home_source, "home", history_window,
                        venue_specific=home_uses_venue,
                        venue_filter="home" if home_uses_venue else None,
                        include_xg=include_xg,
                    ),
                    strengths,
                )
                away_form = adjust_recent_form_for_opponents(
                    _form(
                        away_source, "away", history_window,
                        venue_specific=away_uses_venue,
                        venue_filter="away" if away_uses_venue else None,
                        include_xg=include_xg,
                    ),
                    strengths,
                )
                home_season_rates = _season_team_rates(home_hist, league_baseline=league_baseline)
                away_season_rates = _season_team_rates(away_hist, league_baseline=league_baseline)
                forecast = forecast_from_recent_form(
                    home_form, away_form,
                    home_team_rates=home_season_rates,
                    away_team_rates=away_season_rates,
                    league_baseline=league_baseline,
                    home_advantage=home_advantage,
                )
                if forecast.get("available"):
                    probabilities = forecast["market_probabilities"]
                    actual_result = "home_win" if hg > ag else "away_win" if hg < ag else "draw"
                    historical_odds = item.get("historical_odds") or {}
                    market_probabilities = _no_vig_1x2(historical_odds)
                    market_total_probabilities = _no_vig_total_2_5(historical_odds)
                    total_odds = historical_odds.get("totals_2_5") or {}
                    predictions.append({
                        "fixture_id": (item.get("fixture") or {}).get("id"),
                        "date": date_value, "league_id": league_id,
                        "probabilities": probabilities,
                        "market_probabilities": market_probabilities,
                        "market_total_probabilities": market_total_probabilities,
                        "historical_total_odds_source": total_odds.get("source"),
                        "historical_total_odds_timing": total_odds.get("odds_timing"),
                        "historical_odds_source": historical_odds.get("source"),
                        "historical_odds_timing": historical_odds.get("odds_timing"),
                        "model_method": forecast.get("method") or (forecast.get("goal_rates") or {}).get("method"),
                        "goal_rates": forecast.get("goal_rates"),
                        "season_rates_available": bool(home_season_rates.get("available") and away_season_rates.get("available")),
                        "actual_result": actual_result,
                        "actual_over_2_5": hg + ag >= 3,
                        "actual_score": [hg, ag],
                        "home_team": ((item.get("teams") or {}).get("home") or {}).get("name"),
                        "away_team": ((item.get("teams") or {}).get("away") or {}).get("name"),
                        "historical_odds": item.get("historical_odds"),
                        "history_feature": history_feature,
                    })
            xg_home = xg_away = None
            if history_feature == "xg_blend":
                xg_home = float(item["xg_home"])
                xg_away = float(item["xg_away"])
            elif history_feature == "goals":
                try:
                    xg_home = float(item["xg_home"])
                    xg_away = float(item["xg_away"])
                except (KeyError, TypeError, ValueError):
                    xg_home = xg_away = None
            day_results.append((
                league_id, home_id, away_id, hg, ag, item,
                history_home, history_away, xg_home, xg_away,
            ))

        # Only after all forecasts for this date are complete, add that day's results.
        for league_id, home_id, away_id, hg, ag, _item, history_home, history_away, xg_home, xg_away in day_results:
            date_value = _fixture_parts(_item)[0]
            home_row = {
                "date": date_value, "scored": history_home, "conceded": history_away,
                "opponent_id": away_id, "venue": "home",
            }
            away_row = {
                "date": date_value, "scored": history_away, "conceded": history_home,
                "opponent_id": home_id, "venue": "away",
            }
            if xg_home is not None and xg_away is not None:
                home_row.update({"xg_for": xg_home, "xg_against": xg_away})
                away_row.update({"xg_for": xg_away, "xg_against": xg_home})
            team_history.setdefault((league_id, home_id), []).append(home_row)
            team_history.setdefault((league_id, away_id), []).append(away_row)
            # Season baselines and opponent strengths remain based on actual goals.
            if history_feature == "xg":
                league_history.setdefault(league_id, []).append((history_home, history_away))
            else:
                league_history.setdefault(league_id, []).append((float(hg), float(ag)))

    if not predictions:
        return {
            "success": True, "status": "INSUFFICIENT_SAMPLE",
            "fixtures_received": len(fixtures), "fixtures_evaluated": 0,
            "fixtures_skipped_missing_feature": skipped_missing_feature,
            "history_feature": history_feature,
            "minimum_history": min_history,
            "reason": "Not enough earlier matches per team to make leakage-free forecasts.",
            "profitability_evaluated": False,
        }

    brier_1x2 = []
    log_loss_1x2 = []
    correct = 0
    brier_over = []
    for prediction in predictions:
        probs = prediction["probabilities"]
        actual = prediction["actual_result"]
        brier_1x2.append(sum((probs[key] - (1.0 if key == actual else 0.0)) ** 2
                             for key in ("home_win", "draw", "away_win")))
        log_loss_1x2.append(-_safe_log(probs[actual]))
        chosen = max(("home_win", "draw", "away_win"), key=lambda key: probs[key])
        correct += chosen == actual
        p_over = probs["over_2_5"]
        y_over = 1.0 if prediction["actual_over_2_5"] else 0.0
        brier_over.append((p_over - y_over) ** 2)

    n = len(predictions)
    outcome_keys = ("home_win", "draw", "away_win")
    calibration_1x2 = {
        key: _calibration_bins(
            [row["probabilities"][key] for row in predictions],
            [int(row["actual_result"] == key) for row in predictions],
        )
        for key in outcome_keys
    }
    calibration_1x2_counts = [
        item["expected_calibration_error"]
        for item in calibration_1x2.values()
        if item["expected_calibration_error"] is not None
    ]
    calibration = {
        "sample_size": n,
        "1x2_one_vs_rest": calibration_1x2,
        "1x2_macro_expected_calibration_error": (
            round(sum(calibration_1x2_counts) / len(calibration_1x2_counts), 6)
            if calibration_1x2_counts else None
        ),
        "over_2_5": _calibration_bins(
            [row["probabilities"]["over_2_5"] for row in predictions],
            [int(row["actual_over_2_5"]) for row in predictions],
        ),
        "binning": "10 equal-width probability bins; empty bins omitted",
        "warning": "Descriptive calibration diagnostics only. Small samples and binning noise prevent a validation claim.",
    }
    market_rows = [row for row in predictions if row.get("market_probabilities")]
    market_comparison = None
    if market_rows:
        model_market_ll = []
        closing_market_ll = []
        model_market_brier = []
        closing_market_brier = []
        for row in market_rows:
            model_probs = row["probabilities"]
            market_probs = row["market_probabilities"]
            actual = row["actual_result"]
            model_market_ll.append(-_safe_log(model_probs[actual]))
            market_actual_key = {"home_win": "home", "draw": "draw", "away_win": "away"}[actual]
            closing_market_ll.append(-_safe_log(market_probs[market_actual_key]))
            model_market_brier.append(sum(
                (model_probs[key] - (1.0 if key == actual else 0.0)) ** 2
                for key in ("home_win", "draw", "away_win")
            ))
            market_outcome_keys = {
                "home": "home_win", "draw": "draw", "away": "away_win",
            }
            closing_market_brier.append(sum(
                (market_probs[key] - (1.0 if market_outcome_keys[key] == actual else 0.0)) ** 2
                for key in ("home", "draw", "away")
            ))
        market_n = len(market_rows)
        model_ll_market_sample = sum(model_market_ll) / market_n
        market_ll = sum(closing_market_ll) / market_n
        model_brier_market_sample = sum(model_market_brier) / market_n
        market_brier = sum(closing_market_brier) / market_n
        source_counts: dict[str, int] = {}
        timing_counts: dict[str, int] = {}
        for row in market_rows:
            source = row.get("historical_odds_source") or "unknown"
            timing = row.get("historical_odds_timing") or "unknown"
            source_counts[source] = source_counts.get(source, 0) + 1
            timing_counts[timing] = timing_counts.get(timing, 0) + 1
        market_comparison = {
            "matches_compared": market_n,
            "odds_coverage": f"{market_n}/{n}",
            "model_log_loss": model_ll_market_sample,
            "market_no_vig_log_loss": market_ll,
            "model_minus_market_log_loss": model_ll_market_sample - market_ll,
            "model_brier": model_brier_market_sample,
            "market_no_vig_brier": market_brier,
            "model_minus_market_brier": model_brier_market_sample - market_brier,
            "odds_source_counts": source_counts,
            "odds_timing_counts": timing_counts,
            "interpretation": "Positive model_minus_market values mean the model scores worse than the no-vig market.",
        }
    return {
        "success": True, "status": "EVALUATED_PROBABILITY_QUALITY_ONLY",
        "fixtures_received": len(fixtures), "fixtures_evaluated": n,
        "fixtures_skipped_missing_feature": skipped_missing_feature,
        "history_feature": history_feature,
        "minimum_history": min_history, "history_window": history_window,
        "chronological_walk_forward": True,
        "calibration": calibration,
        "metrics": {
            "1x2_brier_score": sum(brier_1x2) / n,
            "1x2_log_loss": sum(log_loss_1x2) / n,
            "1x2_accuracy": correct / n,
            "over_2_5_brier_score": sum(brier_over) / n,
        },
        "predictions": predictions,
        "market_comparison": market_comparison,
        "profitability_evaluated": False,
        "odds_coverage": len(market_rows),
        "odds_coverage_total": n,
        "odds_coverage_rate": len(market_rows) / n if n else 0.0,
        "profitability_reason": "Historical closing odds may be present, but no timestamped opening/closing series is available; ROI and CLV are not calculated by this baseline.",
        "warning": "This is an initial experimental baseline. It does not establish profitability or VALUE_BET eligibility.",
    }


from api_client import api_request, _error_response
from server import mcp


@mcp.tool()
async def backtest_league(
    league_id: int,
    season: int,
    from_date: str,
    to_date: str,
    min_history: int = 5,
    source: str = "football_data",
) -> dict[str, Any]:
    """Run a chronological probability backtest on finished fixtures in a date range.

    Historical bookmaker odds are not included by API-Football's ordinary fixtures
    endpoint, so this tool reports probability metrics, not ROI.
    """
    if not league_id or not season or not from_date or not to_date:
        return _error_response("league_id, season, from_date and to_date are required.")
    if source not in {"football_data", "api_football"}:
        return _error_response("source must be football_data or api_football.")
    max_span_days = 370 if source == "football_data" else 180
    try:
        from datetime import date
        start, end = date.fromisoformat(from_date), date.fromisoformat(to_date)
        span = (end - start).days
        if span < 0 or span > max_span_days:
            return _error_response(
                f"Date range must be chronological and no longer than {max_span_days} days for {source}."
            )
    except ValueError:
        return _error_response("Dates must use YYYY-MM-DD format.")
    if source == "football_data":
        result = await fetch_football_data_fixtures(
            league_id=league_id, season=season, from_date=from_date, to_date=to_date
        )
    elif source == "api_football":
        result = await api_request("/fixtures", {
            "league": league_id, "season": season,
            "from": from_date, "to": to_date, "status": "FT-AET-PEN",
        })
    if not result.get("success"):
        return result
    report = run_walk_forward_backtest(result.get("data") or [], min_history=min_history)
    report["data_source"] = result.get("source", "api-football")
    report["source_url"] = result.get("url")
    report["league_id"] = league_id
    report["season"] = season
    report["date_range"] = {"from": from_date, "to": to_date}
    report["rate_limit_remaining"] = result.get("rate_limit_remaining")
    report["historical_odds_available"] = result.get("odds_available", 0)
    return report
