"""News on held stocks, written by a scheduled Claude task, read on Holdings.

The task runs on the owner's Claude plan, outside this app. It reads
GET /api/news/context (which stocks are held, their growth assumptions and
forecast numbers, the links it has already covered, and which earnings reports
still need a review), can test candidate changes with POST /api/news/what-if,
and posts its findings to POST /api/news/ingest. These use the price-import
secret, not a sign-in.

The forecast is year-3 EPS times an exit P/E, so news matters when it moves
net income growth, the durable growth view (which sets the exit P/E), the
latest quarter the growth starts from, or the share count. Suggested changes
are never applied on their own: the News tab shows them with their effect on
each scenario's 3-year target, and Accept saves them through the same path as
editing assumptions by hand (so the change log records them).

A second, more frequent task asks GET /api/news/movers for holdings moving
sharply compared with the market (see backend/move_watch.py), looks for the
reason, and posts it as a move check.

So the feed stays short and current (tidy()):
- noise is not kept as a story, only its link, so it is not reported again;
- "watch" stories show for 30 days, then move to the archive;
- "thesis" stories show until they are dealt with: a suggestion made after
  them is accepted or dismissed, or an earnings review is written after them
  (or after 120 days at most);
- the archive keeps a year of stories;
- what lasts is kept as a short summary, up to 8 key facts, and one recap
  paragraph per quarter, written with each earnings review.
"""

from __future__ import annotations

import math
import uuid
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo
from typing import Any, Literal

from fastapi import APIRouter, Header, HTTPException
from pydantic import BaseModel, Field

from backend import move_watch
from backend.config import CASH_TICKERS, NEWS_FEED_FILE, PRICE_IMPORT_SECRET
from backend.intraday_store import latest_session_prices
from backend.management_service import build_management_snapshot
from backend.price_store import load_price_history_store
from backend.state_store import (
    load_earnings_calendar,
    load_json_file,
    load_reported_fundamentals,
    load_scenario_inputs,
    load_settings_dict,
    save_json_file,
)
from backend.utils import normalize_ticker


router = APIRouter()

SCENARIO_IDS = ("bear", "base", "bull")
ACTUALS_FIELDS = ("latest_quarter_revenue", "latest_quarter_net_income", "shares_outstanding")
MAX_ITEMS_PER_TICKER = 60
MAX_SUGGESTIONS_PER_TICKER = 20
MAX_EARNINGS_REVIEWS = 8
MAX_MOVE_CHECKS = 10
MAX_KEY_FACTS = 8
MAX_QUARTER_RECAPS = 12
MAX_SEEN_URLS = 400
MAX_ARCHIVED_ITEMS = 200
WATCH_SHOWN_DAYS = 30
THESIS_SHOWN_MAX_DAYS = 120
ARCHIVE_DAYS = 365
# The context lists stories that leave the panel within this many days, so the
# task can move anything lasting into the key facts first.
AGING_OUT_NOTICE_DAYS = 7
# After a check, the same stock comes back for a sudden move in the last hour
# only once this long has passed, so one jump is not checked twice.
RECHECK_HOUR_MOVE_SECONDS = 90 * 60
MARKET_TZ = ZoneInfo("America/New_York")
BENCHMARKS = ("SPY", "ONEQ")


class NewsItem(BaseModel):
    headline: str = Field(min_length=1, max_length=400)
    url: str = Field(min_length=1, max_length=2000)
    source: str = Field(default="", max_length=120)
    published_at: str = Field(default="", max_length=40)
    summary: str = Field(default="", max_length=2000)
    impact: Literal["noise", "watch", "thesis"] = "noise"


class ScenarioChange(BaseModel):
    rev_growth_rates: list[float] | None = Field(default=None, min_length=3, max_length=3)
    net_income_growth_rates: list[float] | None = Field(default=None, min_length=3, max_length=3)
    durable_growth_view: float | None = None


