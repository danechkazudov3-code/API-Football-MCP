"""Pure utilities for pricing and ranking forecast candidates.

This module does not estimate match probabilities. It evaluates probabilities
supplied by a separately implemented model.
"""
from __future__ import annotations
import math
from datetime import datetime, timezone
from typing import Any


DEFAULT_MAX_QUOTE_AGE_SECONDS = 30 * 60


def _parse_timestamp(value: Any) -> datetime | None:
    if isinstance(value, datetime):
        parsed = value
    elif isinstance(value, (int, float)) and not isinstance(value, bool):
        try:
            parsed = datetime.fromtimestamp(float(value), tz=timezone.utc)
        except (OverflowError, OSError, ValueError):
            return None
    elif isinstance(value, str) and value.strip():
        try:
            parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
        except ValueError:
            return None
    else:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def classify_quote_freshness(
    provider_updated_at: Any,
    odds_observed_at: Any,
    *,
    max_age_seconds: int = DEFAULT_MAX_QUOTE_AGE_SECONDS,
    future_tolerance_seconds: int = 300,
) -> dict[str, Any]:
    """Classify a quote against its provider update time, preserving stale prices."""
    if max_age_seconds <= 0 or future_tolerance_seconds < 0:
        raise ValueError("Quote freshness limits must be positive/non-negative.")
    updated = _parse_timestamp(provider_updated_at)
    observed = _parse_timestamp(odds_observed_at)
    result = {
        "quote_freshness_status": "UNKNOWN",
        "quote_freshness_age_seconds": None,
        "quote_freshness_max_age_seconds": max_age_seconds,
        "quote_actionable": False,
    }
    if updated is None or observed is None:
        return result

    age_seconds = (observed - updated).total_seconds()
    result["quote_freshness_age_seconds"] = round(age_seconds, 1)
    if age_seconds < -future_tolerance_seconds:
        result["quote_freshness_status"] = "FUTURE_TIMESTAMP"
    elif age_seconds > max_age_seconds:
        result["quote_freshness_status"] = "STALE"
    else:
        result["quote_freshness_status"] = "FRESH"
        result["quote_freshness_age_seconds"] = max(0.0, round(age_seconds, 1))
        result["quote_actionable"] = True
    return result


