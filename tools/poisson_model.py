"""Experimental Poisson baseline with league and venue adjustments.

This is a transparent baseline, not a validated betting model. When season
statistics are available, scoring rates are normalized against the league
baseline and split by home/away venue; do not apply a second home-advantage
multiplier to those venue-specific rates. Recent form remains a documented fallback.
"""
from __future__ import annotations
import math
from typing import Any


def _poisson_pmf(rate: float, goals: int) -> float:
    return math.exp(-rate) * rate ** goals / math.factorial(goals)


def _rate(form: dict[str, Any] | None, key: str) -> float | None:
    if not form or not form.get("available"):
        return None
    try:
        value = float(form.get(key))
    except (TypeError, ValueError):
        return None
    return value if math.isfinite(value) and value >= 0 else None


def extract_team_rates(stats_response: dict[str, Any]) -> dict[str, Any]:
    """Extract API-Football team home/away scoring and conceding averages."""
    if not stats_response or not stats_response.get("success"):
        return {"available": False}
    rows = stats_response.get("data") or []
    if not rows:
        return {"available": False}
    goals = rows[0].get("goals") or {}
    scored = (goals.get("for") or {}).get("average") or {}
    conceded = (goals.get("against") or {}).get("average") or {}
    try:
        values = {
            "scored_home": float(scored.get("home")),
            "scored_away": float(scored.get("away")),
            "conceded_home": float(conceded.get("home")),
            "conceded_away": float(conceded.get("away")),
        }
    except (TypeError, ValueError):
        return {"available": False}
    if not all(math.isfinite(v) and v >= 0 for v in values.values()):
        return {"available": False}
    return {"available": True, **values}


def extract_league_goal_baseline(standings_response: dict[str, Any]) -> dict[str, Any]:
    """Estimate goals per team-match from the current league table."""
    if not standings_response or not standings_response.get("success"):
        return {"available": False}
    total_goals = 0
    total_team_matches = 0
    for response_item in standings_response.get("data") or []:
        league = response_item.get("league") or {}
        groups = league.get("standings") or []
        for group in groups:
            for row in group:
                all_stats = row.get("all") or {}
                try:
                    played = int(all_stats.get("played") or 0)
                    goals_for = int((all_stats.get("goals") or {}).get("for") or 0)
                except (TypeError, ValueError):
                    continue
                if played > 0:
                    total_goals += goals_for
                    total_team_matches += played
    if total_team_matches == 0:
        return {"available": False}
    return {
        "available": True,
        "goals_per_team_match": total_goals / total_team_matches,
        "teams_sampled": len([
            row for item in standings_response.get("data") or []
            for group in (item.get("league") or {}).get("standings") or []
            for row in group if int((row.get("all") or {}).get("played") or 0) > 0
        ]),
    }


def extract_standings_team_strengths(standings_response: dict[str, Any]) -> dict[str, Any]:
    """Build season-to-date attack/defence indices from the current league table."""
    if not standings_response or not standings_response.get("success"):
        return {"available": False, "teams": {}, "league_baseline": None}
    rows = []
    total_goals = total_team_matches = 0
    for item in standings_response.get("data") or []:
        for group in ((item.get("league") or {}).get("standings") or []):
            for row in group:
                team_id = (row.get("team") or {}).get("id")
                stats = row.get("all") or {}
                goals = stats.get("goals") or {}
                try:
                    played = int(stats.get("played") or 0)
                    scored = float(goals.get("for"))
                    conceded = float(goals.get("against"))
                except (TypeError, ValueError):
                    continue
                if team_id and played > 0 and scored >= 0 and conceded >= 0:
                    rows.append((int(team_id), played, scored, conceded))
                    total_goals += scored
                    total_team_matches += played
    if not total_team_matches:
        return {"available": False, "teams": {}, "league_baseline": None}
    baseline = total_goals / total_team_matches
    teams = {
        team_id: {
            "attack_index": (scored / played) / baseline,
            "defence_index": (conceded / played) / baseline,
            "matches_played": played,
        }
        for team_id, played, scored, conceded in rows
    }
    return {
        "available": True, "teams": teams,
        "league_baseline": baseline, "teams_sampled": len(teams),
    }