class ActualsChange(BaseModel):
    """The quarter growth starts from, and the share count (in shares)."""

    latest_quarter_revenue: float | None = Field(default=None, gt=0)
    latest_quarter_net_income: float | None = None
    shares_outstanding: float | None = Field(default=None, gt=0)


class Suggestion(BaseModel):
    reason: str = Field(min_length=1, max_length=3000)
    changes: dict[Literal["bear", "base", "bull"], ScenarioChange] = Field(default_factory=dict)
    actuals: ActualsChange | None = None
    sources: list[str] = Field(default_factory=list, max_length=20)


class EarningsReview(BaseModel):
    """The check-in after an earnings report: do the assumptions still hold?"""

    for_date: str = Field(min_length=10, max_length=10)
    verdict: Literal["holds", "change_suggested"]
    notes: str = Field(min_length=1, max_length=3000)
    # One paragraph on the quarter that just ended, from its stories, so they
    # can be archived (e.g. quarter "Q3 2026").
    quarter: str = Field(default="", max_length=20)
    quarter_recap: str = Field(default="", max_length=1500)


class MoveCheck(BaseModel):
    """Why a holding moved sharply today, from GET /api/news/movers."""

    move_pct: float
    # "regular", or the extended-hours session the move happened in.
    session: Literal["regular", "after_hours", "overnight", "pre_market"] = "regular"
    # The part the market does not explain, as /api/news/movers gave it.
    unexplained_pct: float | None = None
    market_move_pct: float | None = None
    explanation: str = Field(min_length=1, max_length=1500)
    cause_found: bool = True


class TickerReport(BaseModel):
    items: list[NewsItem] = Field(default_factory=list, max_length=50)
    summary: str = Field(default="", max_length=1000)
    # The full list of lasting facts; replaces the stored list when given.
    key_facts: list[str] | None = Field(default=None, max_length=MAX_KEY_FACTS)
    suggestion: Suggestion | None = None
    earnings_review: EarningsReview | None = None
    move_check: MoveCheck | None = None


class IngestRequest(BaseModel):
    tickers: dict[str, TickerReport]
    # A move check covers only the stocks that moved, so it does not count as
    # the regular check of every holding (last_run_at).
    run: Literal["full", "moves"] = "full"


class WhatIf(BaseModel):
    changes: dict[Literal["bear", "base", "bull"], ScenarioChange] = Field(default_factory=dict)
    actuals: ActualsChange | None = None


class WhatIfRequest(BaseModel):
    tickers: dict[str, WhatIf]


class SuggestionAction(BaseModel):
    action: Literal["accept", "dismiss"]


def _check_secret(secret: str | None) -> None:
    if not PRICE_IMPORT_SECRET:
        raise HTTPException(status_code=500, detail="PRICE_IMPORT_SECRET is not configured on the server")
    if secret != PRICE_IMPORT_SECRET:
        raise HTTPException(status_code=403, detail="Invalid import secret")


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _today() -> str:
    return date.today().isoformat()


def _market_today() -> str:
    return datetime.now(MARKET_TZ).date().isoformat()


def stored_quotes(tickers: list[str], today: str, history: dict[str, list[dict[str, Any]]], samples: dict[str, list[dict[str, Any]]]) -> dict[str, dict[str, Any]]:
    """Each ticker's latest sample today (the 15-minute sampler) and its
    previous close (the daily history), so no quote service is called."""
    quotes = {}
    for ticker in tickers:
        latest = (samples.get(ticker) or [None])[-1]
        previous = [row for row in history.get(ticker, []) if row["date"] < today]
        if latest and previous:
            quotes[ticker] = {"timestamp": latest["timestamp"], "close": latest["close"], "previous_close": previous[-1]["close"]}
    return quotes


