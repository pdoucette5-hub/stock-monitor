"""Which holdings are moving sharply compared with the market.

A stock that usually moves 2.5x the Nasdaq being up 7% on a day the Nasdaq is
up 3% is normal. What matters is the part of a move the market does not
explain: the stock's move minus its beta times the Nasdaq's (ONEQ) move over
the same stretch. Each stock's beta and its normal day-to-day unexplained
swing come from the last six months of daily closes, so a volatile stock like
VENU needs a bigger surprise than AMZN does.

A stock is a mover when its unexplained move is
- for the day so far: at least 2.5x its normal daily swing, and at least 4%;
- over the last hour: at least 3x its normal swing for an hour (the daily
  swing / sqrt(6.5)), and at least 2.5%.
In the last six months the daily rule fired about 65 times across 13
holdings.
"""

from __future__ import annotations

import math
import statistics
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

MARKET = "ONEQ"
MARKET_TZ = ZoneInfo("America/New_York")
LOOKBACK_DAYS = 126
MIN_DAYS = 40
DEFAULT_BETA = 1.5
DEFAULT_SWING_PCT = 3.0
DAY_SWINGS = 2.5
DAY_FLOOR_PCT = 4.0
HOUR_SWINGS = 3.0
HOUR_FLOOR_PCT = 2.5
SESSION_HOURS = 6.5
HOUR_SECONDS = 3600


def _daily_returns(rows: list[dict[str, Any]]) -> dict[str, float]:
    rows = sorted(rows, key=lambda row: row["date"])
    return {
        later["date"]: later["close"] / earlier["close"] - 1
        for earlier, later in zip(rows, rows[1:])
        if earlier["close"] > 0
    }


def baseline(stock_rows: list[dict[str, Any]], market_rows: list[dict[str, Any]], before: str) -> dict[str, float]:
    """Beta to the Nasdaq and the normal unexplained daily swing (percent).

    Uses daily closes before `before` (today's session), and a robust spread
    (median absolute deviation) so one earnings day does not set the bar.
    """
    stock = _daily_returns([row for row in stock_rows if row["date"] < before])
    market = _daily_returns([row for row in market_rows if row["date"] < before])
    days = sorted(set(stock) & set(market))[-LOOKBACK_DAYS:]
    if len(days) < MIN_DAYS:
        return {"beta": DEFAULT_BETA, "swing_pct": DEFAULT_SWING_PCT, "days": len(days)}
    xs = [market[day] for day in days]
    ys = [stock[day] for day in days]
    mean_x, mean_y = statistics.fmean(xs), statistics.fmean(ys)
    variance = sum((x - mean_x) ** 2 for x in xs)
    beta = sum((x - mean_x) * (y - mean_y) for x, y in zip(xs, ys)) / variance if variance else DEFAULT_BETA
    beta = min(max(beta, 0.0), 4.0)
    residuals = [y - beta * x for x, y in zip(xs, ys)]
    middle = statistics.median(residuals)
    swing = 1.4826 * statistics.median(abs(r - middle) for r in residuals) * 100
    return {"beta": round(beta, 2), "swing_pct": round(max(swing, 0.5), 2), "days": len(days)}


def thresholds(swing_pct: float) -> dict[str, float]:
    return {
        "day": round(max(DAY_SWINGS * swing_pct, DAY_FLOOR_PCT), 2),
        "hour": round(max(HOUR_SWINGS * swing_pct / math.sqrt(SESSION_HOURS), HOUR_FLOOR_PCT), 2),
    }


def price_an_hour_ago(samples: list[dict[str, Any]], now_ts: int, today: str) -> float | None:
    """Today's latest sample at least an hour before now_ts."""
    earlier = [
        row for row in samples
        if int(row["timestamp"]) <= now_ts - HOUR_SECONDS
        and datetime.fromtimestamp(int(row["timestamp"]), tz=MARKET_TZ).date().isoformat() == today
    ]
    return float(earlier[-1]["close"]) if earlier else None


def pct(now: float | None, then: float | None) -> float | None:
    if not now or not then or now <= 0 or then <= 0:
        return None
    return (now / then - 1) * 100


def assess(
    *,
    move_pct: float,
    market_move_pct: float,
    hour_move_pct: float | None,
    market_hour_move_pct: float | None,
    base: dict[str, float],
) -> dict[str, Any]:
    """The unexplained part of today's and the last hour's move, and whether
    either crosses its bar."""
    bars = thresholds(base["swing_pct"])
    expected = base["beta"] * market_move_pct
    unexplained_day = move_pct - expected
    result: dict[str, Any] = {
        "move_pct": round(move_pct, 2),
        "market_move_pct": round(market_move_pct, 2),
        "beta": base["beta"],
        "normal_daily_swing_pct": base["swing_pct"],
        "expected_move_pct": round(expected, 2),
        "unexplained_pct": round(unexplained_day, 2),
        "day_bar_pct": bars["day"],
        "hour": None,
        "triggers": [],
    }
    if abs(unexplained_day) >= bars["day"]:
        result["triggers"].append("day")
    if hour_move_pct is not None and market_hour_move_pct is not None:
        unexplained_hour = hour_move_pct - base["beta"] * market_hour_move_pct
        result["hour"] = {
            "move_pct": round(hour_move_pct, 2),
            "market_move_pct": round(market_hour_move_pct, 2),
            "unexplained_pct": round(unexplained_hour, 2),
            "bar_pct": bars["hour"],
        }
        if abs(unexplained_hour) >= bars["hour"]:
            result["triggers"].append("hour")
    return result
