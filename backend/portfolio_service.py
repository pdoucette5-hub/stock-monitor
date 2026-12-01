from __future__ import annotations

import time
from collections import Counter
from copy import deepcopy
from datetime import date, datetime, timedelta, timezone
from typing import Any, Optional

import pandas as pd

from backend.data_ingest import get_live_market_data
from backend.logic import (
    DEFAULT_GROWTH_PE_TABLE,
    SCENARIO_NAMES,
    action_sort_rank,
    build_action_queue,
    build_scenario_matrix,
    classify_action,
    ensure_display_rules,
    ensure_redistribution_rules,
    ensure_scenario_defaults,
    get_default_display_rules,
    get_default_redistribution_rules,
    get_scenario_defaults,
    is_bottom_pinned_ticker,
    safe_float,
    weighted_cagr,
)
from backend.intraday_store import latest_session_prices
from backend.price_store import get_latest_price_for_ticker, load_price_history_store


def _price_store_is_newer(latest_price: dict[str, Any], cache_fetched_at: Any) -> bool:
    """True when the imported price is from the same day as, or later than,
    the cached market data. Normal page loads read cached quotes regardless of
    age (only "Update prices" fetches live), and a fresh server starts with the
    cache files shipped in the image, so a cached quote can be months old."""
    fetched = safe_float(cache_fetched_at)
    if fetched is None:
        return True
    cache_date = datetime.fromtimestamp(fetched, tz=timezone.utc).date().isoformat()
    return str(latest_price.get("date") or "") >= cache_date


def _apply_price_store_fallback(
    market_row: dict[str, Any],
    ticker: str,
    price_history: dict[str, list[dict[str, Any]]] | None = None,
) -> dict[str, Any]:
    has_price = safe_float(market_row.get("price")) is not None
    from_cache = market_row.get("cache_source") in {"cache", "cache-fallback"}
    if has_price and not from_cache:
        # A live quote fetched just now.
        return market_row

    latest_price = get_latest_price_for_ticker(ticker, store=price_history)
    if not latest_price:
        return market_row

    if has_price and not _price_store_is_newer(latest_price, market_row.get("cache_fetched_at")):
        # The cached quote is newer than any imported price, so keep it.
        return market_row

    updated = dict(market_row)
    updated["price"] = latest_price["price"]
    updated["price_date"] = latest_price.get("date")
    updated["price_fetched_at"] = latest_price.get("fetched_at") or ""
    updated["cache_source"] = latest_price.get("source") or "local-store"

    status = str(updated.get("status") or "")
    if not status or status.startswith("ERROR") or "price" in status.lower():
        updated["status"] = "OK: price from imported sheet data"

    return updated


# GOOGLEFINANCE quotes in the sheet run up to about 20 minutes behind.
GOOGLEFINANCE_DELAY_SECONDS = 20 * 60


def _price_as_of(market_row: dict[str, Any]) -> Optional[float]:
    """Roughly when the row's price was the market price, as a Unix time."""
    if market_row.get("cache_source") == "googlefinance":
        try:
            fetched = datetime.fromisoformat(str(market_row.get("price_fetched_at") or ""))
        except ValueError:
            return None
        if fetched.tzinfo is None:
            fetched = fetched.replace(tzinfo=timezone.utc)
        return fetched.timestamp() - GOOGLEFINANCE_DELAY_SECONDS
    if market_row.get("cache_source") in {"cache", "cache-fallback"}:
        fetched = safe_float(market_row.get("cache_fetched_at"))
        return fetched if fetched is not None and fetched == fetched else None
    return None


def _apply_intraday_quote(
    market_row: dict[str, Any],
    samples: list[dict[str, Any]] | None,
) -> dict[str, Any]:
    """Use the latest 15-minute quote when it is newer than the row's price.

    The sheet feed can leave a ticker's price unchanged for half an hour
    during the session, while the intraday job samples every 15 minutes.
    Live quotes from "Update prices" are kept as they are.
    """
    if not samples or market_row.get("cache_source") == "live":
        return market_row
    latest = samples[-1]
    has_price = safe_float(market_row.get("price")) is not None
    if has_price:
        as_of = _price_as_of(market_row)
        if as_of is None or latest["timestamp"] <= as_of:
            return market_row
        if str(latest.get("date") or "") < str(market_row.get("price_date") or ""):
            return market_row
    updated = dict(market_row)
    updated["price"] = latest["close"]
    updated["price_date"] = latest.get("date")
    updated["cache_source"] = "intraday"
    return updated