def _session_move(quote: dict[str, Any] | None, today: str) -> float | None:
    """Percent change from the previous close, for a trade in today's session."""
    if not quote:
        return None
    try:
        traded = datetime.fromtimestamp(int(quote["timestamp"]), tz=MARKET_TZ)
        close = float(quote["close"])
        previous = float(quote.get("previous_close") or 0)
    except (KeyError, TypeError, ValueError):
        return None
    if traded.date().isoformat() != today or (traded.hour, traded.minute) < (9, 30):
        return None  # before the open, or the quote is from an earlier day
    if close <= 0 or previous <= 0:
        return None
    return (close / previous - 1) * 100


def load_news_feed() -> dict[str, Any]:
    feed = load_json_file(NEWS_FEED_FILE, {})
    feed.setdefault("tickers", {})
    return feed


def held_tickers() -> list[str]:
    """Stocks held in managed accounts (the Holdings default view), not cash."""
    shares = build_management_snapshot()["shares_by_mode"]
    return sorted(
        ticker for ticker, by_mode in shares.items()
        if float(by_mode.get("managed", 0) or 0) > 0 and ticker not in CASH_TICKERS
    )


def forecasts(raw_states: dict[str, Any], actuals_overrides: dict[str, dict[str, float]] | None = None) -> dict[str, Any]:
    from backend.portfolio_service import forecast_snapshots

    return forecast_snapshots(raw_states, load_settings_dict(), load_reported_fundamentals(), actuals_overrides)


def _assumptions(raw: dict[str, Any]) -> dict[str, Any]:
    result = {}
    for scenario in SCENARIO_IDS:
        case = raw.get(scenario) if isinstance(raw.get(scenario), dict) else {}
        result[scenario] = {
            "rev_growth_rates": case.get("rev_growth_rates"),
            "net_income_growth_rates": case.get("net_income_growth_rates"),
            "durable_growth_view": case.get("durable_growth_view"),
        }
    return result


def _uses_reported_actuals(raw: dict[str, Any] | None) -> bool:
    return isinstance(raw, dict) and raw.get("actuals_source_preference") == "reported"


def apply_changes(raw: dict[str, Any], changes: dict[str, Any], actuals: dict[str, Any] | None = None) -> dict[str, Any]:
    """The stock's saved inputs with the suggested fields replaced."""
    merged = {key: value for key, value in raw.items()}
    for scenario, change in (changes or {}).items():
        if scenario not in SCENARIO_IDS or not isinstance(merged.get(scenario), dict):
            continue
        case = dict(merged[scenario])
        for field, value in change.items():
            if value is None:
                continue
            if field in ("rev_growth_rates", "net_income_growth_rates"):
                case[field] = [round(float(v), 2) for v in value]
            elif field == "durable_growth_view":
                case[field] = round(float(value), 2)
        merged[scenario] = case
    for field, value in (actuals or {}).items():
        if field in ACTUALS_FIELDS and value is not None:
            merged[field] = float(value)
    # Saved inputs may hold NaN for unknown actuals; the model treats None the same.
    return {key: (None if isinstance(value, float) and math.isnan(value) else value) for key, value in merged.items()}


def _impact(before: dict[str, Any], after: dict[str, Any]) -> dict[str, Any]:
    """Each scenario's 3-year target and yearly return, before and after."""
    result = {"price": before.get("price"), "scenarios": {}}
    for scenario in SCENARIO_IDS:
        old = (before.get("scenarios") or {}).get(scenario) or {}
        new = (after.get("scenarios") or {}).get(scenario) or {}
        old_price, new_price = old.get("price_y3"), new.get("price_y3")
        result["scenarios"][scenario] = {
            "price_y3_before": old_price,
            "price_y3_after": new_price,
            "cagr_y3_before": old.get("cagr_y3"),
            "cagr_y3_after": new.get("cagr_y3"),
            "target_change_pct": ((new_price / old_price - 1) * 100) if old_price and new_price else None,
        }
    return result


def what_if_impact(ticker: str, raw: dict[str, Any], changes: dict[str, Any], actuals: dict[str, Any] | None) -> dict[str, Any]:
    before = forecasts({ticker: raw})[ticker]
    after = forecasts({ticker: apply_changes(raw, changes)}, {ticker: actuals or {}})[ticker]
    return _impact(before, after)


