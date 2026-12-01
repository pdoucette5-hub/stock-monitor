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
"""

from __future__ import annotations

import math
import uuid
from datetime import date, datetime, timezone
from typing import Any, Literal

from fastapi import APIRouter, Header, HTTPException
from pydantic import BaseModel, Field

from backend.config import CASH_TICKERS, NEWS_FEED_FILE, PRICE_IMPORT_SECRET
from backend.management_service import build_management_snapshot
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


class TickerReport(BaseModel):
    items: list[NewsItem] = Field(default_factory=list, max_length=50)
    summary: str = Field(default="", max_length=4000)
    suggestion: Suggestion | None = None
    earnings_review: EarningsReview | None = None


class IngestRequest(BaseModel):
    tickers: dict[str, TickerReport]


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
            "covered_urls": [item["url"] for item in entry.get("items", [])],
            "last_summary": entry.get("summary", ""),
        })
    return {"last_run_at": feed.get("last_run_at"), "today": today, "holdings": holdings}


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
        known = {item["url"] for item in entry["items"]}
        for item in report.items:
            if item.url in known:
                continue
            known.add(item.url)
            entry["items"].append({**item.model_dump(), "id": uuid.uuid4().hex[:12], "found_at": now})
            added += 1
        entry["items"] = sorted(entry["items"], key=lambda item: item.get("published_at") or item["found_at"])[-MAX_ITEMS_PER_TICKER:]
        if report.summary:
            entry["summary"] = report.summary
            entry["summary_at"] = now
        if report.earnings_review:
            review = {**report.earnings_review.model_dump(), "written_at": now}
            entry["earnings_reviews"] = (entry.get("earnings_reviews") or [])[-(MAX_EARNINGS_REVIEWS - 1):] + [review]
            entry["earnings_reviewed_for"] = review["for_date"]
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
    feed["last_run_at"] = now
    save_json_file(NEWS_FEED_FILE, feed)
    return {"status": "ok", "items_added": added, "suggestions_added": suggestions}


@router.get("/api/news")
def get_news() -> dict[str, Any]:
    feed = load_news_feed()
    held = set(held_tickers())
    return {
        "last_run_at": feed.get("last_run_at"),
        "tickers": {ticker: entry for ticker, entry in feed["tickers"].items() if ticker in held},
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
    save_json_file(NEWS_FEED_FILE, feed)
    return {"status": "ok", "suggestion": suggestion}