def adjust_recent_form_for_opponents(
    form: dict[str, Any] | None,
    opponent_strengths: dict[Any, dict[str, Any]] | None,
    *,
    half_life_matches: float = 4.0,
) -> dict[str, Any]:
    """Time-weight recent goals and adjust them for opponents' season strength.

    Most recent match has the highest weight. Unknown opponents receive a neutral
    multiplier and are counted separately; missing data is never treated as zero.
    """
    if not form or not form.get("available") or not form.get("matches"):
        return {**(form or {}), "opponent_adjustment_available": False}
    strengths = opponent_strengths or {}
    rows = sorted(form.get("matches") or [], key=lambda row: row.get("date") or "")
    weighted = {"scored": 0.0, "conceded": 0.0}
    total_weight = 0.0
    adjusted_count = 0
    neutral_count = 0
    for age, row in enumerate(reversed(rows)):
        try:
            scored = float(row.get("scored"))
            conceded = float(row.get("conceded"))
        except (TypeError, ValueError):
            continue
        if scored < 0 or conceded < 0:
            continue
        raw_opponent_id = row.get("opponent_id")
        try:
            opponent_id: Any = int(raw_opponent_id)
        except (TypeError, ValueError):
            opponent_id = str(raw_opponent_id).strip() if raw_opponent_id is not None else None
        opponent = strengths.get(opponent_id) if opponent_id not in (None, "") else None
        if opponent:
            defence_index = max(0.60, min(1.60, float(opponent.get("defence_index", 1.0))))
            attack_index = max(0.60, min(1.60, float(opponent.get("attack_index", 1.0))))
            adjusted_scored = scored / defence_index
            adjusted_conceded = conceded / attack_index
            adjusted_count += 1
        else:
            adjusted_scored, adjusted_conceded = scored, conceded
            neutral_count += 1
        weight = 0.5 ** (age / max(1.0, half_life_matches))
        weighted["scored"] += adjusted_scored * weight
        weighted["conceded"] += adjusted_conceded * weight
        total_weight += weight
    if total_weight <= 0:
        return {**form, "opponent_adjustment_available": False}
    return {
        **form,
        "average_goals_scored": round(weighted["scored"] / total_weight, 4),
        "average_goals_conceded": round(weighted["conceded"] / total_weight, 4),
        "opponent_adjustment_available": adjusted_count > 0,
        "opponent_adjusted_matches": adjusted_count,
        "neutral_opponent_matches": neutral_count,
        "recency_weighting": "exponential_half_life_4_matches",
    }



def adjust_recent_xg_form(
    xg_form: dict[str, Any] | None,
    *,
    venue: str | None = None,
    half_life_matches: float = 4.0,
) -> dict[str, Any]:
    """Time-weight PitchAPI xG/xGA using the same venue scope as the goals form."""
    if venue not in (None, "home", "away"):
        raise ValueError("venue must be None, home, or away.")
    if not isinstance(xg_form, dict):
        return {
            "xg_form_available": False, "xg_matches_played": 0,
            "xg_venue_filter": venue or "all_venues",
        }
    rows = [
        row for row in (xg_form.get("recent_matches") or [])
        if venue is None or row.get("venue") == venue
    ]
    rows = sorted(rows, key=lambda row: row.get("date") or "")
    weighted = {"for": 0.0, "against": 0.0}
    total_weight = 0.0
    count = 0
    for age, row in enumerate(reversed(rows)):
        try:
            xg_for = float(row.get("xg_for"))
            xga = float(row.get("xg_against"))
        except (TypeError, ValueError):
            continue
        if not (math.isfinite(xg_for) and math.isfinite(xga) and xg_for >= 0 and xga >= 0):
            continue
        weight = 0.5 ** (age / max(1.0, half_life_matches))
        weighted["for"] += xg_for * weight
        weighted["against"] += xga * weight
        total_weight += weight
        count += 1
    available = count >= 3 and total_weight > 0
    return {
        "xg_form_available": available,
        "xg_matches_played": count,
        "average_xg_for": round(weighted["for"] / total_weight, 4) if available else None,
        "average_xg_against": round(weighted["against"] / total_weight, 4) if available else None,
        "xg_source": xg_form.get("source") or "PitchAPI",
        "xg_venue_filter": venue or "all_venues",
        "xg_recency_weighting": "exponential_half_life_4_matches",
    }