def _parse(value: Any) -> datetime | None:
    try:
        parsed = datetime.fromisoformat(str(value))
    except (TypeError, ValueError):
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def covered_urls(entry: dict[str, Any]) -> list[str]:
    """Links already handled: shown, archived, or seen as noise."""
    urls = [item["url"] for item in entry.get("items", [])]
    urls += [item["url"] for item in entry.get("archive", [])]
    urls += entry.get("seen_urls", [])
    return list(dict.fromkeys(urls))


def _remember_seen(entry: dict[str, Any], urls: list[str]) -> None:
    seen = [url for url in entry.get("seen_urls", []) if url not in urls] + urls
    entry["seen_urls"] = seen[-MAX_SEEN_URLS:]


def _thesis_dealt_with(item: dict[str, Any], entry: dict[str, Any]) -> bool:
    found = _parse(item.get("found_at"))
    if found is None:
        return True
    suggestions = entry.get("suggestions", [])
    if any(s.get("status") == "pending" for s in suggestions):
        return False
    if any(s.get("status") in ("accepted", "dismissed") and (_parse(s.get("created_at")) or found) >= found for s in suggestions):
        return True
    return any((_parse(r.get("written_at")) or found) > found for r in entry.get("earnings_reviews", []))


def _leaves_on(item: dict[str, Any], entry: dict[str, Any]) -> datetime | None:
    """When a story leaves the panel by age (None: noise, or no date)."""
    found = _parse(item.get("found_at"))
    if found is None:
        return None
    if item.get("impact") == "watch":
        return found + timedelta(days=WATCH_SHOWN_DAYS)
    if item.get("impact") == "thesis":
        return found + timedelta(days=THESIS_SHOWN_MAX_DAYS)
    return None


def tidy(entry: dict[str, Any], now: datetime) -> None:
    """Move old or dealt-with stories to the archive, keep only noise links,
    and drop archived stories after a year."""
    shown, archived, noise = [], [], []
    for item in entry.get("items", []):
        leaves = _leaves_on(item, entry)
        if item.get("impact") == "noise":
            noise.append(item["url"])
        elif (
            (leaves is not None and leaves <= now)
            or item.get("recapped")
            or (item.get("impact") == "thesis" and _thesis_dealt_with(item, entry))
        ):
            archived.append({**item, "archived_at": now.isoformat(timespec="seconds")})
        else:
            shown.append(item)
    entry["items"] = shown
    if noise:
        _remember_seen(entry, noise)
    if archived or entry.get("archive"):
        cutoff = now - timedelta(days=ARCHIVE_DAYS)
        archive = [item for item in entry.get("archive", []) + archived if (_parse(item.get("found_at")) or now) > cutoff]
        dropped = [item["url"] for item in entry.get("archive", []) + archived if item not in archive]
        archive = sorted(archive, key=lambda item: item.get("published_at") or item.get("found_at") or "")
        dropped += [item["url"] for item in archive[:-MAX_ARCHIVED_ITEMS]]
        entry["archive"] = archive[-MAX_ARCHIVED_ITEMS:]
        if dropped:
            _remember_seen(entry, dropped)


def aging_out(entry: dict[str, Any], now: datetime) -> list[dict[str, Any]]:
    """Stories that leave the panel by age within the notice period."""
    soon = now + timedelta(days=AGING_OUT_NOTICE_DAYS)
    result = []
    for item in entry.get("items", []):
        leaves = _leaves_on(item, entry)
        if leaves is not None and leaves <= soon:
            result.append({"headline": item["headline"], "url": item["url"], "impact": item["impact"], "summary": item.get("summary", ""), "leaves_on": leaves.date().isoformat()})
    return result


