"""News on held stocks, written by a scheduled Claude task, read on Holdings.

The task runs on the owner's Claude plan, outside this app. It reads
GET /api/news/context (which stocks are held, their growth assumptions, and the
links it has already covered), researches the news, and posts the result to
POST /api/news/ingest. Both use the price-import secret, not a sign-in.

Suggested changes to growth assumptions are never applied on their own: the
News tab shows them with Accept and Dismiss, and Accept saves them through the
same path as editing assumptions by hand (so the change log records them).
"""

from __future__ import annotations

import math
import uuid
from datetime import datetime, timezone
from typing import Any, Literal

from fastapi import APIRouter, Header, HTTPException
from pydantic import BaseModel, Field

from backend.config import CASH_TICKERS, NEWS_FEED_FILE, PRICE_IMPORT_SECRET
from backend.management_service import build_management_snapshot
from backend.state_store import load_earnings_calendar, load_json_file, load_scenario_inputs, save_json_file
from backend.utils import normalize_ticker


router = APIRouter()

IMPACTS = ("noise", "watch", "thesis")
SCENARIO_IDS = ("bear", "base", "bull")
MAX_ITEMS_PER_TICKER = 60
MAX_SUGGESTIONS_PER_TICKER = 20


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


class Suggestion(BaseModel):
    reason: str = Field(min_length=1, max_length=3000)
    changes: dict[Literal["bear", "base", "bull"], ScenarioChange]
    sources: list[str] = Field(default_factory=list, max_length=20)


class TickerReport(BaseModel):
    items: list[NewsItem] = Field(default_factory=list, max_length=50)
    summary: str = Field(default="", max_length=4000)
    suggestion: Suggestion | None = None


class IngestRequest(BaseModel):
    tickers: dict[str, TickerReport]


class SuggestionAction(BaseModel):
    action: Literal["accept", "dismiss"]


def _check_secret(secret: str | None) -> None:
    if not PRICE_IMPORT_SECRET:
        raise HTTPException(status_code=500, detail="PRICE_IMPORT_SECRET is not configured on the server")
    if secret != PRICE_IMPORT_SECRET:
        raise HTTPException(status_code=403, detail="Invalid import secret")


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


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


@router.get("/api/news/context")
def news_context(x_import_secret: str | None = Header(default=None)) -> dict[str, Any]:
    """What the scheduled task needs: held stocks, assumptions, covered links."""
    _check_secret(x_import_secret)
    feed = load_news_feed()
    scenarios = load_scenario_inputs()
    earnings = load_earnings_calendar()
    holdings = []
    for ticker in held_tickers():
        entry = feed["tickers"].get(ticker, {})
        holdings.append({
            "ticker": ticker,
            "assumptions": _assumptions(scenarios.get(ticker) or {}),
            "next_earnings_date": (earnings.get(ticker) or {}).get("next_earnings_date"),
            "covered_urls": [item["url"] for item in entry.get("items", [])],
            "last_summary": entry.get("summary", ""),
        })
    return {"last_run_at": feed.get("last_run_at"), "holdings": holdings}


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
        if report.suggestion and report.suggestion.changes:
            # A newer suggestion replaces one still waiting for an answer.
            for old in entry["suggestions"]:
                if old["status"] == "pending":
                    old["status"] = "superseded"
            current = _assumptions(scenarios.get(ticker) or {})
            entry["suggestions"].append({
                "id": uuid.uuid4().hex[:12],
                "created_at": now,
                "status": "pending",
                "reason": report.suggestion.reason,
                "sources": report.suggestion.sources,
                "changes": {
                    scenario: change.model_dump(exclude_none=True)
                    for scenario, change in report.suggestion.changes.items()
                },
                "before": current,
            })
            entry["suggestions"] = entry["suggestions"][-MAX_SUGGESTIONS_PER_TICKER:]
            suggestions += 1
        entry["updated_at"] = now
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


def apply_changes(raw: dict[str, Any], changes: dict[str, Any]) -> dict[str, Any]:
    """The stock's saved inputs with the suggested fields replaced."""
    merged = {key: value for key, value in raw.items()}
    for scenario, change in changes.items():
        if scenario not in SCENARIO_IDS or not isinstance(merged.get(scenario), dict):
            continue
        case = dict(merged[scenario])
        for field, value in change.items():
            if field in ("rev_growth_rates", "net_income_growth_rates"):
                case[field] = [round(float(v), 2) for v in value]
            elif field == "durable_growth_view":
                case[field] = round(float(value), 2)
        merged[scenario] = case
    # Saved inputs may hold NaN for unknown actuals; the model treats None the same.
    return {key: (None if isinstance(value, float) and math.isnan(value) else value) for key, value in merged.items()}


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
        upsert_stock_scenario(normalized, TickerScenarioInputs.model_validate(apply_changes(raw, suggestion["changes"])))
        suggestion["status"] = "accepted"
    else:
        suggestion["status"] = "dismissed"
    suggestion["answered_at"] = _now()
    save_json_file(NEWS_FEED_FILE, feed)
    return {"status": "ok", "suggestion": suggestion}