def normalize_portfolio(portfolio_raw: Any) -> list[dict[str, Any]]:
    normalized: list[dict[str, Any]] = []
    for item in portfolio_raw or []:
        if isinstance(item, str):
            normalized.append({"ticker": item.strip().upper(), "shares": None})
        elif isinstance(item, dict):
            normalized.append(
                {
                    "ticker": str(item.get("ticker", "")).strip().upper(),
                    "shares": safe_float(item.get("shares")),
                },
            )
    return [row for row in normalized if row["ticker"]]


def normalize_watchlist(watchlist_raw: Any, portfolio_set: set[str]) -> list[str]:
    items: list[str] = []
    seen: set[str] = set()
    for item in watchlist_raw or []:
        ticker = str(item).strip().upper()
        if not ticker or ticker in portfolio_set or ticker in seen:
            continue
        seen.add(ticker)
        items.append(ticker)
    return items


def prepare_ticker_state(
    state: Optional[dict[str, Any]],
    market_row: dict[str, Any],
    reported_fundamentals: Optional[dict[str, Any]] = None,
) -> dict[str, Any]:
    # Portfolio calculations enrich and overlay the saved scenario. Work on a
    # copy so reported SEC actuals never replace the caller's manual fallback
    # values in memory (notably in the stock-scenario save response).
    state = deepcopy(state) if isinstance(state, dict) else None

    fetched_ttm_revenue = safe_float(market_row.get("ttm_revenue"))
    fetched_ttm_net_income = safe_float(market_row.get("net_income_ttm"))
    fetched_shares = safe_float(market_row.get("shares_outstanding"))
    fetched_revenue_growth = safe_float(market_row.get("revenue_growth_pct"))
    fetched_net_income_growth = safe_float(market_row.get("net_income_growth_pct"))

    latest_quarter_revenue = (
        fetched_ttm_revenue / 4.0 if fetched_ttm_revenue is not None else None
    )
    latest_quarter_net_income = (
        fetched_ttm_net_income / 4.0 if fetched_ttm_net_income is not None else None
    )

    scenario_defaults = get_scenario_defaults(
        fetched_revenue_growth,
        fetched_net_income_growth,
    )

    if not state:
        state = {
            "latest_quarter_revenue": latest_quarter_revenue,
            "latest_quarter_net_income": latest_quarter_net_income,
            "shares_outstanding": fetched_shares,
            "notes": "",
            "redistribution_rules": get_default_redistribution_rules(),
            "display_rules": get_default_display_rules(),
            "bull": scenario_defaults["bull"],
            "base": scenario_defaults["base"],
            "bear": scenario_defaults["bear"],
        }

    if safe_float(state.get("latest_quarter_revenue")) is None and latest_quarter_revenue is not None:
        state["latest_quarter_revenue"] = latest_quarter_revenue
    if safe_float(state.get("latest_quarter_net_income")) is None and latest_quarter_net_income is not None:
        state["latest_quarter_net_income"] = latest_quarter_net_income
    if safe_float(state.get("shares_outstanding")) is None and fetched_shares is not None:
        state["shares_outstanding"] = fetched_shares

    if safe_float(state.get("latest_quarter_revenue")) is None and safe_float(
        state.get("current_revenue"),
    ) is not None:
        state["latest_quarter_revenue"] = safe_float(state.get("current_revenue")) / 4.0
    if safe_float(state.get("latest_quarter_net_income")) is None and safe_float(
        state.get("current_net_income"),
    ) is not None:
        state["latest_quarter_net_income"] = safe_float(state.get("current_net_income")) / 4.0

    state.pop("current_revenue", None)
    state.pop("current_net_income", None)
    state["redistribution_rules"] = ensure_redistribution_rules(
        state.get("redistribution_rules"),
    )
    state["display_rules"] = ensure_display_rules(state.get("display_rules"))
    if state.get("actuals_source_preference") not in {"manual", "reported"}:
        state["actuals_source_preference"] = "manual"

    reported = reported_fundamentals if isinstance(reported_fundamentals, dict) else {}
    if state["actuals_source_preference"] == "reported" and reported:
        source_fields = {
            "latest_quarter_revenue": safe_float(reported.get("latest_quarter_revenue")),
            "latest_quarter_net_income": safe_float(
                reported.get("latest_quarter_net_income"),
            ),
            "shares_outstanding": safe_float(reported.get("shares_outstanding")),
        }
        applied_fields = []
        for field, value in source_fields.items():
            if value is not None:
                state[field] = value
                applied_fields.append(field)
        state["actuals_source_used"] = "reported" if applied_fields else "manual"
        state["actuals_reported_fields_used"] = applied_fields
        state["actuals_reported_period_end"] = reported.get("period_end")
        state["actuals_reported_confidence"] = reported.get("confidence")
    else:
        state["actuals_source_used"] = "manual"

    for scenario_name in SCENARIO_NAMES:
        state[scenario_name] = ensure_scenario_defaults(
            state.get(scenario_name),
            scenario_defaults[scenario_name],
        )

    return state