def _earnings_due(entry: dict[str, Any], today: str) -> str | None:
    """An earnings date that has passed and has not been reviewed yet."""
    known = entry.get("known_earnings_date")
    if known and known <= today and entry.get("earnings_reviewed_for") != known:
        return known
    return None


@router.get("/api/news/context")
def news_context(x_import_secret: str | None = Header(default=None)) -> dict[str, Any]:
    """What the scheduled task needs: held stocks, inputs, forecast, covered links."""
    _check_secret(x_import_secret)
    feed = load_news_feed()
    scenarios = load_scenario_inputs()
    earnings = load_earnings_calendar()
    tickers = held_tickers()
    try:
        numbers = forecasts({ticker: scenarios.get(ticker) for ticker in tickers})
    except Exception as exc:  # the news is still useful without the numbers
        print(f"News context forecast unavailable: {exc}")
        numbers = {}
    today = _today()
    now = datetime.now(timezone.utc)
    holdings = []
    for ticker in tickers:
        entry = feed["tickers"].get(ticker, {})
        holdings.append({
            "ticker": ticker,
            "assumptions": _assumptions(scenarios.get(ticker) or {}),
            "forecast": numbers.get(ticker),
            "actuals_from_filings": _uses_reported_actuals(scenarios.get(ticker)),
            "next_earnings_date": (earnings.get(ticker) or {}).get("next_earnings_date"),
            "earnings_review_due": _earnings_due(entry, today),
            "covered_urls": covered_urls(entry),
            "last_summary": entry.get("summary", ""),
            "key_facts": entry.get("key_facts", []),
            "recent_quarter_recaps": entry.get("quarter_recaps", [])[-2:],
            "aging_out": aging_out(entry, now),
        })
    return {"last_run_at": feed.get("last_run_at"), "today": today, "holdings": holdings}


def _checked_ago(check: dict[str, Any], now: datetime) -> float:
    try:
        return (now - datetime.fromisoformat(check["checked_at"])).total_seconds()
    except (KeyError, TypeError, ValueError):
        return float("inf")


@router.get("/api/news/movers")
def news_movers(x_import_secret: str | None = Header(default=None)) -> dict[str, Any]:
    """Holdings moving sharply compared with the market, not yet explained.

    The part of the move the Nasdaq does not explain (given the stock's beta)
    must be unusually large for that stock, today so far or in the last hour
    (backend/move_watch.py). After a check, the stock comes back today only if
    its unexplained move grows by another full bar, or for a new sudden move
    in the last hour at least 90 minutes after the check.
    """
    _check_secret(x_import_secret)
    today = _market_today()
    now = datetime.now(timezone.utc)
    feed = load_news_feed()
    held = held_tickers()
    history = load_price_history_store()
    samples = latest_session_prices([*held, *BENCHMARKS])
    quotes = stored_quotes([*held, *BENCHMARKS], today, history, samples)
    market_moves = {ticker: _session_move(quotes.get(ticker), today) for ticker in BENCHMARKS}
    market_move = market_moves.get(move_watch.MARKET)
    result = {
        "today": today,
        "market_move_pct": {ticker: None if move is None else round(move, 2) for ticker, move in market_moves.items()},
        "movers": [],
    }
    from backend.extended_quotes import session_at

    result["session"] = session_at(now)
    if result["session"] != "regular":
        result["movers"] = _extended_movers(feed, held, history, now)
        return result  # outside the regular session: extended-hours moves only
    if market_move is None:
        return result  # no Nasdaq quote to compare with
    now_ts = int(now.timestamp())
    market_hour = move_watch.pct(quotes[move_watch.MARKET]["close"], move_watch.price_an_hour_ago(samples.get(move_watch.MARKET, []), now_ts, today))
    for ticker in held:
        move = _session_move(quotes.get(ticker), today)
        if move is None:
            continue
        base = move_watch.baseline(history.get(ticker, []), history.get(move_watch.MARKET, []), today)
        hour = move_watch.pct(quotes[ticker]["close"], move_watch.price_an_hour_ago(samples.get(ticker, []), now_ts, today))
        assessed = move_watch.assess(move_pct=move, market_move_pct=market_move, hour_move_pct=hour, market_hour_move_pct=market_hour, base=base)
        if not assessed["triggers"]:
            continue
        entry = feed["tickers"].get(ticker) or {}
        last = (entry.get("move_checks") or [None])[-1]
        if last and last.get("date") == today:
            grew = abs(assessed["unexplained_pct"] - float(last.get("unexplained_pct") or 0)) >= assessed["day_bar_pct"]
            new_jump = "hour" in assessed["triggers"] and _checked_ago(last, now) >= RECHECK_HOUR_MOVE_SECONDS
            if not (grew or new_jump):
                continue
        result["movers"].append({
            "ticker": ticker,
            **assessed,
            "price": quotes[ticker]["close"],
            "previous_close": quotes[ticker].get("previous_close"),
            "checked_earlier_today": last.get("explanation") if last and last.get("date") == today else None,
            "last_summary": entry.get("summary", ""),
            "covered_urls": covered_urls(entry),
        })
    return result


