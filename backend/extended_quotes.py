"""Prices outside the regular session: after hours, overnight, pre-market.

Since December 2026 Nasdaq and NYSE Arca trade 23 hours a day on weekdays:
the regular session (9:30 AM to 4 PM New York time), after hours (4 to 8 PM),
an hour's pause, overnight (9 PM to 4 AM) and pre-market (4 to 9:30 AM).
The app's charts, day change and forecast stay on regular-session prices (the
4 PM close is still the official one, and overnight trading is thin). This
module only answers "what is it trading at now, outside the session, and how
far is that from the last close?", from Nasdaq's quote page data, which
includes extended-hours trades (Finnhub's free quote does not).

Nasdaq's quote: outside the session, primaryData is the latest extended-hours
trade and secondaryData holds the last official close ("Closed at Dec 7, 2026
4:00 PM ET"). In the session primaryData is the regular price.

Outside the session the last trade can be a few shares far from the market
(seen Dec 8, 2026: META last $684 with a $657/$658 quote; VENU -5% on 626
shares), and a small stock's quote can be far wider than any trade (VENU
$1.10 last with bid and ask 47% apart, so the midpoint was 12% off). So every
stock's price is its last trade kept within the current bid and ask: a stray
print is pulled back to the quote, and a wide quote does not invent a move.
With no quote it is the last trade. `liquid` marks a spread of at most 1%
(large stocks are quoted within 0.01-0.2% after hours); only the move checks
use it, so a wide quote on a small stock does not raise an alert.

Since Dec 14, 2026 Nasdaq's API hangs on requests from Google Cloud (Cloud
Run and Cloud Build alike, whatever the headers), so the first source is now
CNBC's quote service, which answers from there and includes each stock's
latest extended-hours trade. It gives no bid and ask, so there `liquid`
means at least $1M traded in the extended session: a large stock's after-hours
price, not a few stray shares (Dec 17, 2026: MU 8.3M shares, VENU 2,634).
Tickers CNBC doesn't return fall back to Nasdaq, with a short timeout.
"""

from __future__ import annotations

import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

import requests

MARKET_TZ = ZoneInfo("America/New_York")
NASDAQ_INFO_URL = "https://api.nasdaq.com/api/quote/{ticker}/info"
NASDAQ_HEADERS = {"User-Agent": "Mozilla/5.0", "Accept": "application/json"}
NASDAQ_TIMEOUT_SECONDS = 4
CNBC_QUOTE_URL = "https://quote.cnbc.com/quote-html-webservice/restQuote/symbolType/symbol"
CNBC_HEADERS = {"User-Agent": "Mozilla/5.0", "Accept": "application/json"}
CNBC_BATCH = 20
CNBC_LIQUID_DOLLARS = 1_000_000
STAMP_FORMAT = "%b %d, %Y %I:%M %p ET"
CACHE_SECONDS = 180
MAX_SPREAD_PCT = 1.0
ETFS = {"SPY", "ONEQ", "QQQ"}

SESSION_LABELS = {"after_hours": "After hours", "overnight": "Overnight", "pre_market": "Pre-market"}

_cache: dict[str, tuple[float, dict[str, Any] | None]] = {}
_lock = threading.Lock()


def session_at(moment: datetime) -> str:
    """Which trading session a New York time falls in."""
    local = moment.astimezone(MARKET_TZ)
    minutes = local.hour * 60 + local.minute
    weekday = local.weekday()  # Monday 0 ... Sunday 6
    if 9 * 60 + 30 <= minutes < 16 * 60:
        return "regular" if weekday < 5 else "closed"
    if 16 * 60 <= minutes < 20 * 60:
        return "after_hours" if weekday < 5 else "closed"
    if minutes >= 21 * 60:
        # The overnight session starts Sunday to Thursday evenings.
        return "overnight" if weekday in (6, 0, 1, 2, 3) else "closed"
    if minutes < 4 * 60:
        return "overnight" if weekday < 5 else "closed"
    if 4 * 60 <= minutes < 9 * 60 + 30:
        return "pre_market" if weekday < 5 else "closed"
    return "closed"  # 8 to 9 PM: the nightly pause


def _money(value: Any) -> float:
    return float(str(value).replace("$", "").replace(",", "").replace("+", ""))


def _stamp(value: Any) -> datetime | None:
    text = str(value or "").removeprefix("Closed at ").strip()
    try:
        return datetime.strptime(text, STAMP_FORMAT).replace(tzinfo=MARKET_TZ)
    except ValueError:
        return None


def parse_quote(ticker: str, data: dict[str, Any]) -> dict[str, Any] | None:
    """The latest extended-hours trade and the last official close, or None
    when the latest trade is from the regular session (or is older than the
    close)."""
    primary = data.get("primaryData") or {}
    secondary = data.get("secondaryData") or {}
    traded_at = _stamp(primary.get("lastTradeTimestamp"))
    try:
        last = _money(primary.get("lastSalePrice"))
    except ValueError:
        return None
    if traded_at is None or last <= 0:
        return None
    try:
        bid, ask = _money(primary.get("bidPrice")), _money(primary.get("askPrice"))
    except ValueError:
        bid = ask = 0.0
    spread_pct = round((ask - bid) / ((ask + bid) / 2) * 100, 2) if bid > 0 and ask >= bid else None
    liquid = spread_pct is not None and spread_pct <= MAX_SPREAD_PCT
    price = round(min(max(last, bid), ask), 4) if spread_pct is not None else last
    session = session_at(traded_at)
    if session not in SESSION_LABELS:
        return None
    close = close_at = None
    if str(secondary.get("lastTradeTimestamp") or "").startswith("Closed at "):
        close_at = _stamp(secondary.get("lastTradeTimestamp"))
        try:
            close = _money(secondary.get("lastSalePrice"))
        except ValueError:
            close = None
    if not close:
        try:
            close = round(last - _money(primary.get("netChange")), 4)
        except ValueError:
            close = None
    if not close or close <= 0:
        return None
    if close_at and traded_at <= close_at:
        return None  # nothing has traded since the close
    return {
        "ticker": ticker,
        "price": price,
        "last_trade": last,
        "bid": bid or None,
        "ask": ask or None,
        "spread_pct": spread_pct,
        "liquid": liquid,
        "close": close,
        "close_at": close_at.isoformat() if close_at else None,
        "change_pct": round((price / close - 1) * 100, 2),
        "traded_at": traded_at.isoformat(),
        "session": session,
        "label": SESSION_LABELS[session],
        "real_time": bool(primary.get("isRealTime")),
    }


