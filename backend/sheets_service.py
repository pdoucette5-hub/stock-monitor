from __future__ import annotations

import os
import time
from datetime import datetime, timezone
from typing import Any

import requests


SHEETS_TICKER_PUSH_URL = os.getenv("SHEETS_TICKER_PUSH_URL", "")
SHEETS_TICKER_PUSH_SECRET = os.getenv("SHEETS_TICKER_PUSH_SECRET", "")

GOOGLEFINANCE_SYMBOL_OVERRIDES = {
    "DELL": "NYSE:DELL",
    "SPY": "NYSEARCA:SPY",
    "QQQ": "NASDAQ:QQQ",
    "ONEQ": "NASDAQ:ONEQ",
    "SPCX": "NASDAQ:SPCX",
    "VENU": "NYSEAMERICAN:VENU",
}

REQUIRED_PRICE_TICKERS = {"SPY", "ONEQ"}


def _normalize_ticker(value: Any) -> str:
    return str(value).strip().upper()


def _googlefinance_symbol(ticker: str) -> str:
    normalized = _normalize_ticker(ticker)
    return GOOGLEFINANCE_SYMBOL_OVERRIDES.get(normalized, normalized)


def build_ticker_push_payload(tickers_config: dict[str, Any]) -> dict[str, Any]:
    portfolio_rows: list[dict[str, Any]] = []
    watchlist: list[str] = []

    for item in tickers_config.get("portfolio", []) or []:
        if isinstance(item, dict):
            ticker = _normalize_ticker(item.get("ticker", ""))
            if not ticker:
                continue
            shares = item.get("shares")
            try:
                shares = None if shares is None else float(shares)
            except (TypeError, ValueError):
                shares = None
            portfolio_rows.append({"ticker": ticker, "shares": shares})
        else:
            ticker = _normalize_ticker(item)
            if ticker:
                portfolio_rows.append({"ticker": ticker, "shares": None})

    portfolio_tickers = {row["ticker"] for row in portfolio_rows}
    for item in tickers_config.get("watchlist", []) or []:
        ticker = _normalize_ticker(item)
        if ticker and ticker not in portfolio_tickers:
            watchlist.append(ticker)

    active_tickers = sorted(
        portfolio_tickers.union(watchlist).union(REQUIRED_PRICE_TICKERS),
    )
    ticker_rows = [
        {
            "ticker": ticker,
            "googlefinance_symbol": _googlefinance_symbol(ticker),
            "list": (
                "portfolio"
                if ticker in portfolio_tickers
                else "watchlist"
                if ticker in watchlist
                else "benchmark"
            ),
            "shares": next(
                (row.get("shares") for row in portfolio_rows if row.get("ticker") == ticker),
                None,
            ),
        }
        for ticker in active_tickers
    ]

    return {
        "source": "stock-monitor",
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "tickers": active_tickers,
        "ticker_rows": ticker_rows,
        "portfolio": sorted(portfolio_rows, key=lambda row: row["ticker"]),
        "watchlist": sorted(set(watchlist)),
    }


_LAST_REQUIRED_SYNC = 0.0
REQUIRED_SYNC_INTERVAL_SECONDS = 3600


def sync_sheet_if_missing_required(pushed_tickers: set[str], push=None, now=None) -> bool:
    """Add required tickers (SPY, ONEQ) to the price sheet when its push lacks one.

    The sheet only prices the tickers it was last sent, and those are only sent
    when someone syncs it, so a newly required ticker would never get closes.
    Runs at most once an hour. (Not in a background thread: Cloud Run may pause
    the CPU once the import has answered.)
    """
    global _LAST_REQUIRED_SYNC
    missing = REQUIRED_PRICE_TICKERS - {_normalize_ticker(t) for t in pushed_tickers}
    current = time.time() if now is None else now
    if not missing or current - _LAST_REQUIRED_SYNC < REQUIRED_SYNC_INTERVAL_SECONDS:
        return False
    _LAST_REQUIRED_SYNC = current

    try:
        if push is not None:
            push()
        else:
            from backend.tickers_config import get_effective_tickers_config
            push_tickers_to_sheet(get_effective_tickers_config())
        print(f"Synced price sheet tickers; it was missing {sorted(missing)}")
    except Exception as exc:  # best effort: retried an hour later
        print(f"Price sheet ticker sync failed: {exc}")
    return True


def push_tickers_to_sheet(tickers_config: dict[str, Any]) -> dict[str, Any]:
    if not SHEETS_TICKER_PUSH_URL:
        raise ValueError("SHEETS_TICKER_PUSH_URL is not configured on the server")

    payload = build_ticker_push_payload(tickers_config)
    if SHEETS_TICKER_PUSH_SECRET:
        payload["secret"] = SHEETS_TICKER_PUSH_SECRET

    response = requests.post(
        SHEETS_TICKER_PUSH_URL,
        json=payload,
        timeout=20,
    )
    response.raise_for_status()

    try:
        response_payload = response.json()
    except ValueError:
        response_payload = {"text": response.text}

    return {
        "status": "ok",
        "ticker_count": len(payload["tickers"]),
        "tickers": payload["tickers"],
        "sheet_response": response_payload,
    }