def _build_summary_row(
    ticker: str,
    market_row: dict[str, Any],
    state: dict[str, Any],
    settings: dict[str, Any],
    portfolio_shares: Optional[float],
    bottom_pinned_tickers: list[str],
) -> dict[str, Any]:
    growth_pe_table = settings.get("growth_pe_table", DEFAULT_GROWTH_PE_TABLE)
    current_price = safe_float(market_row.get("price"))

    # One growth-view weight for all three scenarios (the base scenario's), so
    # each scenario's exit P/E differs only by its durable growth view. With
    # separate weights, an expensive stock's bull case (leaning hardest on a
    # lower table P/E) could come out below its bear case.
    shared_growth_weight = state["base"]["growth_weight_pct"]
    scenario_summaries: dict[str, dict[str, Any]] = {}
    for scenario_name in SCENARIO_NAMES:
        scenario = state[scenario_name]
        _, scenario_summary = build_scenario_matrix(
            current_price=current_price,
            latest_quarter_revenue=state.get("latest_quarter_revenue"),
            latest_quarter_net_income=state.get("latest_quarter_net_income"),
            shares_outstanding=state.get("shares_outstanding"),
            rev_growth_rates=scenario["rev_growth_rates"],
            net_income_growth_rates=scenario["net_income_growth_rates"],
            durable_growth_view=scenario["durable_growth_view"],
            growth_weight_pct=shared_growth_weight,
            growth_pe_table=growth_pe_table,
        )
        scenario_summaries[scenario_name] = scenario_summary or {}

    bear_summary = scenario_summaries["bear"]
    base_summary = scenario_summaries["base"]
    bull_summary = scenario_summaries["bull"]

    action = classify_action(
        bear_cagr=bear_summary.get("cagr_y3"),
        base_cagr=base_summary.get("cagr_y3"),
        bull_cagr=bull_summary.get("cagr_y3"),
        threshold_pct=settings.get("target_cagr_threshold_pct"),
        strong_buy_base_premium_pct=settings.get("strong_buy_base_premium_pct"),
        buy_base_premium_pct=settings.get("buy_base_premium_pct"),
        buy_bear_buffer_pct=settings.get("buy_bear_buffer_pct"),
        risk_base_shortfall_pct=settings.get("risk_base_shortfall_pct"),
        speculative_bull_premium_pct=settings.get("speculative_bull_premium_pct"),
    )

    confidence_values = [
        bear_summary.get("confidence_flag"),
        base_summary.get("confidence_flag"),
        bull_summary.get("confidence_flag"),
    ]
    confidence = (
        "OK"
        if all(x == "OK" for x in confidence_values)
        else "Review Assumptions"
    )

    redistribution_rules = ensure_redistribution_rules(state.get("redistribution_rules"))
    display_rules = ensure_display_rules(state.get("display_rules"))
    owned_shares = safe_float(portfolio_shares, 0.0)
    eligible_shares = safe_float(
        redistribution_rules.get("eligible_redistribution_shares"),
        owned_shares,
    )
    eligible_shares = min(max(eligible_shares or 0.0, 0.0), owned_shares or 0.0)

    shares = portfolio_shares
    market_value = None
    if shares is not None and current_price is not None:
        market_value = shares * current_price

    return {
        "ticker": ticker,
        "price": current_price,
        "price_date": market_row.get("price_date"),
        "ttm_revenue": market_row.get("ttm_revenue"),
        "net_income_ttm": market_row.get("net_income_ttm"),
        "prior_ttm_revenue": market_row.get("prior_ttm_revenue"),
        "prior_net_income_ttm": market_row.get("prior_net_income_ttm"),
        "revenue_growth_pct": market_row.get("revenue_growth_pct"),
        "net_income_growth_pct": market_row.get("net_income_growth_pct"),
        "shares": shares,
        "market_value": market_value,
        "actuals_source_preference": state.get("actuals_source_preference"),
        "actuals_source_used": state.get("actuals_source_used"),
        "actuals_reported_fields_used": state.get("actuals_reported_fields_used"),
        "actuals_reported_period_end": state.get("actuals_reported_period_end"),
        "actuals_reported_confidence": state.get("actuals_reported_confidence"),
        "bear_price_y3": bear_summary.get("price_y3"),
        "base_price_y3": base_summary.get("price_y3"),
        "bull_price_y3": bull_summary.get("price_y3"),
        "bear_cagr_y3": bear_summary.get("cagr_y3"),
        "base_cagr_y3": base_summary.get("cagr_y3"),
        "bull_cagr_y3": bull_summary.get("cagr_y3"),
        "current_pe": base_summary.get("current_pe"),
        "blended_future_pe": base_summary.get("blended_future_pe"),
        "weighted_cagr_y3": weighted_cagr(
            bear_summary.get("cagr_y3"),
            base_summary.get("cagr_y3"),
            bull_summary.get("cagr_y3"),
        ),
        "confidence": confidence,
        "action": action,
        "action_rank": action_sort_rank(action),
        "bottom_pinned": is_bottom_pinned_ticker(ticker, bottom_pinned_tickers),
        "status": market_row.get("status"),
        "cache_source": market_row.get("cache_source"),
        "show_in_holdings": display_rules["show_in_holdings"],
        "include_in_redistribution": redistribution_rules["include_in_redistribution"],
        "eligible_redistribution_shares": eligible_shares,
        "locked_shares": max((owned_shares or 0.0) - (eligible_shares or 0.0), 0.0),
    }