def estimate_goal_rates(
    home_form: dict[str, Any],
    away_form: dict[str, Any],
    *,
    home_team_rates: dict[str, Any] | None = None,
    away_team_rates: dict[str, Any] | None = None,
    league_baseline: float | None = None,
    home_advantage: float = 1.08,
) -> dict[str, Any]:
    """Blend venue-specific season strength with opponent-adjusted recent form."""
    if not 0.90 <= home_advantage <= 1.20:
        raise ValueError("home_advantage must be between 0.90 and 1.20.")
    baseline = league_baseline if league_baseline and 0.5 <= league_baseline <= 2.5 else None
    h = home_team_rates or {}
    a = away_team_rates or {}

    hs = _rate(home_form, "average_goals_scored")
    hc = _rate(home_form, "average_goals_conceded")
    ass = _rate(away_form, "average_goals_scored")
    ac = _rate(away_form, "average_goals_conceded")
    home_n = int(home_form.get("matches_played") or 0)
    away_n = int(away_form.get("matches_played") or 0)

    home_xgf = _rate(home_form, "average_xg_for")
    home_xga = _rate(home_form, "average_xg_against")
    away_xgf = _rate(away_form, "average_xg_for")
    away_xga = _rate(away_form, "average_xg_against")
    xg_home_n = int(home_form.get("xg_matches_played") or 0)
    xg_away_n = int(away_form.get("xg_matches_played") or 0)
    xg_form_used = (
        None not in (home_xgf, home_xga, away_xgf, away_xga)
        and xg_home_n >= 3 and xg_away_n >= 3
    )
    if xg_form_used:
        # xG is the primary recent process signal; actual goals retain a 30% weight.
        hs = 0.70 * home_xgf + 0.30 * hs if hs is not None else home_xgf
        hc = 0.70 * home_xga + 0.30 * hc if hc is not None else home_xga
        ass = 0.70 * away_xgf + 0.30 * ass if ass is not None else away_xgf
        ac = 0.70 * away_xga + 0.30 * ac if ac is not None else away_xga

    recent_available = None not in (hs, hc, ass, ac)

    season_available = bool(h.get("available") and a.get("available") and baseline)
    # Venue-split observations already encode the home/away scoring environment.
    # For recent-form inputs, apply only the fraction of home advantage not
    # represented by venue-specific samples. The geometric split handles one
    # venue-specific and one all-venue form without applying the full factor twice.
    home_form_venue_specific = bool(home_form.get("venue_specific"))
    away_form_venue_specific = bool(away_form.get("venue_specific"))
    all_venue_signal_share = (
        int(not home_form_venue_specific) + int(not away_form_venue_specific)
    ) / 2.0
    recent_home_advantage_factor = home_advantage ** all_venue_signal_share

    if season_available:
        # Both season rates are already venue-specific: do not apply home_advantage again.
        lambda_home_season = h["scored_home"] * a["conceded_away"] / baseline
        lambda_away_season = a["scored_away"] * h["conceded_home"] / baseline
        if recent_available:
            # Recent sample is informative but noisier; cap its influence at 35%.
            recent_weight = min(0.35, max(0.10, min(home_n, away_n) / 10.0 * 0.35))
            lambda_home_recent = (hs + ac) / 2.0 * recent_home_advantage_factor
            lambda_away_recent = (ass + hc) / 2.0 / recent_home_advantage_factor
            lambda_home = (1 - recent_weight) * lambda_home_season + recent_weight * lambda_home_recent
            lambda_away = (1 - recent_weight) * lambda_away_season + recent_weight * lambda_away_recent
        else:
            recent_weight = 0.0
            lambda_home, lambda_away = lambda_home_season, lambda_away_season
        method = (
            "pitchapi_xg_xga_blended_with_goals_and_venue_season_rates"
            if xg_form_used else
            "venue_season_rates_blended_with_opponent_adjusted_recent_form"
        )
        limitations = [
            "Recent form is time-decayed and opponent-adjusted using current season table strength where opponent rows are available.",
            "Current standings are a present-time snapshot; this feature must not be used as-is for historical walk-forward backtests.",
            "Venue-split season rates do not receive a second home-advantage multiplier; recent-form adjustment is reduced when venue-specific samples are used.",
            "The blend weight and home-advantage prior remain provisional and require out-of-sample calibration.",
        ]
    elif recent_available:
        base = baseline or 1.35
        shrink = 0.65
        home_attack = shrink * hs + (1 - shrink) * base
        away_defence = shrink * ac + (1 - shrink) * base
        away_attack = shrink * ass + (1 - shrink) * base
        home_defence = shrink * hc + (1 - shrink) * base
        lambda_home = (home_attack + away_defence) / 2 * recent_home_advantage_factor
        lambda_away = (away_attack + home_defence) / 2 / recent_home_advantage_factor
        recent_weight = None
        method = (
            "pitchapi_xg_xga_blended_with_recent_goals_fallback"
            if xg_form_used else
            "opponent_adjusted_time_weighted_recent_form_fallback"
        )
        limitations = [
            "No complete season venue-rate baseline was available; a generic league prior was used.",
            "Opponent adjustment is only as complete as the current standings snapshot.",
            "Current standings are not time-safe for historical walk-forward backtests.",
            "Home advantage is applied only to the all-venue share of recent-form inputs; this adjustment requires out-of-sample calibration.",
        ]
    else:
        return {
            "available": False,
            "reason": "Need recent form for both teams, or both season venue rates plus league baseline.",
            "lambda_home": None, "lambda_away": None,
        }

    lambda_home = max(0.05, min(4.5, lambda_home))
    lambda_away = max(0.05, min(4.5, lambda_away))
    return {
        "available": True,
        "method": method,
        "lambda_home": round(lambda_home, 4),
        "lambda_away": round(lambda_away, 4),
        "lambda_home_season": round(lambda_home_season, 4) if season_available else None,
        "lambda_away_season": round(lambda_away_season, 4) if season_available else None,
        "recent_form_weight": round(recent_weight, 4) if recent_weight is not None else None,
        "home_recent_matches": home_n,
        "away_recent_matches": away_n,
        "league_baseline": round(baseline, 4) if baseline else None,
        "home_advantage": home_advantage,
        "home_form_venue_specific": home_form_venue_specific,
        "away_form_venue_specific": away_form_venue_specific,
        "recent_home_advantage_factor": round(recent_home_advantage_factor, 6),
        "season_venue_rates_home_advantage_applied": False if season_available else None,
        "xg_form_used": xg_form_used,
        "xg_matches_home": xg_home_n,
        "xg_matches_away": xg_away_n,
        "xg_venue_filter_home": home_form.get("xg_venue_filter"),
        "xg_venue_filter_away": away_form.get("xg_venue_filter"),
        "xg_blend_weight": 0.70 if xg_form_used else None,
        "limitations": limitations + (
            ["PitchAPI xG/xGA was blended 70/30 with recent actual goals; provider coverage and model calibration remain unverified."]
            if xg_form_used else []
        ) + ["Experimental model; not calibrated or validated for betting."],
    }