def _cnbc_time(value: Any) -> datetime | None:
    try:
        return datetime.strptime(str(value), "%Y-%m-%dT%H:%M:%S.%f%z").astimezone(MARKET_TZ)
    except ValueError:
        return None


def parse_cnbc_quote(ticker: str, quote: dict[str, Any]) -> dict[str, Any] | None:
    """CNBC's quote: `last` and `last_time` are the latest regular-session
    price (outside the session, its close); ExtendedMktQuote is the latest
    pre-market or after-hours trade. None unless that trade is newer than the
    close and outside the regular session."""
    extended = quote.get("ExtendedMktQuote") or {}
    if not extended:
        return None
    traded_at = _cnbc_time(extended.get("last_time"))
    close_at = _cnbc_time(quote.get("last_time"))
    try:
        price = _money(extended.get("last"))
        close = _money(quote.get("last"))
    except ValueError:
        return None
    if traded_at is None or price <= 0 or close <= 0:
        return None
    if close_at and traded_at <= close_at:
        return None  # nothing has traded since the close
    session = session_at(traded_at)
    if session not in SESSION_LABELS:
        return None
    try:
        volume = _money(extended.get("volume"))
    except ValueError:
        volume = 0.0
    return {
        "ticker": ticker,
        "price": price,
        "last_trade": price,
        "bid": None,
        "ask": None,
        "spread_pct": None,
        "liquid": volume * price >= CNBC_LIQUID_DOLLARS,
        "volume": int(volume),
        "close": close,
        "close_at": close_at.isoformat() if close_at else None,
        "change_pct": round((price / close - 1) * 100, 2),
        "traded_at": traded_at.isoformat(),
        "session": session,
        "label": SESSION_LABELS[session],
        "real_time": str(quote.get("realTime") or "").lower() == "true",
        "source": "cnbc",
    }


def _cnbc_batch(tickers: list[str]) -> dict[str, dict[str, Any] | None]:
    """{ticker: parsed quote or None} for every ticker CNBC returned."""
    response = requests.get(
        CNBC_QUOTE_URL,
        params={"symbols": "|".join(tickers), "requestMethod": "itv", "noform": 1, "partnerId": 2, "fund": 1, "exthrs": 1, "output": "json"},
        headers=CNBC_HEADERS,
        timeout=8,
    )
    response.raise_for_status()
    quotes = ((response.json().get("FormattedQuoteResult") or {}).get("FormattedQuote")) or []
    wanted = set(tickers)
    result: dict[str, dict[str, Any] | None] = {}
    for quote in quotes:
        symbol = str(quote.get("symbol") or "").upper()
        if symbol in wanted and str(quote.get("code")) == "0":
            result[symbol] = parse_cnbc_quote(symbol, quote)
    return result


def _fetch(ticker: str) -> dict[str, Any] | None:
    classes = ["etf", "stocks"] if ticker in ETFS else ["stocks", "etf"]
    for asset_class in classes:
        response = requests.get(NASDAQ_INFO_URL.format(ticker=ticker), params={"assetclass": asset_class}, headers=NASDAQ_HEADERS, timeout=NASDAQ_TIMEOUT_SECONDS)
        response.raise_for_status()
        data = response.json().get("data")
        if data and str(data.get("symbol") or "").upper() == ticker:
            return parse_quote(ticker, data)
    return None


def extended_quotes(tickers: list[str]) -> dict[str, dict[str, Any]]:
    """Each ticker's latest extended-hours trade, cached for 3 minutes."""
    now = time.time()
    wanted = sorted(set(tickers))
    with _lock:
        stale = [t for t in wanted if t not in _cache or now - _cache[t][0] > CACHE_SECONDS]

    def load(ticker: str) -> tuple[str, dict[str, Any] | None]:
        try:
            return ticker, _fetch(ticker)
        except Exception as exc:
            print(f"Extended-hours quote unavailable for {ticker}: {exc}")
            return ticker, None

    if stale:
        fetched: list[tuple[str, dict[str, Any] | None]] = []
        for start in range(0, len(stale), CNBC_BATCH):
            batch = stale[start:start + CNBC_BATCH]
            try:
                fetched.extend(_cnbc_batch(batch).items())
            except Exception as exc:
                print(f"CNBC extended-hours quotes unavailable: {exc}")
        missing = [t for t in stale if t not in {ticker for ticker, _ in fetched}]
        if missing:
            with ThreadPoolExecutor(max_workers=min(6, len(missing))) as executor:
                fetched.extend(executor.map(load, missing))
        with _lock:
            for ticker, quote in fetched:
                _cache[ticker] = (now, quote)
    with _lock:
        return {t: _cache[t][1] for t in wanted if t in _cache and _cache[t][1]}
