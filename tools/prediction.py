"""Pure utilities for pricing and ranking forecast candidates.

This module does not estimate match probabilities. It evaluates probabilities
supplied by a separately implemented model.
"""
from __future__ import annotations
import math
from datetime import datetime, timezone
from typing import Any


def evaluate_candidate(
    candidate: dict[str, Any],
    *,
    model_validated: bool = False,
    min_expected_value: float = 0.03,
    min_probability: float = 0.0,
    min_edge: float = 0.0,
    require_quote_freshness: bool = False,
    max_quote_age_seconds: int = 900,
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
                status = "NO_BET"
                reasons = ["Conservative edge does not exceed the configured minimum."]
            elif conservative_ev >= min_expected_value:
                status = "VALUE_BET"
                reasons = ["Validated conservative EV and edge clear configured thresholds."]
            else:
                status = "NO_BET"
                reasons = ["Point estimate is positive, but conservative EV misses the threshold."]

    # A retrieved price is not necessarily a current bookmaker price. When
    # production callers require freshness, compare the provider's market update
    # timestamp with the time this response was retrieved. Missing or malformed
    # timestamps cannot support an actionable price.
    if require_quote_freshness:
        def _timestamp(value: Any) -> datetime | None:
            if not isinstance(value, str) or not value.strip():
                return None
            try:
                parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
            except ValueError:
                return None
            if parsed.tzinfo is None:
                parsed = parsed.replace(tzinfo=timezone.utc)
            return parsed.astimezone(timezone.utc)

        observed_at = _timestamp(result.get("odds_observed_at"))
        provider_updated_at = _timestamp(result.get("provider_updated_at"))
        if max_quote_age_seconds <= 0 or observed_at is None or provider_updated_at is None:
            freshness = "UNKNOWN"
            quote_age_seconds = None
            freshness_reason = "Quote freshness cannot be verified because provider update or retrieval timestamp is missing/invalid."
        else:
            quote_age_seconds = (observed_at - provider_updated_at).total_seconds()
            if quote_age_seconds < -60:
                freshness = "UNKNOWN"
                freshness_reason = "Provider update timestamp is materially later than retrieval time."
            elif quote_age_seconds > max_quote_age_seconds:
                freshness = "STALE"
                freshness_reason = (
                    f"Provider quote was already {int(quote_age_seconds)} seconds old when retrieved; "
                    f"maximum permitted age is {max_quote_age_seconds} seconds."
                )
            else:
                freshness = "FRESH"
                quote_age_seconds = max(0, int(quote_age_seconds))
                freshness_reason = None

        result["quote_freshness_status"] = freshness
        result["quote_age_seconds"] = (
            int(quote_age_seconds) if quote_age_seconds is not None else None
        )
        result["quote_freshness_reason"] = freshness_reason
        if freshness == "STALE":
            status = "NO_BET"
            reasons.append("Stale bookmaker price: " + str(freshness_reason))
        elif freshness == "UNKNOWN" and status in {"VALUE_BET", "LEAN"}:
            status = "INSUFFICIENT_DATA"
            reasons.append("Unverified bookmaker price freshness: " + str(freshness_reason))
    else:
        result.setdefault("quote_freshness_status", "NOT_CHECKED")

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

    result["status"] = status
    result["reasons"] = reasons
    return result


def select_primary_candidate(candidates: list[dict[str, Any]]) -> dict[str, Any] | None:
    """Return the highest-ranked visible candidate; never filter by VALUE status."""
    if not candidates:
        return None
    rank = {"VALUE_BET": 0, "LEAN": 1, "NO_BET": 2, "INSUFFICIENT_DATA": 3}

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