def build_score_matrix(
    lambda_home: float,
    lambda_away: float,
    max_goals: int = 10,
    *,
    dixon_coles_rho: float = 0.0,
) -> dict[str, Any]:
    if not (0 < lambda_home <= 4.5 and 0 < lambda_away <= 4.5):
        raise ValueError("Goal rates must be in the interval (0, 4.5].")
    if not math.isfinite(dixon_coles_rho) or not -0.15 <= dixon_coles_rho <= 0.0:
        raise ValueError("Dixon-Coles rho must be finite and in the interval [-0.15, 0].")
    home_p = [_poisson_pmf(lambda_home, g) for g in range(max_goals + 1)]
    away_p = [_poisson_pmf(lambda_away, g) for g in range(max_goals + 1)]
    matrix = [[h * a for a in away_p] for h in home_p]

    # Dixon-Coles low-score dependence correction. Negative rho increases
    # 0-0/1-1 mass and reduces 0-1/1-0 mass; rho=0 is pure independent Poisson.
    if dixon_coles_rho:
        corrections = {
            (0, 0): 1.0 - lambda_home * lambda_away * dixon_coles_rho,
            (0, 1): 1.0 + lambda_home * dixon_coles_rho,
            (1, 0): 1.0 + lambda_away * dixon_coles_rho,
            (1, 1): 1.0 - dixon_coles_rho,
        }
        for (home_goals, away_goals), factor in corrections.items():
            if factor <= 0:
                raise ValueError("Dixon-Coles correction produced non-positive mass.")
            matrix[home_goals][away_goals] *= factor

    mass = sum(map(sum, matrix))
    if mass <= 0:
        raise ValueError("Score matrix has no probability mass.")
    matrix = [[value / mass for value in row] for row in matrix]
    return {
        "max_goals": max_goals,
        "probability_mass_before_normalization": mass,
        "dixon_coles_rho": dixon_coles_rho,
        "matrix": matrix,
    }