# Outside the regular session a check stays current this long (the calendar
# day changes in the middle of the overnight session).
EXTENDED_RECHECK_SECONDS = 12 * 3600


def _extended_movers(feed: dict[str, Any], held: list[str], history: dict[str, list[dict[str, Any]]], now: datetime) -> list[dict[str, Any]]:
    """After hours, overnight and pre-market: the move from the last close,
    with the same per-stock day bar as the session. There are no samples
    outside the session, so there is no last-hour check."""
    from backend.extended_quotes import extended_quotes, session_at

    session = session_at(now)
    if session not in ("after_hours", "overnight", "pre_market"):
        return []
    quotes = extended_quotes([*held, move_watch.MARKET, "QQQ"])
    # Only liquid quotes (spread within 1%): a few odd-lot trades are not a move.
    quotes = {ticker: quote for ticker, quote in quotes.items() if quote.get("liquid")}
    market = quotes.get(move_watch.MARKET) or quotes.get("QQQ")
    market_move = market["change_pct"] if market else 0.0
    movers = []
    for ticker in held:
        quote = quotes.get(ticker)
        if not quote:
            continue
        close_day = (quote.get("close_at") or quote["traded_at"])[:10]
        base = move_watch.baseline(history.get(ticker, []), history.get(move_watch.MARKET, []), close_day)
        assessed = move_watch.assess(move_pct=quote["change_pct"], market_move_pct=market_move, hour_move_pct=None, market_hour_move_pct=None, base=base)
        if not assessed["triggers"]:
            continue
        entry = feed["tickers"].get(ticker) or {}
        last = (entry.get("move_checks") or [None])[-1]
        recent = last if last and _checked_ago(last, now) < EXTENDED_RECHECK_SECONDS else None
        if recent and abs(assessed["unexplained_pct"] - float(recent.get("unexplained_pct") or 0)) < assessed["day_bar_pct"]:
            continue
        movers.append({
            "ticker": ticker,
            **assessed,
            "session": session,
            "market_proxy": market["ticker"] if market else None,
            "price": quote["price"],
            "previous_close": quote["close"],
            "traded_at": quote["traded_at"],
            "checked_earlier_today": recent.get("explanation") if recent else None,
            "last_summary": entry.get("summary", ""),
            "covered_urls": covered_urls(entry),
        })
    return movers


@router.post("/api/news/what-if")
def news_what_if(body: WhatIfRequest, x_import_secret: str | None = Header(default=None)) -> dict[str, Any]:
    """Each scenario's 3-year target with candidate changes, using the app's math."""
    _check_secret(x_import_secret)
    scenarios = load_scenario_inputs()
    result = {}
    for raw_ticker, candidate in body.tickers.items():
        ticker = normalize_ticker(raw_ticker)
        raw = scenarios.get(ticker)
        if not isinstance(raw, dict):
            result[ticker] = {"error": "no saved assumptions"}
            continue
        changes = {scenario: change.model_dump(exclude_none=True) for scenario, change in candidate.changes.items()}
        actuals = candidate.actuals.model_dump(exclude_none=True) if candidate.actuals else {}
        result[ticker] = what_if_impact(ticker, raw, changes, actuals)
    return {"tickers": result}


