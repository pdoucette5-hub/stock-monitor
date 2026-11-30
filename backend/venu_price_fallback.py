"""Recover VENU prices when GOOGLEFINANCE omits this NYSE American ticker."""

from __future__ import annotations

from datetime import date, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

import requests


NASDAQ_HISTORY_URL = "https://api.nasdaq.com/api/quote/VENU/historical"
NASDAQ_INFO_URL = "https://api.nasdaq.com/api/quote/VENU/info"
NASDAQ_HEADERS = {"User-Agent": "Mozilla/5.0", "Accept": "application/json"}


def fetch_venu_history(since: date, today: date | None = None) -> list[dict[str, Any]]:
    # The history endpoint only serves completed US trading days.
    market_today = today or datetime.now(ZoneInfo("America/New_York")).date()
    through = market_today - timedelta(days=1)
    if since >= through:
        return []

    response = requests.get(
        NASDAQ_HISTORY_URL,
        params={
            "assetclass": "stocks",
            "limit": 500,
            "fromdate": (since + timedelta(days=1)).isoformat(),
            "todate": market_today.isoformat(),
        },
        headers=NASDAQ_HEADERS,
        timeout=12,
    )
    response.raise_for_status()
    payload = response.json()
    if payload.get("status", {}).get("rCode") != 200:
        raise ValueError("Nasdaq did not return VENU history")
    rows = (payload.get("data") or {}).get("tradesTable") or {}
    result = []
    for row in rows.get("rows") or []:
        try:
            row_date = datetime.strptime(row["date"], "%m/%d/%Y").date()
            close = float(str(row["close"]).replace("$", "").replace(",", ""))
        except (KeyError, TypeError, ValueError):
            continue
        if since < row_date <= through and close > 0:
            result.append({"ticker": "VENU", "date": row_date.isoformat(), "close": close, "source": "nasdaq-history-fallback"})
    return sorted(result, key=lambda item: item["date"])


def fetch_venu_latest_trade() -> dict[str, Any] | None:
    response = requests.get(
        NASDAQ_INFO_URL,
        params={"assetclass": "stocks"},
        headers=NASDAQ_HEADERS,
        timeout=12,
    )
    response.raise_for_status()
    data = response.json().get("data") or {}
    if data.get("symbol") != "VENU":
        raise ValueError("Nasdaq did not return a VENU quote")
    market_today = datetime.now(ZoneInfo("America/New_York")).date()
    # After the close Nasdaq moves the session's official close to secondaryData
    # ("Closed at Nov 30, 2026 4:00 PM ET") and primaryData becomes the
    # after-hours quote, whose change is measured from today's close, not the
    # previous session's. Use the official close and its change instead.
    closed = data.get("secondaryData") or {}
    closed_stamp = str(closed.get("lastTradeTimestamp") or "")
    if closed_stamp.startswith("Closed at "):
        try:
            closed_at = datetime.strptime(closed_stamp[len("Closed at "):], "%b %d, %Y %I:%M %p ET")
        except ValueError:
            return None
        if closed_at.date() != market_today:
            return None  # pre-market: no trade in today's session yet
        return _quote_row(closed, closed_at, market_today)
    quote = data.get("primaryData") or {}
    try:
        traded_at = datetime.strptime(quote["lastTradeTimestamp"], "%b %d, %Y %I:%M %p ET")
    except (KeyError, TypeError, ValueError):
        return None
    if traded_at.date() != market_today:
        return None
    # Trades outside 9:30 AM to 4 PM ET are extended hours, not the day's price.
    if not REGULAR_OPEN_ET <= (traded_at.hour, traded_at.minute) <= REGULAR_CLOSE_ET:
        return None
    return _quote_row(quote, traded_at, market_today)


def _quote_row(quote: dict[str, Any], traded_at: datetime, market_today: date) -> dict[str, Any] | None:
    try:
        price = _money(quote["lastSalePrice"])
    except (KeyError, TypeError, ValueError):
        return None
    if price <= 0:
        return None
    result = {
        "ticker": "VENU",
        "date": market_today.isoformat(),
        "close": price,
        "source": "nasdaq-last-trade",
        "fetched_at": traded_at.replace(tzinfo=ZoneInfo("America/New_York")).isoformat(),
    }
    # Today's change is measured from the previous session's official close,
    # so the quote also gives that close (e.g. $1.265 - $0.185 = $1.08).
    try:
        previous = round(price - _money(quote["netChange"]), 4)
    except (KeyError, TypeError, ValueError):
        previous = None
    if previous and previous > 0:
        result["previous_close"] = previous
    return result


REGULAR_OPEN_ET = (9, 30)
REGULAR_CLOSE_ET = (16, 0)


def _money(value: Any) -> float:
    return float(str(value).replace("$", "").replace(",", "").replace("+", ""))