def derive_market_probabilities(matrix: dict[str, Any]) -> dict[str, float]:
    """Derive 1X2, double chance, totals, team totals and half-goal Asian handicaps."""
    scores = matrix["matrix"]
    markets: dict[str, float] = {
        "home_win": 0.0, "draw": 0.0, "away_win": 0.0,
        "btts_yes": 0.0,
    }
    total_lines = (1.5, 2.5, 3.5)
    team_lines = (0.5, 1.5, 2.5)
    for line in total_lines:
        markets[f"over_{str(line).replace('.', '_')}"] = 0.0
    for side in ("home", "away"):
        for line in team_lines:
            markets[f"{side}_team_over_{str(line).replace('.', '_')}"] = 0.0
    for side in ("home", "away"):
        for handicap in (-1.5, -0.5, 0.5, 1.5):
            markets[f"asian_{side}_{'plus' if handicap > 0 else 'minus'}_{str(abs(handicap)).replace('.', '_')}"] = 0.0
        for handicap in (-1.0, 1.0):
            for outcome in ("win", "draw", "lose"):
                markets[f"european_{side}_{'plus' if handicap > 0 else 'minus'}_1_0_{outcome}"] = 0.0

    for home_goals, row in enumerate(scores):
        for away_goals, probability in enumerate(row):
            margin = home_goals - away_goals
            total = home_goals + away_goals
            if margin > 0:
                markets["home_win"] += probability
            elif margin == 0:
                markets["draw"] += probability
            else:
                markets["away_win"] += probability
            if home_goals > 0 and away_goals > 0:
                markets["btts_yes"] += probability
            for line in total_lines:
                if total > line:
                    markets[f"over_{str(line).replace('.', '_')}"] += probability
            for side, goals in (("home", home_goals), ("away", away_goals)):
                for line in team_lines:
                    if goals > line:
                        markets[f"{side}_team_over_{str(line).replace('.', '_')}"] += probability
            for side in ("home", "away"):
                side_margin = margin if side == "home" else -margin
                for handicap in (-1.5, -0.5, 0.5, 1.5):
                    # Half-goal Asian lines cannot push; side_margin + handicap > 0 wins.
                    adjusted_margin = side_margin + handicap
                    if adjusted_margin > 0:
                        key = f"asian_{side}_{'plus' if handicap > 0 else 'minus'}_{str(abs(handicap)).replace('.', '_')}"
                        markets[key] += probability
                for handicap in (-1.0, 1.0):
                    adjusted_margin = side_margin + handicap
                    outcome = "win" if adjusted_margin > 0 else ("draw" if adjusted_margin == 0 else "lose")
                    key = f"european_{side}_{'plus' if handicap > 0 else 'minus'}_1_0_{outcome}"
                    markets[key] += probability

    markets["under_1_5"] = 1.0 - markets["over_1_5"]
    markets["under_2_5"] = 1.0 - markets["over_2_5"]
    markets["under_3_5"] = 1.0 - markets["over_3_5"]
    markets["btts_no"] = 1.0 - markets["btts_yes"]
    for side in ("home", "away"):
        for line in team_lines:
            key = f"{side}_team_over_{str(line).replace('.', '_')}"
            markets[f"{side}_team_under_{str(line).replace('.', '_')}"] = 1.0 - markets[key]
    markets["double_chance_1x"] = markets["home_win"] + markets["draw"]
    markets["double_chance_x2"] = markets["draw"] + markets["away_win"]
    markets["double_chance_12"] = markets["home_win"] + markets["away_win"]
    return markets


