"""Price history import, lookup and comparison, and intraday price sampling."""

from __future__ import annotations

import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
from zoneinfo import ZoneInfo
from typing import Any

import requests
from fastapi import APIRouter, HTTPException, Header

from backend.config import INTRADAY_FINNHUB_API_KEY, PRICE_IMPORT_SECRET
from backend.intraday_store import add_intraday_samples, trading_day_prices
from backend.logic import safe_float
from backend.management_service import build_management_snapshot
from backend.price_store import (
    get_price_comparison_response,
    previous_close_corrections,
    get_price_history_response,
    get_price_history_status,
    upsert_price_rows,
)
from backend.schemas import PriceImportRequest
from backend.state_store import invalidate_response_cache
from backend.utils import normalize_ticker


router = APIRouter()

# The S&P 500 and Nasdaq Composite funds, compared with and charted under the
# portfolio on Holdings.
INDEX_TICKERS = {"SPY", "ONEQ"}


@router.post("/api/prices/import")
def import_price_history(
    body: PriceImportRequest,
    x_import_secret: str | None = Header(default=None),
) -> dict[str, Any]:
    if not PRICE_IMPORT_SECRET:
        raise HTTPException(
            status_code=500,
            detail="PRICE_IMPORT_SECRET is not configured on the server",
        )

    if x_import_secret != PRICE_IMPORT_SECRET:
        raise HTTPException(status_code=403, detail="Invalid import secret")

    try:
        import_rows = [row.model_dump(mode="json") for row in body.rows]
        # GOOGLEFINANCE intermittently omits VENU. Keep the normal sheet feed for
        # every other ticker, but recover missing VENU closes from Nasdaq.
        try:
            from datetime import date, timedelta
            from backend.venu_price_fallback import fetch_venu_history, fetch_venu_latest_trade

            status = get_price_history_status(["VENU"])["tickers"]["VENU"]
            latest = status["latest_date"]
            since = date.fromisoformat(latest) - timedelta(days=1) if latest else date.today() - timedelta(days=30)
            sheet_dates = set()
            for row in import_rows:
                if str(row.get("ticker", "")).upper() != "VENU":
                    continue
                try:
                    if float(row.get("close")) > 0:
                        sheet_dates.add(str(row.get("date")))
                except (TypeError, ValueError):
                    continue
            import_rows.extend(
                row for row in fetch_venu_history(since)
                if row["date"] not in sheet_dates
            )
            quote = fetch_venu_latest_trade()
            if quote and quote["date"] not in sheet_dates:
                import_rows.append({key: value for key, value in quote.items() if key != "previous_close"})
            # Correct the last stored close from the quote's official previous close.
            if quote:
                import_rows.extend(
                    row for row in previous_close_corrections([quote])
                    if row["date"] not in sheet_dates
                )
        except (requests.RequestException, ValueError, KeyError) as exc:
            print(f"VENU history fallback unavailable: {exc}")

        # The S&P 500 and Nasdaq Composite funds: fill missing history from Nasdaq.
        try:
            from backend.benchmark_backfill import missing_benchmark_rows
            from backend.price_store import load_price_history_store

            pushed = {
                (str(row.get("ticker", "")).upper(), str(row.get("date")))
                for row in import_rows
            }
            import_rows.extend(
                row for row in missing_benchmark_rows(load_price_history_store())
                if (row["ticker"], row["date"]) not in pushed
            )
        except (requests.RequestException, ValueError, KeyError) as exc:
            print(f"Benchmark history backfill unavailable: {exc}")
        pushed = {(str(row.get("ticker", "")).upper(), str(row.get("date"))) for row in import_rows}
        import_rows.extend(row for row in _index_close_corrections() if (row["ticker"], row["date"]) not in pushed)

        # A required ticker missing from the sheet's push: send the sheet its list.
        from backend.sheets_service import sync_sheet_if_missing_required
        sync_sheet_if_missing_required({str(row.ticker) for row in body.rows})

        result = upsert_price_rows(
            import_rows,
            default_source="googlefinance",
        )
        invalidate_response_cache()
        return {
            "status": "ok",
            **result,
        }
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc


@router.get("/api/prices/status")
def get_price_import_status(tickers: str = "") -> dict[str, Any]:
    ticker_list = [
        normalize_ticker(ticker)
        for ticker in str(tickers).split(",")
        if str(ticker).strip()
    ]
    return get_price_history_status(ticker_list or None)


@router.get("/api/prices/history")
def get_price_history_endpoint(
    ticker: str,
    range: str = "3y",
) -> dict[str, Any]:
    normalized = normalize_ticker(ticker)
    if not normalized:
        raise HTTPException(status_code=400, detail="Ticker is required")

    try:
        return get_price_history_response(normalized, range_key=range)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc


@router.get("/api/prices/compare")
def get_price_comparison(
    tickers: str,
    range: str = "3y",
) -> dict[str, Any]:
    raw_tickers = [
        normalize_ticker(ticker)
        for ticker in str(tickers).split(",")
        if str(ticker).strip()
    ]

    try:
        if str(range).strip().lower() == "1d":
            # The whole trading day, extended hours included (each such
            # sample has `session`); see trading_day_prices.
            day = trading_day_prices(raw_tickers)
            price_series = day["series"]
            if any(points for points in price_series.values()):
                daily_fallback = get_price_comparison_response(raw_tickers, range_key="1d").get(
                    "price_series",
                    {},
                )
                # A stock with too few samples today (a thin one overnight)
                # shows its daily closes, only those before the trading day,
                # so a close is never placed at the start of the day.
                trading_date = day["trading_date"] or ""

                def closes_before(ticker: str) -> list[dict[str, Any]]:
                    closes = [point for point in daily_fallback.get(ticker, []) if str(point.get("date") or "")[:10] < trading_date]
                    # The daily history gets the day's close hours later
                    # (around 9 PM New York time); until then end on the
                    # close the samples have, not the day before's.
                    previous = day["previous_close"].get(ticker)
                    if previous and (not closes or str(closes[-1].get("date") or "")[:10] < previous["date"]):
                        closes.append({"date": previous["date"], "close": previous["close"]})
                    return closes

                price_series = {
                    ticker: points if len(points) >= 2 else closes_before(ticker)
                    for ticker, points in price_series.items()
                }
                return {
                    "range": "1d",
                    "resolution": "5",
                    "tickers": raw_tickers,
                    "trading_date": day["trading_date"],
                    "previous_close": day["previous_close"],
                    "series": price_series,
                    "price_series": price_series,
                }
        return get_price_comparison_response(raw_tickers, range_key=range)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc


def _finnhub_quote(ticker: str) -> dict[str, Any]:
    if not INTRADAY_FINNHUB_API_KEY:
        raise ValueError("INTRADAY_FINNHUB_API_KEY is not configured")
    response = requests.get(
        "https://finnhub.io/api/v1/quote",
        params={"symbol": ticker},
        # In a header, not the URL, so error messages never carry the key.
        headers={"X-Finnhub-Token": INTRADAY_FINNHUB_API_KEY},
        timeout=20,
    )
    response.raise_for_status()
    quote = response.json()
    return {
        "ticker": ticker,
        "timestamp": int(quote.get("t") or time.time()),
        "close": safe_float(quote.get("c")) or 0.0,
        # Finnhub's official close for the session before this quote's.
        "previous_close": safe_float(quote.get("pc")),
    }


def _index_close_corrections() -> list[dict[str, Any]]:
    """SPY and ONEQ: fix or fill the previous session's close from Finnhub.

    The sampler only runs during market hours, so the import (all evening and
    night) also checks the index funds, e.g. a half-day close Nasdaq's history
    skipped. The quote's session is the day of its last trade, so an evening
    or pre-market quote still pairs its previous close with the right day.
    """
    market_tz = ZoneInfo("America/New_York")
    quotes = []
    for ticker in sorted(INDEX_TICKERS):
        try:
            sample = _finnhub_quote(ticker)
            traded = datetime.fromtimestamp(int(sample["timestamp"]), tz=market_tz)
        except Exception as exc:
            print(f"{ticker} quote unavailable for previous close: {exc}")
            continue
        if (traded.hour, traded.minute) < (9, 30):
            continue
        quotes.append({"ticker": ticker, "date": traded.date().isoformat(), "previous_close": sample["previous_close"]})
    return previous_close_corrections(quotes)