@router.post("/api/news/ingest")
def ingest_news(body: IngestRequest, x_import_secret: str | None = Header(default=None)) -> dict[str, Any]:
    _check_secret(x_import_secret)
    feed = load_news_feed()
    scenarios = load_scenario_inputs()
    now = _now()
    added = 0
    suggestions = 0
    for raw_ticker, report in body.tickers.items():
        ticker = normalize_ticker(raw_ticker)
        if not ticker:
            continue
        entry = feed["tickers"].setdefault(ticker, {"items": [], "suggestions": []})
        entry.setdefault("suggestions", [])
        known = set(covered_urls(entry))
        for item in report.items:
            if item.url in known:
                continue
            known.add(item.url)
            if item.impact == "noise":
                _remember_seen(entry, [item.url])
                continue
            entry["items"].append({**item.model_dump(), "id": uuid.uuid4().hex[:12], "found_at": now})
            added += 1
        entry["items"] = sorted(entry["items"], key=lambda item: item.get("published_at") or item["found_at"])
        if len(entry["items"]) > MAX_ITEMS_PER_TICKER:
            overflow = entry["items"][:-MAX_ITEMS_PER_TICKER]
            entry["items"] = entry["items"][-MAX_ITEMS_PER_TICKER:]
            entry["archive"] = entry.get("archive", []) + [{**item, "archived_at": now} for item in overflow]
        if report.summary:
            entry["summary"] = report.summary
            entry["summary_at"] = now
        if report.key_facts is not None:
            entry["key_facts"] = [fact.strip()[:300] for fact in report.key_facts if fact.strip()][:MAX_KEY_FACTS]
            entry["key_facts_at"] = now
        if report.move_check:
            check = {
                **report.move_check.model_dump(),
                "date": _market_today(),
                "checked_at": now,
            }
            entry["move_checks"] = (entry.get("move_checks") or [])[-(MAX_MOVE_CHECKS - 1):] + [check]
        if report.earnings_review:
            review = {**report.earnings_review.model_dump(), "written_at": now}
            entry["earnings_reviews"] = (entry.get("earnings_reviews") or [])[-(MAX_EARNINGS_REVIEWS - 1):] + [review]
            entry["earnings_reviewed_for"] = review["for_date"]
            if report.earnings_review.quarter_recap:
                recap = {"quarter": report.earnings_review.quarter or review["for_date"], "for_date": review["for_date"], "text": report.earnings_review.quarter_recap, "written_at": now}
                recaps = [r for r in entry.get("quarter_recaps", []) if r.get("for_date") != recap["for_date"]]
                entry["quarter_recaps"] = (recaps + [recap])[-MAX_QUARTER_RECAPS:]
                # The recap covers the quarter's watch stories: archive them.
                for item in entry["items"]:
                    if item.get("impact") == "watch" and (item.get("found_at") or "") < now:
                        item["recapped"] = True
        suggestion = report.suggestion
        if suggestion and (suggestion.changes or suggestion.actuals):
            raw = scenarios.get(ticker) or {}
            changes = {scenario: change.model_dump(exclude_none=True) for scenario, change in suggestion.changes.items()}
            actuals = suggestion.actuals.model_dump(exclude_none=True) if suggestion.actuals else {}
            reason = suggestion.reason
            if actuals and _uses_reported_actuals(raw):
                # These come from SEC filings for this stock, so a manual value would not be used.
                actuals = {}
                reason += "\n\n(The suggested quarter or share count was left out: this stock takes them from its SEC filings.)"
            if changes or actuals:
                for old in entry["suggestions"]:
                    if old["status"] == "pending":
                        old["status"] = "superseded"
                record = {
                    "id": uuid.uuid4().hex[:12],
                    "created_at": now,
                    "status": "pending",
                    "reason": reason,
                    "sources": suggestion.sources,
                    "changes": changes,
                    "actuals": actuals,
                    "before": {
                        **_assumptions(raw),
                        "actuals": {field: raw.get(field) for field in ACTUALS_FIELDS if isinstance(raw.get(field), (int, float)) and not math.isnan(raw.get(field))},
                    },
                }
                try:
                    record["impact"] = what_if_impact(ticker, raw, changes, actuals) if raw else None
                except Exception as exc:
                    print(f"News suggestion impact unavailable for {ticker}: {exc}")
                    record["impact"] = None
                entry["suggestions"].append(record)
                entry["suggestions"] = entry["suggestions"][-MAX_SUGGESTIONS_PER_TICKER:]
                suggestions += 1
        entry["updated_at"] = now
    # Remember each held stock's next earnings date, so a review is asked for
    # once it has passed (the calendar itself only keeps future dates).
    try:
        calendar = load_earnings_calendar()
        today = _today()
        for ticker in held_tickers():
            upcoming = (calendar.get(ticker) or {}).get("next_earnings_date")
            if not upcoming:
                continue
            entry = feed["tickers"].setdefault(ticker, {"items": [], "suggestions": []})
            if not _earnings_due(entry, today):
                entry["known_earnings_date"] = str(upcoming)[:10]
    except Exception as exc:
        print(f"News earnings bookkeeping skipped: {exc}")
    if body.run == "full":
        feed["last_run_at"] = now
    tidy_time = _parse(now) or datetime.now(timezone.utc)
    for entry in feed["tickers"].values():
        tidy(entry, tidy_time)
    save_json_file(NEWS_FEED_FILE, feed)
    return {"status": "ok", "items_added": added, "suggestions_added": suggestions}