def _lambda_sensitivity_ranges(
    lambda_home: float,
    lambda_away: float,
    *,
    dixon_coles_rho: float = 0.0,
    relative_perturbation: float = 0.10,
) -> dict[str, Any]:
    """Return deterministic market-probability ranges under lambda stress scenarios.

    These ranges are sensitivity diagnostics, not confidence intervals. The
    scenarios include the central estimate and all four +/- perturbation corners.
    """
    if not 0 < relative_perturbation <= 0.50:
        raise ValueError("relative_perturbation must be in (0, 0.50].")

    scenario_lambdas = {
        "central": (lambda_home, lambda_away),
        "home_low_away_low": (lambda_home * (1 - relative_perturbation), lambda_away * (1 - relative_perturbation)),
        "home_low_away_high": (lambda_home * (1 - relative_perturbation), lambda_away * (1 + relative_perturbation)),
        "home_high_away_low": (lambda_home * (1 + relative_perturbation), lambda_away * (1 - relative_perturbation)),
        "home_high_away_high": (lambda_home * (1 + relative_perturbation), lambda_away * (1 + relative_perturbation)),
    }
    scenario_probabilities: dict[str, dict[str, float]] = {}
    actual_lambdas: dict[str, dict[str, float]] = {}
    for name, (raw_home, raw_away) in scenario_lambdas.items():
        stressed_home = max(0.05, min(4.5, raw_home))
        stressed_away = max(0.05, min(4.5, raw_away))
        actual_lambdas[name] = {
            "lambda_home": round(stressed_home, 4),
            "lambda_away": round(stressed_away, 4),
        }
        matrix = build_score_matrix(
            stressed_home, stressed_away, dixon_coles_rho=dixon_coles_rho
        )
        scenario_probabilities[name] = derive_market_probabilities(matrix)

    market_keys = scenario_probabilities["central"].keys()
    ranges = {}
    for key in market_keys:
        values = [scenario_probabilities[name][key] for name in scenario_probabilities]
        ranges[key] = {
            "probability_min": round(min(values), 6),
            "probability_max": round(max(values), 6),
            "probability_range": round(max(values) - min(values), 6),
        }
    return {
        "method": "deterministic_lambda_corner_stress_test",
        "relative_perturbation": relative_perturbation,
        "scenario_count": len(scenario_probabilities),
        "scenarios": actual_lambdas,
        "markets": ranges,
        "interpretation": (
            "Scenario sensitivity only; not a statistical confidence interval, "
            "parameter posterior, or calibrated uncertainty estimate."
        ),
    }