def _price_return_from_history(
    ticker: str,
    current_price: float | None,
    price_history: dict[str, list[dict[str, Any]]] | None,
) -> tuple[float | None, float | None, str | None]:
    if current_price is None or not price_history:
        return None, None, None

    rows = price_history.get(ticker, [])
    if len(rows) < 2:
        return None, None, None

    try:
        latest_date = date.fromisoformat(str(rows[-1]["date"])[:10])
    except Exception:
        return None, None, None

    target_date = latest_date - timedelta(days=365)
    try:
        first_date = date.fromisoformat(str(rows[0]["date"])[:10])
    except Exception:
        return None, None, None
    if first_date > latest_date - timedelta(days=300):
        return None, None, None

    prior_row = rows[0]
    for row in rows:
        try:
            row_date = date.fromisoformat(str(row.get("date"))[:10])
        except Exception:
            continue
        if row_date <= target_date:
            prior_row = row
        else:
            break

    try:
        prior_price = float(prior_row["close"])
    except (KeyError, TypeError, ValueError):
        return None, None, None

    if prior_price <= 0:
        return None, None, None

    return (current_price / prior_price) - 1.0, prior_price, prior_row.get("date")


def _positive_growth(current: Any, prior: Any) -> float | None:
    current_value = safe_float(current)
    prior_value = safe_float(prior)
    if current_value is None or prior_value is None or current_value <= 0 or prior_value <= 0:
        return None
    return (current_value / prior_value) - 1.0


def _stock_detail_projection_growth(state: dict[str, Any], key: str) -> float | None:
    # Match the one-year price return window with the base scenario's year-one growth.
    scenario = state.get("base")
    if not isinstance(scenario, dict):
        return None
    values = scenario.get(key)
    if not isinstance(values, list) or not values:
        return None
    value = safe_float(values[0])
    return None if value is None else value / 100.0


def _compression_opportunity_score(
    earnings_growth: float | None,
    revenue_growth: float | None,
    price_return: float | None,
    base_cagr: float | None,
    current_pe: float | None,
    prior_pe: float | None,
    absolute_pe_discount: float | None,
) -> float | None:
    if earnings_growth is None or price_return is None:
        return None

    raw_gap = earnings_growth - price_return

    quality_multiplier = 1.0
    if revenue_growth is None:
        quality_multiplier *= 0.8
    elif revenue_growth < 0:
        quality_multiplier *= 0.45
    elif revenue_growth < 0.05:
        quality_multiplier *= 0.75

    if current_pe is None or current_pe <= 0:
        quality_multiplier *= 0.7

    cagr_value = safe_float(base_cagr)
    if cagr_value is None:
        quality_multiplier *= 0.65
    else:
        quality_multiplier *= min(1.75, max(0.25, cagr_value / 0.20))

    starting_multiple = prior_pe if prior_pe is not None else current_pe
    starting_multiple_penalty = 0.0
    if starting_multiple is not None:
        starting_multiple_penalty = min(
            0.75,
            max(0.0, (starting_multiple - 40.0) / 80.0),
        )

    relative_compression_score = max(0.0, raw_gap) * quality_multiplier * (
        1.0 - starting_multiple_penalty
    )

    absolute_discount = safe_float(absolute_pe_discount)
    absolute_pe_score = 0.0
    if absolute_discount is not None and absolute_discount > 0:
        absolute_pe_score = absolute_discount * quality_multiplier * 0.45

    if relative_compression_score <= 0 and absolute_pe_score <= 0:
        return raw_gap

    return relative_compression_score + absolute_pe_score


