"""Keep the index funds' daily history complete, from Nasdaq.

SPY (S&P 500) and ONEQ (Nasdaq Composite) are charted on Holdings for every period
up to five years. The sheet adds a close each day once it lists them, but
history from before that, or days it missed, comes from Nasdaq's historical
quotes. Each price import fills what is missing; closes already stored are
never replaced.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

import requests

BENCHMARK_TICKERS = ("SPY", "ONEQ")
NASDAQ_HISTORY_URL = "https://api.nasdaq.com/api/quote/{symbol}/historical"
NASDAQ_HEADERS = {"User-Agent": "Mozilla/5.0", "Accept": "application/json"}
HISTORY_YEARS = 5
SOURCE = "nasdaq-history-backfill"


def fetch_nasdaq_history(symbol: str, start: date, end: date) -> list[dict[str, Any]]:
    response = requests.get(
        NASDAQ_HISTORY_URL.format(symbol=symbol),
        params={"assetclass": "etf", "limit": 9999, "fromdate": start.isoformat(), "todate": end.isoformat()},
        headers=NASDAQ_HEADERS,
        timeout=20,
    )
    response.raise_for_status()
    payload = response.json()
    if (payload.get("status") or {}).get("rCode") != 200:
        raise ValueError(f"Nasdaq did not return {symbol} history")
    rows = ((payload.get("data") or {}).get("tradesTable") or {}).get("rows") or []
    result = []
    for row in rows:
        try:
            row_date = datetime.strptime(row["date"], "%m/%d/%Y").date()
            close = float(str(row["close"]).replace("$", "").replace(",", ""))
        except (KeyError, TypeError, ValueError):
            continue
        if start <= row_date <= end and close > 0:
            result.append({"ticker": symbol, "date": row_date.isoformat(), "close": close, "source": SOURCE})
    return sorted(result, key=lambda item: item["date"])


def missing_benchmark_rows(
    store: dict[str, list[dict[str, Any]]],
    today: date | None = None,
    fetch=fetch_nasdaq_history,
) -> list[dict[str, Any]]:
    """Closes for the benchmark tickers that the store does not have yet.

    Fetches back to five years ago when the stored history starts later, and
    forward from the last stored day to yesterday (completed sessions only).
    """
    market_today = today or datetime.now(ZoneInfo("America/New_York")).date()
    through = market_today - timedelta(days=1)
    want_from = market_today - timedelta(days=365 * HISTORY_YEARS + 2)
    found: list[dict[str, Any]] = []
    for ticker in BENCHMARK_TICKERS:
        stored = {str(row.get("date")) for row in store.get(ticker, [])}
        dates = sorted(stored)
        spans = []
        if not dates:
            spans.append((want_from, through))
        else:
            first = date.fromisoformat(dates[0])
            last = date.fromisoformat(dates[-1])
            # More than a week short of five years: fetch the older part.
            if first - want_from > timedelta(days=7):
                spans.append((want_from, first - timedelta(days=1)))
            # Behind by more than a weekend: fetch the recent part.
            if through - last > timedelta(days=3):
                spans.append((last + timedelta(days=1), through))
        for start, end in spans:
            if start > end:
                continue
            found.extend(row for row in fetch(ticker, start, end) if row["date"] not in stored)
    return found