def forecast_from_recent_form(
    home_form: dict[str, Any],
    away_form: dict[str, Any],
    *,
    home_team_rates: dict[str, Any] | None = None,
    away_team_rates: dict[str, Any] | None = None,
    league_baseline: float | None = None,
    home_advantage: float = 1.08,
    dixon_coles_rho: float = 0.0,
) -> dict[str, Any]:
    rates = estimate_goal_rates(
        home_form, away_form, home_team_rates=home_team_rates,
        away_team_rates=away_team_rates, league_baseline=league_baseline,
        home_advantage=home_advantage,
    )
    if not rates["available"]:
        return {"available": False, "status": "INSUFFICIENT_DATA", **rates}
    score_matrix = build_score_matrix(
        rates["lambda_home"], rates["lambda_away"], dixon_coles_rho=dixon_coles_rho
    )
    markets = derive_market_probabilities(score_matrix)
    lambda_sensitivity = _lambda_sensitivity_ranges(
        rates["lambda_home"], rates["lambda_away"],
        dixon_coles_rho=dixon_coles_rho,
    )
    labels = {
        "home_win": ("1X2", "Home win"), "draw": ("1X2", "Draw"),
        "away_win": ("1X2", "Away win"),
        "double_chance_1x": ("Double chance", "1X"),
        "double_chance_x2": ("Double chance", "X2"),
        "double_chance_12": ("Double chance", "12"),
        "btts_yes": ("Both teams to score", "Yes"),
        "btts_no": ("Both teams to score", "No"),
    }
    for line in (1.5, 2.5, 3.5):
        suffix = str(line).replace(".", "_")
        labels[f"over_{suffix}"] = (f"Total goals {line}", f"Over {line}")
        labels[f"under_{suffix}"] = (f"Total goals {line}", f"Under {line}")
    for side, team_label in (("home", "Home team"), ("away", "Away team")):
        for line in (0.5, 1.5, 2.5):
            suffix = str(line).replace(".", "_")
            labels[f"{side}_team_over_{suffix}"] = (f"{team_label} total {line}", f"Over {line}")
            labels[f"{side}_team_under_{suffix}"] = (f"{team_label} total {line}", f"Under {line}")
        for handicap in (-1.5, -0.5, 0.5, 1.5):
            sign = "plus" if handicap > 0 else "minus"
            suffix = str(abs(handicap)).replace(".", "_")
            labels[f"asian_{side}_{sign}_{suffix}"] = (
                f"Asian handicap {team_label.lower()} {handicap:+.1f}",
                f"{team_label} {handicap:+.1f}",
            )
        for handicap in (-1.0, 1.0):
            sign = "plus" if handicap > 0 else "minus"
            for outcome in ("win", "draw", "lose"):
                key = f"european_{side}_{sign}_1_0_{outcome}"
                labels[key] = (
                    f"European handicap {team_label.lower()} {handicap:+.1f}",
                    f"{team_label} {handicap:+.1f} {outcome}",
                )
    model_family = "Dixon-Coles" if dixon_coles_rho else "Poisson"
    candidates = []
    for key, probability in markets.items():
        market, selection = labels[key]
        candidates.append({
            "market": market, "selection": selection,
            "model_probability": round(probability, 6),
            "fair_odds": round(1.0 / probability, 3) if probability > 0 else None,
            "lambda_sensitivity": lambda_sensitivity["markets"][key],
            "odds": None, "status": "WATCHLIST",
            "reason": (
                f"Opponent-adjusted, time-weighted {model_family} forecast; "
                "probabilities remain uncalibrated and unvalidated."
            ),
        })
    candidates.sort(key=lambda item: item["model_probability"], reverse=True)
    return {
        "available": True,
        "model": (
            "opponent_adjusted_time_weighted_dixon_coles_v1"
            if dixon_coles_rho else "opponent_adjusted_time_weighted_poisson_v3"
        ),
        "validated": False, "goal_rates": rates, "score_matrix": score_matrix,
        "market_probabilities": {k: round(v, 6) for k, v in markets.items()},
        "lambda_sensitivity": lambda_sensitivity,
        "primary_forecast": candidates[0], "candidates": candidates,
        "warning": "Experimental probabilities; not calibrated or validated on time-safe out-of-sample data.",
    }