def _absolute_pe_discount(
    earnings_growth: float | None,
    revenue_growth: float | None,
    base_cagr: float | None,
    current_pe: float | None,
) -> tuple[float | None, float | None]:
    current_pe_value = safe_float(current_pe)
    if current_pe_value is None or current_pe_value <= 0:
        return None, None

    growth_candidates = [
        value
        for value in (
            safe_float(earnings_growth),
            safe_float(revenue_growth),
            safe_float(base_cagr),
        )
        if value is not None and value > 0
    ]
    if not growth_candidates:
        return None, None

    growth_anchor = max(growth_candidates)
    fair_growth_pe = min(75.0, max(8.0, growth_anchor * 100.0))
    return (fair_growth_pe / current_pe_value) - 1.0, current_pe_value / (
        growth_anchor * 100.0
    )


def _sort_summary_rows(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    if not rows:
        return []
    df = pd.DataFrame(rows)
    df = df.sort_values(
        by=["bottom_pinned", "action_rank", "weighted_cagr_y3"],
        ascending=[True, True, False],
        na_position="last",
    )
    return df.to_dict(orient="records")


def _dataframe_records(df: pd.DataFrame) -> list[dict[str, Any]]:
    if df is None or df.empty:
        return []
    cleaned = df.where(pd.notna(df), None)
    return cleaned.to_dict(orient="records")


def apply_portfolio_controls(
    scenario_inputs: dict[str, Any],
    updates: list[dict[str, Any]],
    portfolio_shares_map: dict[str, Optional[float]],
) -> dict[str, Any]:
    for item in updates:
        ticker = str(item.get("ticker", "")).strip().upper()
        if not ticker:
            continue
        # Held tickers nobody has saved assumptions for (cash funds like
        # SPAXX) still show as rows built from defaults. Give them an entry so
        # the control sticks; missing scenario fields fill from defaults later.
        if ticker not in scenario_inputs and ticker in portfolio_shares_map:
            scenario_inputs[ticker] = {}
        if not isinstance(scenario_inputs.get(ticker), dict):
            continue

        state = scenario_inputs[ticker]

        if item.get("show_in_holdings") is not None:
            display_rules = ensure_display_rules(state.get("display_rules"))
            display_rules["show_in_holdings"] = bool(item["show_in_holdings"])
            state["display_rules"] = display_rules

        if (
            item.get("include_in_redistribution") is not None
            or item.get("eligible_redistribution_shares") is not None
        ):
            rules = ensure_redistribution_rules(state.get("redistribution_rules"))
            owned = safe_float(portfolio_shares_map.get(ticker), 0.0) or 0.0

            if item.get("include_in_redistribution") is not None:
                rules["include_in_redistribution"] = bool(item["include_in_redistribution"])

            if item.get("eligible_redistribution_shares") is not None:
                eligible = safe_float(item["eligible_redistribution_shares"], owned)
                rules["eligible_redistribution_shares"] = min(
                    max(eligible or 0.0, 0.0),
                    owned,
                )
            elif rules["include_in_redistribution"] and rules[
                "eligible_redistribution_shares"
            ] is None:
                rules["eligible_redistribution_shares"] = owned

            state["redistribution_rules"] = ensure_redistribution_rules(rules)

    return scenario_inputs


# Timing breakdown of the most recent build_portfolio_views call, logged by the
# portfolio view endpoint to diagnose slow Holdings loads.
LAST_BUILD_TIMING: dict[str, Any] = {}


def build_portfolio_views(
    tickers_config: dict[str, Any],
    scenario_inputs: dict[str, Any],
    settings: dict[str, Any],
    management_shares: dict[str, dict[str, float]] | None = None,
    position_summaries: dict[str, dict[str, Any]] | None = None,
    price_history: dict[str, list[dict[str, Any]]] | None = None,
    earnings_calendar: dict[str, Any] | None = None,
    reported_fundamentals: dict[str, Any] | None = None,
    force_refresh: bool = False,
) -> dict[str, Any]:
    portfolio_rows = normalize_portfolio(tickers_config.get("portfolio", []))
    portfolio_tickers = [row["ticker"] for row in portfolio_rows]
    portfolio_set = set(portfolio_tickers)
    watchlist = normalize_watchlist(tickers_config.get("watchlist", []), portfolio_set)
    all_tickers = sorted(set(portfolio_tickers).union(watchlist))

    portfolio_shares_map = {row["ticker"]: row["shares"] for row in portfolio_rows}
    for ticker, position_summary in (position_summaries or {}).items():
        if ticker not in portfolio_shares_map:
            continue
        if safe_float(position_summary.get("transaction_count"), 0.0) <= 0:
            continue
        transaction_shares = safe_float(position_summary.get("current_shares"))
        if transaction_shares is None:
            continue
        portfolio_shares_map[ticker] = transaction_shares
    bottom_pinned_tickers = settings.get("bottom_pinned_tickers", [])
    price_history = price_history if price_history is not None else load_price_history_store()
    try:
        intraday_samples = latest_session_prices(all_tickers)
    except Exception as exc:  # The daily prices are still usable without it.
        print(f"Intraday quotes unavailable: {exc}")
        intraday_samples = {}

    timing_started = time.perf_counter()
    market_df = get_live_market_data(
        all_tickers,
        force_refresh=force_refresh,
        max_age_hours=12 if force_refresh else 99999,
    ).copy()
    market_done = time.perf_counter()

    summary_rows: list[dict[str, Any]] = []
    saved_scenario_states: dict[str, dict[str, Any]] = {}
    ticker_seconds: dict[str, float] = {}
    for ticker in all_tickers:
        ticker_started = time.perf_counter()
        row_match = market_df[market_df["ticker"] == ticker]
        market_row = row_match.iloc[0].to_dict() if not row_match.empty else {"ticker": ticker}
        market_row = _apply_price_store_fallback(market_row, ticker, price_history)
        market_row = _apply_intraday_quote(market_row, intraday_samples.get(ticker))
        raw_state = scenario_inputs.get(ticker)
        if isinstance(raw_state, dict):
            saved_scenario_states[ticker] = raw_state
        state = prepare_ticker_state(
            raw_state if isinstance(raw_state, dict) else None,
            market_row,
            (reported_fundamentals or {}).get(ticker),
        )
        summary_rows.append(
            _build_summary_row(
                ticker,
                market_row,
                state,
                settings,
                portfolio_shares_map.get(ticker),
                bottom_pinned_tickers,
            ),
        )
        ticker_seconds[ticker] = time.perf_counter() - ticker_started
    tickers_done = time.perf_counter()

    summary_df = pd.DataFrame(summary_rows)

    if summary_df.empty:
        failed_df = pd.DataFrame(columns=["ticker", "status", "cache_source"])
    else:
        failed_df = summary_df[
            ~summary_df["status"].astype(str).str.startswith("OK")
        ].copy()

    portfolio_summary_rows = [
        row
        for row in summary_rows
        if row["ticker"] in portfolio_set
    ]
    for row in portfolio_summary_rows:
        row["shares"] = portfolio_shares_map.get(row["ticker"])
        mode_shares = (management_shares or {}).get(row["ticker"], {})
        managed_shares = min(
            max(safe_float(mode_shares.get("managed"), row["shares"]) or 0.0, 0.0),
            max(safe_float(row["shares"], 0.0) or 0.0, 0.0),
        )
        track_shares = max(safe_float(mode_shares.get("track"), 0.0) or 0.0, 0.0)
        excluded_shares = max(
            safe_float(mode_shares.get("excluded"), 0.0) or 0.0,
            0.0,
        )
        row["managed_shares"] = managed_shares
        row["track_shares"] = track_shares
        row["excluded_shares"] = excluded_shares
        row["cost_by_mode"] = {
            mode: {
                "cost": safe_float(mode_shares.get(f"{mode}_cost"), 0.0) or 0.0,
                "shares": safe_float(mode_shares.get(f"{mode}_cost_shares"), 0.0) or 0.0,
            }
            for mode in ("managed", "track", "excluded")
        }
        earnings = (earnings_calendar or {}).get(row["ticker"], {})
        if not isinstance(earnings, dict):
            earnings = {}
        row["next_earnings_date"] = earnings.get("next_earnings_date")
        row["next_earnings_time"] = earnings.get("time")
        row["next_earnings_source"] = earnings.get("source")
        row["next_earnings_confidence"] = earnings.get("confidence")
        row["next_earnings_fiscal_quarter"] = earnings.get("fiscal_quarter_ending")
        row["next_earnings_eps_forecast"] = earnings.get("eps_forecast")
        position_summary = (position_summaries or {}).get(row["ticker"], {})
        row["total_cost_basis"] = safe_float(
            position_summary.get("total_cost_basis"),
            None,
        )
        row["average_cost_per_share"] = safe_float(
            position_summary.get("average_cost_per_share"),
            None,
        )
        price_return_1y, prior_price_1y, prior_price_date_1y = _price_return_from_history(
            row["ticker"],
            safe_float(row.get("price")),
            price_history,
        )
        stock_detail_state = saved_scenario_states.get(row["ticker"], {})
        earnings_growth = _positive_growth(
            row.get("net_income_ttm"),
            row.get("prior_net_income_ttm"),
        )
        earnings_growth_source = "actual"
        if earnings_growth is None:
            earnings_growth = _stock_detail_projection_growth(
                stock_detail_state,
                "net_income_growth_rates",
            )
            earnings_growth_source = (
                "stock_detail_projection" if earnings_growth is not None else None
            )
        revenue_growth = _positive_growth(
            row.get("ttm_revenue"),
            row.get("prior_ttm_revenue"),
        )
        revenue_growth_source = "actual"
        if revenue_growth is None:
            revenue_growth = _stock_detail_projection_growth(
                stock_detail_state,
                "rev_growth_rates",
            )
            revenue_growth_source = (
                "stock_detail_projection" if revenue_growth is not None else None
            )
        multiple_change = None
        if (
            price_return_1y is not None
            and earnings_growth is not None
            and earnings_growth > -1
        ):
            multiple_change = ((1 + price_return_1y) / (1 + earnings_growth)) - 1

        prior_pe = None
        current_pe = safe_float(row.get("current_pe"))
        if current_pe is not None and multiple_change is not None and multiple_change > -1:
            prior_pe = current_pe / (1 + multiple_change)

        base_cagr = safe_float(row.get("base_cagr_y3"))
        cagr_gap = None
        if base_cagr is not None and price_return_1y is not None:
            cagr_gap = base_cagr - price_return_1y
        absolute_pe_discount, growth_adjusted_pe = _absolute_pe_discount(
            earnings_growth,
            revenue_growth,
            base_cagr,
            current_pe,
        )

        row["prior_price_1y"] = prior_price_1y
        row["prior_price_date_1y"] = prior_price_date_1y
        row["price_return_1y"] = price_return_1y
        row["earnings_growth_1y"] = earnings_growth
        row["earnings_growth_source"] = earnings_growth_source
        row["revenue_growth_1y"] = revenue_growth
        row["revenue_growth_source"] = revenue_growth_source
        row["multiple_change_1y"] = multiple_change
        row["prior_pe_1y"] = prior_pe
        row["cagr_gap_1y"] = cagr_gap
        row["absolute_pe_discount"] = absolute_pe_discount
        row["growth_adjusted_pe"] = growth_adjusted_pe
        row["compression_opportunity_score"] = _compression_opportunity_score(
            earnings_growth,
            revenue_growth,
            price_return_1y,
            base_cagr,
            current_pe,
            prior_pe,
            absolute_pe_discount,
        )
        row["management_mode"] = (
            "managed"
            if managed_shares > 0 and track_shares <= 0 and excluded_shares <= 0
            else "track"
            if track_shares > 0 and managed_shares <= 0 and excluded_shares <= 0
            else "excluded"
            if excluded_shares > 0 and managed_shares <= 0 and track_shares <= 0
            else "mixed"
        )

        configured_eligible = safe_float(
            row.get("eligible_redistribution_shares"),
            row["shares"],
        )
        row["eligible_redistribution_shares"] = min(
            max(configured_eligible or 0.0, 0.0),
            managed_shares,
        )
        row["include_in_redistribution"] = bool(
            row.get("include_in_redistribution", False) and managed_shares > 0,
        )
        row["locked_shares"] = max(
            (safe_float(row["shares"], 0.0) or 0.0)
            - row["eligible_redistribution_shares"],
            0.0,
        )

    watchlist_summary_rows = [
        row for row in summary_rows if row["ticker"] in watchlist
    ]

    portfolio_sorted = _sort_summary_rows(portfolio_summary_rows)
    watchlist_sorted = _sort_summary_rows(watchlist_summary_rows)

    action_queue_rows: list[dict[str, Any]] = []
    action_queue_summary: dict[str, Any] = {
        "total_portfolio_value": 0.0,
        "redistribution_pool_value": 0.0,
        "total_buy_dollars": 0.0,
        "total_trim_dollars": 0.0,
        "review_count": 0,
        "action_count": 0,
    }

    if portfolio_sorted:
        portfolio_df = pd.DataFrame(portfolio_sorted)
        action_queue_df, action_queue_summary = build_action_queue(
            portfolio_df,
            settings,
        )
        action_queue_rows = _dataframe_records(action_queue_df)

    data_issues = [
        {
            "ticker": row["ticker"],
            "status": row.get("status"),
            "cache_source": row.get("cache_source"),
        }
        for row in failed_df.to_dict(orient="records")
    ]

    finished = time.perf_counter()
    LAST_BUILD_TIMING.clear()
    LAST_BUILD_TIMING.update(
        {
            "market": round(market_done - timing_started, 3),
            "tickers": round(tickers_done - market_done, 3),
            "rest": round(finished - tickers_done, 3),
            "ticker_count": len(all_tickers),
            "market_sources": dict(
                Counter(str(v) for v in market_df.get("cache_source", pd.Series(dtype=str)).tolist())
            ),
            "unpriced_tickers": sorted(
                str(t)
                for t, src in zip(
                    market_df.get("ticker", pd.Series(dtype=str)).tolist(),
                    market_df.get("cache_source", pd.Series(dtype=str)).tolist(),
                )
                if src == "none"
            ),
            "slowest_tickers": {
                t: round(sec, 3)
                for t, sec in sorted(ticker_seconds.items(), key=lambda kv: -kv[1])[:5]
            },
        }
    )

    return {
        "portfolio": portfolio_sorted,
        "watchlist": watchlist_sorted,
        "action_queue": action_queue_rows,
        "action_queue_summary": action_queue_summary,
        "metrics": {
            "portfolio_positions": len(portfolio_tickers),
            "watchlist_names": len(watchlist),
            "tracked_names": len(summary_rows),
            "data_issues": len(data_issues),
        },
        "data_issues": data_issues,
    }


ACTUALS_FIELDS = ("latest_quarter_revenue", "latest_quarter_net_income", "shares_outstanding")


def _scenario_forecast(state: dict[str, Any], current_price: float | None, growth_pe_table: Any) -> dict[str, Any]:
    """Each scenario's EPS, P/E and 3-year target, the same math as Holdings."""
    shared_growth_weight = state["base"]["growth_weight_pct"]  # see _build_summary_row
    result = {}
    for scenario_name in SCENARIO_NAMES:
        scenario = state[scenario_name]
        df, summary = build_scenario_matrix(
            current_price=current_price,
            latest_quarter_revenue=state.get("latest_quarter_revenue"),
            latest_quarter_net_income=state.get("latest_quarter_net_income"),
            shares_outstanding=state.get("shares_outstanding"),
            rev_growth_rates=scenario["rev_growth_rates"],
            net_income_growth_rates=scenario["net_income_growth_rates"],
            durable_growth_view=scenario["durable_growth_view"],
            growth_weight_pct=shared_growth_weight,
            growth_pe_table=growth_pe_table,
        )
        summary = summary or {}
        eps_y3 = safe_float(df.loc["EPS", "Year 3"]) if df is not None else None
        result[scenario_name] = {
            "eps_now": summary.get("annualized_eps"),
            "eps_y3": eps_y3,
            "current_pe": summary.get("current_pe"),
            "growth_implied_pe": summary.get("growth_implied_pe"),
            "exit_pe": summary.get("blended_future_pe"),
            "price_y3": summary.get("price_y3"),
            "cagr_y3": summary.get("cagr_y3"),
        }
    return result


def forecast_snapshots(
    raw_states: dict[str, dict[str, Any] | None],
    settings: dict[str, Any],
    reported_fundamentals: dict[str, Any] | None = None,
    actuals_overrides: dict[str, dict[str, float]] | None = None,
) -> dict[str, dict[str, Any]]:
    """Forecast numbers for each ticker from the given saved inputs.

    `actuals_overrides` replaces the latest quarter or share count after the
    reported-filing overlay, for what-if checks. Prices come from the cached
    quotes, imported closes and intraday samples, as on Holdings.
    """
    tickers = sorted(raw_states)
    if not tickers:
        return {}
    growth_pe_table = settings.get("growth_pe_table", DEFAULT_GROWTH_PE_TABLE)
    price_history = load_price_history_store()
    try:
        intraday_samples = latest_session_prices(tickers)
    except Exception as exc:
        print(f"Intraday quotes unavailable: {exc}")
        intraday_samples = {}
    market_df = get_live_market_data(tickers, force_refresh=False, max_age_hours=99999)
    results = {}
    for ticker in tickers:
        row_match = market_df[market_df["ticker"] == ticker]
        market_row = row_match.iloc[0].to_dict() if not row_match.empty else {"ticker": ticker}
        market_row = _apply_price_store_fallback(market_row, ticker, price_history)
        market_row = _apply_intraday_quote(market_row, intraday_samples.get(ticker))
        raw = raw_states[ticker]
        state = prepare_ticker_state(raw if isinstance(raw, dict) else None, market_row, (reported_fundamentals or {}).get(ticker))
        for field, value in ((actuals_overrides or {}).get(ticker) or {}).items():
            if field in ACTUALS_FIELDS and safe_float(value) is not None:
                state[field] = safe_float(value)
        price = safe_float(market_row.get("price"))
        results[ticker] = {
            "price": price,
            "actuals_source": state.get("actuals_source_used"),
            "actuals_period_end": state.get("actuals_reported_period_end"),
            "latest_quarter_revenue": safe_float(state.get("latest_quarter_revenue")),
            "latest_quarter_net_income": safe_float(state.get("latest_quarter_net_income")),
            "shares_outstanding": safe_float(state.get("shares_outstanding")),
            "growth_weight_pct": safe_float(state["base"].get("growth_weight_pct")),
            "scenarios": _scenario_forecast(state, price, growth_pe_table),
        }
    return results