@router.get("/api/news")
def get_news() -> dict[str, Any]:
    feed = load_news_feed()
    held = set(held_tickers())
    return {
        "last_run_at": feed.get("last_run_at"),
        # The noise links are only for the task's de-duplication.
        "tickers": {
            ticker: {key: value for key, value in entry.items() if key != "seen_urls"}
            for ticker, entry in feed["tickers"].items() if ticker in held
        },
    }


@router.post("/api/news/{ticker}/suggestions/{suggestion_id}")
def answer_suggestion(ticker: str, suggestion_id: str, body: SuggestionAction) -> dict[str, Any]:
    from backend.models import TickerScenarioInputs
    from backend.routers.portfolio import upsert_stock_scenario

    normalized = normalize_ticker(ticker)
    feed = load_news_feed()
    entry = feed["tickers"].get(normalized) or {}
    suggestion = next((s for s in entry.get("suggestions", []) if s["id"] == suggestion_id), None)
    if suggestion is None:
        raise HTTPException(status_code=404, detail="Suggestion not found")
    if suggestion["status"] != "pending":
        raise HTTPException(status_code=409, detail=f"This suggestion was already {suggestion['status']}")
    if body.action == "accept":
        raw = load_scenario_inputs().get(normalized)
        if not isinstance(raw, dict):
            raise HTTPException(status_code=404, detail=f"No assumptions saved for {normalized}")
        merged = apply_changes(raw, suggestion.get("changes") or {}, suggestion.get("actuals") or {})
        upsert_stock_scenario(normalized, TickerScenarioInputs.model_validate(merged))
        suggestion["status"] = "accepted"
    else:
        suggestion["status"] = "dismissed"
    suggestion["answered_at"] = _now()
    tidy(entry, _parse(suggestion["answered_at"]) or datetime.now(timezone.utc))
    save_json_file(NEWS_FEED_FILE, feed)
    return {"status": "ok", "suggestion": suggestion}
