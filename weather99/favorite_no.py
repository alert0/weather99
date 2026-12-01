"""Favorite Buy-NO paper strategy derived from the PolyWeather favorite-longshot study.

The signal is deliberately narrow: only the tail window before the forecast daily
temperature peak, and only YES prices in the favorite band.  The live peak is not
observable before settlement, so this module uses the four-model hourly curve at
capture time as the peak clock and records that assumption in the audit trail.
No external order is placed; all quantities feed the local simulated ledger.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import date
from statistics import fmean
from typing import Any

from .config import StrategyConfig
from .domain import MarketSnapshot, digest, finite, timestamp
from .hourly_nowcast import model_hourly_rows
from .risk import check_risk

ENGINE = "weather99.favorite_no.v1"
SELECTION_RULES = ("highest_yes", "lowest_yes", "nearest_center")


@dataclass(frozen=True)
class FavoriteNoConfig:
    yes_price_min: float
    yes_price_max: float
    hours_before_peak_min: float
    hours_before_peak_max: float
    selection_rule: str
    notional_usd: float
    fee_rate: float
    max_spread: float
    quote_max_age_seconds: int
    version: str

    @classmethod
    def from_settings(cls, settings: dict[str, Any]) -> "FavoriteNoConfig":
        raw = settings.get("favorite_no")
        if not isinstance(raw, dict):
            raise ValueError("favorite_no settings are required when strategy_mode is favorite_no")
        required = (
            "yes_price_min", "yes_price_max", "hours_before_peak_min", "hours_before_peak_max",
            "selection_rule", "notional_usd", "fee_rate", "max_spread", "quote_max_age_seconds",
        )
        if any(name not in raw for name in required):
            raise ValueError("favorite_no settings are incomplete")
        numeric = (
            "yes_price_min", "yes_price_max", "hours_before_peak_min",
            "hours_before_peak_max", "notional_usd", "fee_rate", "max_spread",
        )
        for name in numeric:
            finite(raw[name], name)
        if not 0 <= raw["yes_price_min"] < raw["yes_price_max"] <= 1:
            raise ValueError("favorite YES price band must be inside (0, 1]")
        if not 0 <= raw["hours_before_peak_min"] < raw["hours_before_peak_max"] <= 48:
            raise ValueError("favorite hours-before-peak window must be inside [0, 48]")
        if raw["selection_rule"] not in SELECTION_RULES:
            raise ValueError("unsupported favorite selection rule")
        if raw["notional_usd"] <= 0:
            raise ValueError("favorite notional must be positive")
        if not 0 <= raw["fee_rate"] <= 0.2:
            raise ValueError("favorite fee rate must be between 0 and 0.2")
        if not 0 <= raw["max_spread"] <= 1:
            raise ValueError("favorite max spread must be between 0 and 1")
        age = raw["quote_max_age_seconds"]
        if type(age) is not int or age < 1:
            raise ValueError("favorite quote_max_age_seconds must be a positive integer")
        version = digest({"engine": ENGINE, **raw})
        return cls(**{name: raw[name] for name in required}, version=version)

    def as_dict(self) -> dict:
        payload = asdict(self)
        payload["engine"] = ENGINE
        return payload


def peak_estimate(raw: dict, target_date: str, as_of: str | None = None) -> dict | None:
    """Locate the forecast peak hour from the captured four-model hourly curve.

    All supported cities are UTC+8, which is the timezone used by the shared
    hourly parser.  Ties resolve to the earlier hour to avoid look-ahead into a
    later, equally warm hour.  The horizon is measured from the snapshot time,
    never from the wall clock.
    """
    rows = model_hourly_rows(raw, date.fromisoformat(target_date))
    if not rows:
        return None
    means = [(moment, fmean(values.values())) for moment, values in rows]
    peak_at, peak_c = max(means, key=lambda item: (item[1], -item[0].timestamp()))
    hours = (peak_at - timestamp(as_of or raw["collected_at"])).total_seconds() / 3600
    return {
        "peak_at": peak_at.isoformat(),
        "peak_c": round(peak_c, 4),
        "hours_before_peak": round(hours, 4),
        "hourly_points": len(rows),
        "clock": "four_model_hourly_mean_target_day",
    }


def _candidate_key(candidate: dict, rule: str) -> tuple:
    price = candidate["yes_price"]
    token = candidate["token"]
    if rule == "highest_yes":
        return (-price, token)
    if rule == "lowest_yes":
        return (price, token)
    return (abs(price - 0.85), -price, token)


def evaluate(
    snapshot: MarketSnapshot,
    raw: dict,
    config: FavoriteNoConfig,
    strategy: StrategyConfig,
    risk=None,
) -> dict:
    """Pure evaluation over one captured snapshot; no clock, I/O or account mutation."""
    reasons = list(check_risk(risk, snapshot.as_of, strategy))
    as_of = timestamp(snapshot.as_of)
    if timestamp(snapshot.closes_at) <= as_of:
        reasons.append("market_closed")
    if timestamp(snapshot.forecast.available_at) > as_of:
        reasons.append("model_not_available_at_snapshot")
    peak = peak_estimate(raw, snapshot.target_date, snapshot.as_of)
    if peak is None:
        reasons.append("peak_hour_unavailable")
    elif not (
        config.hours_before_peak_min - 1e-9
        <= peak["hours_before_peak"]
        <= config.hours_before_peak_max + 1e-9
    ):
        reasons.append("outside_favorite_hours")

    candidates = []
    for bucket in snapshot.buckets:
        issues = []
        age = (as_of - timestamp(bucket.quoted_at)).total_seconds()
        if bucket.bid is None or bucket.ask is None:
            issues.append("one_sided_book")
        else:
            if age < 0 or age > config.quote_max_age_seconds:
                issues.append("quote_stale_or_future")
            if bucket.bid > bucket.ask:
                issues.append("crossed_book")
            elif bucket.ask - bucket.bid > config.max_spread + 1e-12:
                issues.append("spread_too_wide")
            if not config.yes_price_min - 1e-12 <= bucket.ask <= config.yes_price_max + 1e-12:
                issues.append("yes_out_of_favorite_band")
        # Implied NO ask is 1 - YES best bid; buying NO is conservative against
        # the backtest's 1 - YES ask because the book can be one tick wider.
        candidates.append({
            "token": bucket.key,
            "buckets": (bucket.key,),
            "yes_price": bucket.ask,
            "yes_bid": bucket.bid,
            "no_price_signal": None if bucket.ask is None else round(1 - bucket.ask, 6),
            "no_price_fill": None if bucket.bid is None else round(1 - bucket.bid, 6),
            "reasons": tuple(issues),
        })
    passing = sorted(
        (candidate for candidate in candidates if not candidate["reasons"]),
        key=lambda candidate: _candidate_key(candidate, config.selection_rule),
    )
    selected = passing[0] if passing else None
    if selected is None:
        reasons.append("no_eligible_favorite")
    eligible = not reasons and selected is not None
    if selected is not None:
        selected = {**selected, "blended_probability": selected["yes_price"], "reasons": ()}

    favorite = None
    if selected is not None:
        favorite = {
            **selected,
            "hours_before_peak": peak["hours_before_peak"] if peak else None,
            "peak_at": peak["peak_at"] if peak else None,
            "peak_c": peak["peak_c"] if peak else None,
            "notional_usd": config.notional_usd,
            "fee_rate": config.fee_rate,
            "yes_price_min": config.yes_price_min,
            "yes_price_max": config.yes_price_max,
            "selection_rule": config.selection_rule,
        }
    signal = {
        "id": digest({
            "engine": ENGINE,
            "snapshot": snapshot.snapshot_id,
            "config": config.version,
            "token": selected["token"] if selected else None,
            "as_of": snapshot.as_of,
        }),
        "status": "confirmed_research_signal" if eligible else "rejected",
        "eligible": eligible,
        "reasons": tuple(dict.fromkeys(reasons)),
        "confirmation_count": 1 if eligible else 0,
        "required_confirmations": 1,
        "snapshot_id": snapshot.snapshot_id,
        "target_date": snapshot.target_date,
        "station": snapshot.station,
        "layer": snapshot.layer,
        "as_of": snapshot.as_of,
        "model_version": snapshot.forecast.model_version,
        "config_version": config.version,
        "config": config.as_dict(),
        "engine": ENGINE,
        "peak": peak,
        "selected": selected,
        "candidates": tuple(candidates),
        "favorite": favorite,
    }
    return signal