def evaluate_candidate(
    candidate: dict[str, Any],
    *,
    model_validated: bool = False,
    min_expected_value: float = 0.03,
    min_probability: float = 0.0,
    min_edge: float = 0.0,
) -> dict[str, Any]:
    """Calculate pricing metrics and assign a visible recommendation status."""
    result = dict(candidate)
    result.setdefault("status", "INSUFFICIENT_DATA")
    # Fair odds are a property of the model probability, not bookmaker
    # availability. Preserve them even when no usable market price exists.
    try:
        probability = float(result.get("model_probability"))
    except (TypeError, ValueError):
        probability = -1.0
    valid_probability = math.isfinite(probability) and 0.0 < probability < 1.0
    if valid_probability:
        result["model_probability"] = probability
        result["fair_odds"] = round(1.0 / probability, 4)
    else:
        result["fair_odds"] = None

    try:
        odds = float(result.get("odds"))
    except (TypeError, ValueError):
        odds = 0.0

    if not math.isfinite(odds) or odds <= 1.0:
        result.update({
            "status": "INSUFFICIENT_DATA",
            "implied_probability": None, "expected_value": None, "edge": None,
            "reasons": ["Missing or invalid decimal odds (must be > 1.0)."],
        })
        return result

    result["implied_probability"] = round(1.0 / odds, 6)
    if 1.50 <= odds <= 2.50:
        result["odds_profile"] = "PREFERRED"
    elif odds < 1.50:
        result["odds_profile"] = "LOW_ODDS"
    else:
        result["odds_profile"] = "HIGH_VARIANCE"

    try:
        probability = float(result.get("model_probability"))
    except (TypeError, ValueError):
        probability = -1.0
    if not math.isfinite(probability) or not 0.0 < probability < 1.0:
        result.update({
            "status": "INSUFFICIENT_DATA", "fair_odds": None,
            "expected_value": None, "edge": None,
            "reasons": ["No valid supported model probability is available."],
        })
        return result

    result["model_probability"] = probability
    result["fair_odds"] = round(1.0 / probability, 4)
    result["expected_value"] = round(probability * odds - 1.0, 6)

    try:
        no_vig_probability = float(result.get("no_vig_probability"))
    except (TypeError, ValueError):
        no_vig_probability = -1.0
    result["edge"] = (
        round(probability - no_vig_probability, 6)
        if math.isfinite(no_vig_probability) and 0.0 < no_vig_probability < 1.0 else None
    )

    if result["expected_value"] < 0:
        status = "NO_BET"
        reasons = ["Current odds are below the model break-even price."]
    elif result["edge"] is None:
        status = "INSUFFICIENT_DATA"
        reasons = ["A complete same-bookmaker market is required to calculate no-vig edge."]
    elif result["edge"] <= min_edge:
        status = "NO_BET"
        reasons = ["Model edge does not exceed the configured minimum."]
    elif not model_validated:
        status = "LEAN"
        reasons = ["Positive EV and edge, but the model is not validated."]
    else:
        lower_bound = result.get("probability_lower_bound")
        try:
            lower_bound = float(lower_bound)
        except (TypeError, ValueError):
            lower_bound = None
        if lower_bound is None or not math.isfinite(lower_bound) or not 0 < lower_bound < 1:
            status = "LEAN"
            reasons = ["Uncertainty bound is unavailable; VALUE_BET is not permitted."]
        else:
            conservative_ev = lower_bound * odds - 1.0
            conservative_edge = lower_bound - no_vig_probability
            result["conservative_expected_value"] = round(conservative_ev, 6)
            result["conservative_edge"] = round(conservative_edge, 6)
            if lower_bound < min_probability:
                status = "LEAN"
                reasons = ["Conservative probability is below the configured minimum."]
            elif conservative_edge <= min_edge:
                status = "WATCHLIST"
                reasons = ["Conservative edge does not exceed the configured minimum."]
            elif conservative_ev >= min_expected_value:
                status = "VALUE_BET"
                reasons = ["Validated conservative EV and edge clear configured thresholds."]
            else:
                status = "WATCHLIST"
                reasons = ["Point estimate is positive, but conservative EV misses the threshold."]

    # Keep unusually generous bookmaker prices visible, but explicitly warn that
    # their point-estimate EV may be driven by a stale, limited, or erroneous quote.
    # Do not silently discard the price or rewrite its calculated EV.
    if result.get("quote_quality") == "POTENTIAL_OUTLIER":
        median_odds = result.get("median_market_odds")
        deviation_pct = result.get("odds_vs_median_pct")
        reasons.append(
            "Potential bookmaker price outlier: selected quote is at least 20% "
            "above the median from 3+ bookmakers; verify the quote is current and "
            "actually available before treating its EV as actionable."
        )
        result["quote_quality_warning"] = True
        result["quote_quality_warning_details"] = {
            "comparison_bookmakers": result.get("comparison_bookmakers"),
            "median_market_odds": median_odds,
            "odds_vs_median_pct": deviation_pct,
        }
    else:
        result["quote_quality_warning"] = False

    # Large model/market disagreement is not proof of value. Surface it as a
    # separate review warning so unusually large point-estimate edges are not
    # mistaken for ordinary, well-supported opportunities.
    edge_value = result.get("edge")
    if edge_value is not None and math.isfinite(float(edge_value)) and abs(float(edge_value)) >= 0.10:
        result["model_market_disagreement_warning"] = True
        result["model_market_disagreement_percentage_points"] = round(abs(float(edge_value)) * 100, 2)
        reasons.append(
            "Large model/market disagreement (at least 10 percentage points): "
            "verify fixture identity, model inputs, market completeness, and quote "
            "availability; this experimental model edge is not independently validated."
        )
    else:
        result["model_market_disagreement_warning"] = False

    freshness_status = result.get("quote_freshness_status")
    if freshness_status is not None:
        result["quote_actionable"] = freshness_status == "FRESH"
        if freshness_status != "FRESH":
            result["status_before_quote_freshness"] = status
            result["status"] = "INSUFFICIENT_DATA"
            reasons.append(
                "Bookmaker quote is not confirmed fresh "
                f"(freshness status: {freshness_status}); keep the price visible "
                "but do not treat its EV as actionable."
            )

    result["status"] = result.get("status", status)
    result["reasons"] = reasons
    return result


def select_primary_candidate(candidates: list[dict[str, Any]]) -> dict[str, Any] | None:
    """Return the highest-ranked visible candidate; never filter by VALUE status."""
    if not candidates:
        return None
    rank = {"VALUE_BET": 0, "LEAN": 1, "WATCHLIST": 2, "NO_BET": 3, "INSUFFICIENT_DATA": 4}

    def key(candidate: dict[str, Any]) -> tuple[float, float, float]:
        status_rank = rank.get(candidate.get("status"), 5)
        ev = candidate.get("conservative_expected_value", candidate.get("expected_value"))
        try:
            ev_score = float(ev)
        except (TypeError, ValueError):
            ev_score = float("-inf")
        try:
            probability_score = float(candidate.get("model_probability"))
        except (TypeError, ValueError):
            probability_score = float("-inf")
        return status_rank, -ev_score, -probability_score

    return min(candidates, key=key)