def _previous_close_corrections(samples: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Corrections from quotes taken during today's regular session."""
    market_tz = ZoneInfo("America/New_York")
    today = datetime.now(market_tz).date()
    quotes = []
    for sample in samples:
        try:
            traded = datetime.fromtimestamp(int(sample["timestamp"]), tz=market_tz)
        except (KeyError, TypeError, ValueError, OSError):
            continue
        # Before the open a quote still describes the last session.
        if traded.date() != today or (traded.hour, traded.minute) < (9, 30):
            continue
        quotes.append({"ticker": sample["ticker"], "date": today.isoformat(), "previous_close": sample.get("previous_close")})
    return previous_close_corrections(quotes)


@router.post("/api/prices/intraday/sample")
def sample_intraday_prices(
    x_import_secret: str | None = Header(default=None),
) -> dict[str, Any]:
    if not PRICE_IMPORT_SECRET:
        raise HTTPException(status_code=500, detail="PRICE_IMPORT_SECRET is not configured")
    if x_import_secret != PRICE_IMPORT_SECRET:
        raise HTTPException(status_code=403, detail="Invalid import secret")

    shares_by_mode = build_management_snapshot()["shares_by_mode"]
    managed = {ticker for ticker, shares in shares_by_mode.items() if float(shares.get("managed", 0.0)) > 0}
    # Each managed holding's latest price and the close its move is measured
    # from, for the price alerts.
    alert_quotes: list[dict[str, Any]] = []
    # SPY and ONEQ are sampled too, so Today can compare and chart the indexes.
    tickers = sorted(
        {
            ticker
            for ticker, shares in shares_by_mode.items()
            if float(shares.get("managed", 0.0)) + float(shares.get("track", 0.0)) > 0
        }
        | INDEX_TICKERS
    )
    samples: list[dict[str, Any]] = []
    errors: dict[str, str] = {}
    # Regular quotes during the session and for half an hour after it (they
    # carry the official close); Nasdaq's quotes after hours, overnight and
    # pre-market (from 4:05 PM, so the close keeps its own 5-minute slot).
    from backend.extended_quotes import extended_quotes, session_at

    now = datetime.now(ZoneInfo("America/New_York"))
    session = session_at(now)
    minutes = now.hour * 60 + now.minute
    take_regular = session in {"regular", "closed"} or (session == "after_hours" and minutes < 16 * 60 + 30)
    take_extended = session in {"overnight", "pre_market"} or (session == "after_hours" and minutes >= 16 * 60 + 5)

    def fetch_quote(ticker: str) -> dict[str, Any]:
        if ticker == "VENU":
            # Finnhub first, like every other stock. Nasdaq is the backup: it
            # often hangs for requests from Cloud Run (since Dec 2026).
            try:
                sample = _finnhub_quote(ticker)
                if sample["close"] > 0:
                    return sample
            except Exception as exc:
                print(f"VENU Finnhub quote unavailable, trying Nasdaq: {exc}")
            from backend.venu_price_fallback import fetch_venu_latest_trade

            quote = fetch_venu_latest_trade()
            if not quote:
                raise ValueError("Nasdaq did not return a VENU trade")
            timestamp = int(datetime.fromisoformat(str(quote["fetched_at"])).timestamp())
            return {"ticker": ticker, "timestamp": timestamp, "close": float(quote["close"]), "previous_close": quote.get("previous_close")}
        return _finnhub_quote(ticker)

    if take_regular:
        with ThreadPoolExecutor(max_workers=min(8, max(1, len(tickers)))) as executor:
            futures = {executor.submit(fetch_quote, ticker): ticker for ticker in tickers}
            for future in as_completed(futures):
                ticker = futures[future]
                try:
                    sample = future.result()
                    if sample["close"] > 0:
                        samples.append(sample)
                        if ticker in managed and sample.get("previous_close"):
                            alert_quotes.append({"ticker": ticker, "price": sample["close"], "reference_close": sample["previous_close"], "session": "regular"})
                except Exception as exc:
                    errors[ticker] = str(exc)
    extended_count = 0
    if take_extended:
        # Every stock's latest price (see extended_quotes), stamped now: the
        # quote is from after the last close, even if the stock has not
        # traded since an earlier session.
        for ticker, quote in extended_quotes(tickers).items():
            if quote.get("price"):
                samples.append({"ticker": ticker, "timestamp": int(now.timestamp()), "close": quote["price"], "session": session})
                extended_count += 1
                # Alerts only from a tight bid/ask, so one odd trade in a
                # thin market does not set one off.
                if ticker in managed and quote.get("liquid") and quote.get("close") and ticker not in {q["ticker"] for q in alert_quotes}:
                    alert_quotes.append({"ticker": ticker, "price": quote["price"], "reference_close": quote["close"], "session": quote.get("session")})

    result = add_intraday_samples(samples)
    result["session"] = session
    result["extended_samples"] = extended_count
    # Fix any stored previous close that differs from the official one the
    # quotes report (all tickers), so Today's change starts from the real close.
    corrections = _previous_close_corrections([sample for sample in samples if not sample.get("session")])
    if corrections:
        upsert_price_rows(corrections)
    result["corrected_closes"] = [f"{row['ticker']} {row['date']}" for row in corrections]
    # Holdings prices use the newest sample, so drop the cached view.
    invalidate_response_cache()
    try:
        from backend.push_alerts import check_and_send

        result["alerts"] = check_and_send(alert_quotes)
    except Exception as exc:  # alerts must never fail the price sample
        print(f"Price alerts failed: {exc}")
        result["alerts"] = {"error": str(exc)}
    return {"status": "ok", **result, "requested": len(tickers), "errors": errors}


@router.post("/api/prices/intraday/refresh")
def refresh_intraday_prices() -> dict[str, Any]:
    return sample_intraday_prices(x_import_secret=PRICE_IMPORT_SECRET)


@router.get("/api/prices/extended")
def extended_hours_prices(tickers: str = "") -> dict[str, Any]:
    """The latest after-hours, overnight or pre-market trade for each ticker,
    against its last official close. Empty during the regular session, when
    the regular quotes already have the price (see backend/extended_quotes.py)."""
    from backend.extended_quotes import extended_quotes, session_at

    now = datetime.now(ZoneInfo("America/New_York"))
    session = session_at(now)
    wanted = [t for t in (normalize_ticker(raw) for raw in tickers.split(",")[:60]) if t]
    quotes = {} if session == "regular" or not wanted else extended_quotes(wanted)
    return {"session": session, "as_of": now.isoformat(timespec="seconds"), "quotes": quotes}
