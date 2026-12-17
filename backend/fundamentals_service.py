"""Company fundamentals from outside sources.

SEC reported figures, Nasdaq earnings dates and analyst estimates, and
StockAnalysis forecasts. `_sec_ticker_map_cache` is reassigned with `global`;
use load_sec_ticker_map() rather than importing it.
"""

from __future__ import annotations

import re
from concurrent.futures import ThreadPoolExecutor, as_completed
from concurrent.futures import TimeoutError as FuturesTimeout
from datetime import datetime, timedelta, timezone
from typing import Any

import requests

from backend.logic import safe_float
from backend.state_store import (
    load_earnings_calendar,
    load_reported_fundamentals,
    load_scenario_inputs,
    save_earnings_calendar,
    save_reported_fundamentals,
    save_scenario_inputs,
)
from backend.utils import normalize_ticker


SEC_TICKER_MAP_URL = "https://www.sec.gov/files/company_tickers.json"
SEC_COMPANY_FACTS_URL = "https://data.sec.gov/api/xbrl/companyfacts/CIK{cik}.json"
NASDAQ_EARNINGS_URL = "https://api.nasdaq.com/api/calendar/earnings"
# The refresh asks Nasdaq for each day ahead. When Nasdaq is slow or hanging,
# each day gives up after EARNINGS_REQUEST_SECONDS and the whole refresh after
# EARNINGS_REFRESH_SECONDS (well inside Cloud Run's 5-minute request limit);
# days not fetched in time keep the dates already saved.
EARNINGS_REQUEST_SECONDS = 8
EARNINGS_REFRESH_SECONDS = 90
NASDAQ_ANALYST_EARNINGS_URL = "https://api.nasdaq.com/api/analyst/{ticker}/earnings-forecast"
SEC_HEADERS = {
    "User-Agent": "stock-monitor/1.0 pdoucette5@gmail.com",
    "Accept-Encoding": "gzip, deflate",
}
NASDAQ_HEADERS = {
    "User-Agent": "Mozilla/5.0",
    "Accept": "application/json, text/plain, */*",
    "Origin": "https://www.nasdaq.com",
    "Referer": "https://www.nasdaq.com/",
}
REVENUE_FACT_CANDIDATES = (
    "RevenuesNetOfInterestExpense",
    "RevenueFromContractWithCustomerExcludingAssessedTax",
    "Revenues",
    "SalesRevenueNet",
    "SalesRevenueGoodsNet",
    "SalesRevenueServicesNet",
)
NET_INCOME_FACT_CANDIDATES = (
    "NetIncomeLoss",
    "ProfitLoss",
    "NetIncomeLossAvailableToCommonStockholdersBasic",
)
SHARES_FACT_CANDIDATES = (
    "EntityCommonStockSharesOutstanding",
    "CommonStocksIncludingAdditionalPaidInCapitalMember",
)
_sec_ticker_map_cache: dict[str, str] | None = None


def _sec_get_json(url: str) -> Any:
    response = requests.get(url, headers=SEC_HEADERS, timeout=30)
    response.raise_for_status()
    return response.json()


def load_sec_ticker_map() -> dict[str, str]:
    global _sec_ticker_map_cache
    if _sec_ticker_map_cache is not None:
        return _sec_ticker_map_cache

    payload = _sec_get_json(SEC_TICKER_MAP_URL)
    mapping: dict[str, str] = {}
    if isinstance(payload, dict):
        for item in payload.values():
            if not isinstance(item, dict):
                continue
            ticker = normalize_ticker(item.get("ticker", ""))
            cik = item.get("cik_str")
            if ticker and cik is not None:
                mapping[ticker] = str(cik).zfill(10)
    _sec_ticker_map_cache = mapping
    return mapping


def _parse_compact_number(value: Any) -> float | None:
    if value is None:
        return None
    if isinstance(value, (int, float)):
        return safe_float(value)
    text = str(value).strip().strip('"').strip("'")
    if not text or text == "[PRO]" or text in {"null", "void 0", "undefined"}:
        return None
    multiplier = 1.0
    suffix = text[-1:].upper()
    if suffix in {"K", "M", "B", "T"}:
        multiplier = {
            "K": 1_000.0,
            "M": 1_000_000.0,
            "B": 1_000_000_000.0,
            "T": 1_000_000_000_000.0,
        }[suffix]
        text = text[:-1]
    text = text.replace("$", "").replace(",", "").replace("%", "")
    parsed = safe_float(text)
    return parsed * multiplier if parsed is not None else None


def _nasdaq_yearly_eps_rows(ticker: str) -> list[dict[str, Any]]:
    response = requests.get(
        NASDAQ_ANALYST_EARNINGS_URL.format(ticker=ticker),
        headers=NASDAQ_HEADERS,
        timeout=20,
    )
    response.raise_for_status()
    payload = response.json()
    data = payload.get("data") if isinstance(payload, dict) else None
    forecast = data.get("yearlyForecast") if isinstance(data, dict) else None
    rows = forecast.get("rows") if isinstance(forecast, dict) else None
    return [row for row in rows if isinstance(row, dict)] if isinstance(rows, list) else []


NASDAQ_QUARTERLY_EPS_URL = "https://api.nasdaq.com/api/quote/{ticker}/eps"


def _nasdaq_quarterly_eps(ticker: str) -> list[dict[str, Any]]:
    """The last four reported quarters (actual EPS) and the next four (consensus)."""
    response = requests.get(
        NASDAQ_QUARTERLY_EPS_URL.format(ticker=ticker),
        params={"assetclass": "stocks"},
        headers=NASDAQ_HEADERS,
        timeout=20,
    )
    response.raise_for_status()
    payload = response.json()
    data = payload.get("data") if isinstance(payload, dict) else None
    rows = data.get("earningsPerShare") if isinstance(data, dict) else None
    return [row for row in rows if isinstance(row, dict)] if isinstance(rows, list) else []


def _growth_pct(later: float | None, earlier: float | None) -> float | None:
    """Growth from a positive base. From a loss, or from a base near zero
    (more than 10x growth), the percentage means nothing, so it is left out."""
    if later is None or earlier is None or earlier <= 0 or later / earlier > 10:
        return None
    return (later / earlier - 1.0) * 100.0


# A reported quarter this far from its consensus, which analysts did not
# follow into the next quarter, is treated as a one-off (e.g. an investment
# gain): the starting point uses the consensus instead.
ONE_OFF_SURPRISE = 0.5


# The lowest and highest estimates are single analysts, so they are shown only
# for fiscal years at least this many analysts cover.
MIN_ANALYSTS_FOR_RANGE = 5
# An extreme this far from the consensus (under a quarter, or over four times)
# is one analyst's outlier, not a bear or bull case, so it is left out too.
OUTLIER_RATIO = 4.0
RANGE_FIELDS = {"bear": "lowEPSForecast", "base": "consensusEPSForecast", "bull": "highEPSForecast"}


def online_projection_from_nasdaq(quarters: list[dict[str, Any]], years: list[dict[str, Any]]) -> dict[str, Any]:
    """Analyst EPS growth, on the same adjusted basis throughout, for the
    lowest estimate (bear), the consensus average (base) and the highest (bull).

    Y1: twelve months ahead against the latest reported quarter x 4, the same
    starting point as the forecast's year 1, so the two compare directly. For
    the consensus that is the next four quarters' estimates; the low and high
    scale it by where they sit against the consensus for the next full fiscal
    year. Y2: the step between the next two fiscal years that are
    wholly forecast (the current year already includes reported quarters).
    Each scenario is a path of EPS levels, so its year-2 EPS is that year's
    lowest (or highest) estimate. Nasdaq has no revenue estimates.
    """
    def has_data(row: dict[str, Any]) -> bool:
        # Nasdaq lists quarters before a company was public as 0 and 0.
        return bool(_parse_compact_number(row.get("earnings")) or _parse_compact_number(row.get("consensus")))

    previous = [row for row in quarters if row.get("type") == "PreviousQuarter" and has_data(row)]
    upcoming = [_parse_compact_number(row.get("consensus")) for row in quarters if row.get("type") == "UpcomingQuarter"][:4]
    forward = sum(upcoming) if len(upcoming) == 4 and None not in upcoming else None
    one_offs: list[str] = []
    latest_eps = None
    latest_period = None
    if previous:
        latest = previous[-1]
        latest_period = latest.get("period")
        latest_eps = _parse_compact_number(latest.get("earnings"))
        expected = _parse_compact_number(latest.get("consensus"))
        following = upcoming[0] if upcoming else None
        if (
            latest_eps is not None and expected and expected > 0
            and abs(latest_eps / expected - 1.0) > ONE_OFF_SURPRISE
            and following is not None
            and abs(following - expected) < abs(following - latest_eps)
        ):
            # Analysts expect the next quarter back near the old level.
            one_offs.append(f"{latest_period}: reported {latest_eps:g} vs consensus {expected:g}, next quarter expected at {following:g}")
            latest_eps = expected
    run_rate = latest_eps * 4 if latest_eps is not None else None
    if run_rate is None:
        y1_note = "no reported quarter to start from"
    elif forward is None:
        y1_note = "no consensus for the next four quarters"
    elif run_rate <= 0:
        y1_note = f"the latest quarter was a loss (EPS {latest_eps:g}), so growth from it means nothing; next 4 quarters ${forward:.2f}"
    elif forward / run_rate > 10:
        y1_note = f"next 4 quarters ${forward:.2f} vs latest quarter x 4 ${run_rate:.2f} is more than 10x, so the percentage means nothing"
    else:
        y1_note = None
    rows = years[:3]
    counts = [_parse_compact_number(row.get("noOfEstimates")) for row in rows]
    # The next two fiscal years wholly forecast: Nasdaq's second and third rows.
    next_years = rows[1:3] if len(rows) == 3 else []
    next_counts = counts[1:3] if len(rows) == 3 else []

    def level(row: dict[str, Any], scenario: str) -> float | None:
        return _parse_compact_number(row.get(RANGE_FIELDS[scenario]))

    def usable(index: int, scenario: str) -> tuple[bool, str | None]:
        """Whether this year's low or high can stand for a bear or bull case."""
        if scenario == "base":
            return True, None
        row, count = next_years[index], next_counts[index] or 0
        end = row.get("fiscalEnd")
        if count < MIN_ANALYSTS_FOR_RANGE:
            return False, f"FY {end}: only {count:g} analysts"
        extreme, consensus = level(row, scenario), level(row, "base")
        if extreme is None or consensus is None or consensus <= 0:
            return False, f"FY {end}: no {'low' if scenario == 'bear' else 'high'} estimate"
        if extreme < consensus / OUTLIER_RATIO or extreme > consensus * OUTLIER_RATIO:
            return False, f"FY {end}: the {'lowest' if scenario == 'bear' else 'highest'} estimate (${extreme:g} vs ${consensus:g} consensus) looks like one analyst's outlier"
        return True, None

    scenarios = {}
    for scenario in RANGE_FIELDS:
        y1 = y2 = level_y1 = level_y2 = None
        notes: list[str] = []
        if next_years:
            ok_first, note_first = usable(0, scenario)
            ok_second, note_second = usable(1, scenario)
            notes = [note for note in (note_first, note_second) if note]
            first, second = level(next_years[0], scenario), level(next_years[1], scenario)
            consensus_first = level(next_years[0], "base")
            if ok_first and forward is not None and first is not None and consensus_first and consensus_first > 0:
                level_y1 = forward * first / consensus_first
                y1 = _growth_pct(level_y1, run_rate)
            if ok_first and ok_second:
                level_y2 = second
                y2 = _growth_pct(second, first)
        elif scenario == "base":
            level_y1 = forward
            y1 = _growth_pct(forward, run_rate)
        if y1 is None and y1_note:
            notes = [f"Y1: {y1_note}", *notes]
        scenarios[scenario] = {
            "earnings_growth": [y1, y2, None],
            "eps_levels": [None if level_y1 is None else round(level_y1, 4), None if level_y2 is None else round(level_y2, 4), None],
            "notes": notes,
        }
    annual = [(str(row.get("fiscalEnd") or ""), row) for row in rows]
    return {
        # The consensus, as before, for anything that reads only one projection.
        "earnings_growth": scenarios["base"]["earnings_growth"],
        "revenue_growth": [None, None, None],
        "scenarios": scenarios,
        "periods": [
            f"Next 4 quarters vs latest quarter ({latest_period}) x 4" if latest_period else None,
            f"FY {annual[2][0]} vs FY {annual[1][0]}" if next_years else None,
            None,
        ],
        "run_rate_eps": None if run_rate is None else round(run_rate, 4),
        "forward_eps": None if forward is None else round(forward, 4),
        "one_off_quarters": one_offs,
        "min_analysts_for_range": MIN_ANALYSTS_FOR_RANGE,
        "annual_eps_estimates": [
            {"fiscal_end": end, "low": level(row, "bear"), "eps": level(row, "base"), "high": level(row, "bull"), "estimates": count}
            for (end, row), count in zip(annual, counts)
        ],
    }


def fetch_online_projection(ticker: str) -> dict[str, Any]:
    normalized = normalize_ticker(ticker)
    if not normalized:
        raise ValueError("Ticker is required")
    quarters = _nasdaq_quarterly_eps(normalized)
    years = _nasdaq_yearly_eps_rows(normalized)
    projection = online_projection_from_nasdaq(quarters, years)
    if not any(value is not None for value in projection["earnings_growth"]):
        raise ValueError(f"Nasdaq has no analyst EPS consensus for {normalized}")
    now = datetime.now(timezone.utc).isoformat()
    return {
        "source": "nasdaq-consensus",
        "source_url": NASDAQ_ANALYST_EARNINGS_URL.format(ticker=normalized),
        "fetched_at": now,
        "as_of": now[:10],
        **projection,
    }


def refresh_online_projections(tickers: list[str]) -> dict[str, Any]:
    """Re-pull only the online projection (analyst consensus) for each ticker.

    Leaves the SEC actuals as they are. A ticker the source does not cover
    keeps no projection and records why.
    """
    stored = load_reported_fundamentals()
    normalized = sorted({normalize_ticker(ticker) for ticker in tickers if normalize_ticker(ticker)})
    refreshed, errors = [], {}
    with ThreadPoolExecutor(max_workers=4) as executor:
        futures = {executor.submit(fetch_online_projection, ticker): ticker for ticker in normalized}
        for future in as_completed(futures):
            ticker = futures[future]
            entry = stored.setdefault(ticker, {"ticker": ticker})
            try:
                entry["online_projection"] = future.result()
                entry.pop("online_projection_error", None)
                refreshed.append(ticker)
            except Exception as exc:
                entry.pop("online_projection", None)
                entry["online_projection_error"] = str(exc)
                errors[ticker] = str(exc)
    save_reported_fundamentals(stored)
    return {"refreshed": sorted(refreshed), "errors": dict(sorted(errors.items()))}


def _duration_days(fact: dict[str, Any]) -> int | None:
    start = fact.get("start")
    end = fact.get("end")
    if not start or not end:
        return None
    try:
        start_date = datetime.fromisoformat(str(start)).date()
        end_date = datetime.fromisoformat(str(end)).date()
    except ValueError:
        return None
    return (end_date - start_date).days


def _fact_units(company_facts: dict[str, Any], concept: str, unit: str) -> list[dict[str, Any]]:
    facts = company_facts.get("facts")
    if not isinstance(facts, dict):
        return []
    matches: list[dict[str, Any]] = []
    for namespace, namespace_facts in facts.items():
        if not isinstance(namespace_facts, dict):
            continue
        concept_payload = namespace_facts.get(concept)
        if not isinstance(concept_payload, dict):
            continue
        units = concept_payload.get("units")
        if not isinstance(units, dict):
            continue
        rows = units.get(unit)
        if isinstance(rows, list):
            matches.extend({**row, "namespace": namespace} for row in rows if isinstance(row, dict))
    return matches


def _latest_quarterly_fact(
    company_facts: dict[str, Any],
    concepts: tuple[str, ...],
    unit: str,
) -> dict[str, Any] | None:
    candidates: list[dict[str, Any]] = []
    for priority, concept in enumerate(reversed(concepts), start=1):
        for fact in _fact_units(company_facts, concept, unit):
            if safe_float(fact.get("val")) is None:
                continue
            form = str(fact.get("form") or "")
            if form not in {"10-Q", "10-K"}:
                continue
            duration = _duration_days(fact)
            if duration is None or duration > 130:
                continue
            candidates.append(
                {
                    **fact,
                    "concept": concept,
                    "concept_priority": priority,
                    "duration_days": duration,
                },
            )

    if not candidates:
        return None

    candidates.sort(
        key=lambda item: (
            str(item.get("end") or ""),
            int(item.get("concept_priority") or 0),
            str(item.get("filed") or ""),
        ),
        reverse=True,
    )
    return candidates[0]


def _latest_instant_fact(
    company_facts: dict[str, Any],
    concepts: tuple[str, ...],
    unit: str,
) -> dict[str, Any] | None:
    candidates: list[dict[str, Any]] = []
    for concept in concepts:
        for fact in _fact_units(company_facts, concept, unit):
            if safe_float(fact.get("val")) is None:
                continue
            form = str(fact.get("form") or "")
            if form not in {"10-Q", "10-K"}:
                continue
            candidates.append({**fact, "concept": concept})

    if not candidates:
        return None

    candidates.sort(
        key=lambda item: (
            str(item.get("end") or ""),
            str(item.get("filed") or ""),
            str(item.get("concept") or ""),
        ),
        reverse=True,
    )
    return candidates[0]


def fetch_sec_reported_fundamentals(ticker: str) -> dict[str, Any]:
    normalized = normalize_ticker(ticker)
    if not normalized:
        raise ValueError("Ticker is required")

    cik = load_sec_ticker_map().get(normalized)
    if not cik:
        raise ValueError(f"No SEC CIK found for {normalized}")

    company_facts = _sec_get_json(SEC_COMPANY_FACTS_URL.format(cik=cik))
    revenue_fact = _latest_quarterly_fact(
        company_facts,
        REVENUE_FACT_CANDIDATES,
        "USD",
    )
    net_income_fact = _latest_quarterly_fact(
        company_facts,
        NET_INCOME_FACT_CANDIDATES,
        "USD",
    )
    shares_fact = _latest_instant_fact(
        company_facts,
        ("EntityCommonStockSharesOutstanding",),
        "shares",
    )

    missing = []
    if revenue_fact is None:
        missing.append("quarterly revenue")
    if net_income_fact is None:
        missing.append("quarterly net income")
    if shares_fact is None:
        missing.append("shares outstanding")

    period_end = next(
        (
            fact.get("end")
            for fact in (revenue_fact, net_income_fact, shares_fact)
            if isinstance(fact, dict) and fact.get("end")
        ),
        None,
    )
    filed_date = None
    form = None
    for fact in (revenue_fact, net_income_fact, shares_fact):
        if not isinstance(fact, dict):
            continue
        filed_date = max(filter(None, [filed_date, fact.get("filed")]), default=None)
        form = form or fact.get("form")

    confidence = "high" if not missing else "partial"
    payload = {
        "ticker": normalized,
        "cik": cik,
        "source": "sec-companyfacts",
        "source_url": SEC_COMPANY_FACTS_URL.format(cik=cik),
        "fetched_at": datetime.now(timezone.utc).isoformat(),
        "period_end": period_end,
        "filed_date": filed_date,
        "form": form,
        "latest_quarter_revenue": safe_float(
            revenue_fact.get("val") if isinstance(revenue_fact, dict) else None,
        ),
        "latest_quarter_net_income": safe_float(
            net_income_fact.get("val") if isinstance(net_income_fact, dict) else None,
        ),
        "shares_outstanding": safe_float(
            shares_fact.get("val") if isinstance(shares_fact, dict) else None,
        ),
        "revenue_concept": revenue_fact.get("concept") if isinstance(revenue_fact, dict) else None,
        "net_income_concept": (
            net_income_fact.get("concept") if isinstance(net_income_fact, dict) else None
        ),
        "shares_concept": shares_fact.get("concept") if isinstance(shares_fact, dict) else None,
        "confidence": confidence,
        "missing": missing,
    }
    try:
        payload["online_projection"] = fetch_online_projection(normalized)
    except Exception as exc:
        payload["online_projection_error"] = str(exc)
    return payload


def _within_one_percent(manual_value: Any, reported_value: Any) -> bool | None:
    manual = safe_float(manual_value)
    reported = safe_float(reported_value)
    if manual is None or reported is None:
        return None
    if manual == 0 and reported == 0:
        return True
    denominator = max(abs(manual), abs(reported))
    if denominator <= 0:
        return None
    return abs(manual - reported) / denominator <= 0.01


def _reported_actuals_match_manual(
    scenario: dict[str, Any],
    reported: dict[str, Any],
) -> bool:
    required = (
        _within_one_percent(
            scenario.get("latest_quarter_revenue"),
            reported.get("latest_quarter_revenue"),
        ),
        _within_one_percent(
            scenario.get("latest_quarter_net_income"),
            reported.get("latest_quarter_net_income"),
        ),
    )
    if any(value is not True for value in required):
        return False

    shares_match = _within_one_percent(
        scenario.get("shares_outstanding"),
        reported.get("shares_outstanding"),
    )
    return shares_match is not False


def refresh_reported_fundamentals(tickers: list[str]) -> dict[str, Any]:
    stored = load_reported_fundamentals()
    scenario_inputs = load_scenario_inputs()
    refreshed: list[dict[str, Any]] = []
    errors: list[dict[str, str]] = []
    auto_selected: list[dict[str, Any]] = []

    normalized_tickers = sorted(
        {
            normalize_ticker(ticker)
            for ticker in tickers
            if normalize_ticker(ticker)
        },
    )
    with ThreadPoolExecutor(max_workers=6) as executor:
        futures = {
            executor.submit(fetch_sec_reported_fundamentals, ticker): ticker
            for ticker in normalized_tickers
        }
        for future in as_completed(futures):
            ticker = futures[future]
            try:
                payload = future.result()
                stored[ticker] = payload
                refreshed.append(payload)
                scenario = scenario_inputs.get(ticker)
                if isinstance(scenario, dict) and _reported_actuals_match_manual(
                    scenario,
                    payload,
                ):
                    if scenario.get("actuals_source_preference") != "reported":
                        scenario["actuals_source_preference"] = "reported"
                        auto_selected.append(
                            {
                                "ticker": ticker,
                                "source": "reported",
                                "reason": "manual and pulled actuals within 1%",
                            },
                        )
            except Exception as exc:
                errors.append({"ticker": ticker, "error": str(exc)})

    save_reported_fundamentals(stored)
    if auto_selected:
        save_scenario_inputs(scenario_inputs)
    return {
        "refreshed": sorted(refreshed, key=lambda row: str(row.get("ticker") or "")),
        "auto_selected_actuals": auto_selected,
        "errors": errors,
        "fundamentals": stored,
    }


def _parse_nasdaq_calendar_date(value: Any) -> str | None:
    text = str(value or "").strip()
    if not text:
        return None
    for fmt in ("%a, %b %d, %Y", "%b %d, %Y", "%Y-%m-%d"):
        try:
            return datetime.strptime(text, fmt).date().isoformat()
        except ValueError:
            continue
    return None


def _nasdaq_earnings_for_date(day: datetime.date) -> list[dict[str, Any]]:
    response = requests.get(
        NASDAQ_EARNINGS_URL,
        params={"date": day.isoformat()},
        headers=NASDAQ_HEADERS,
        timeout=EARNINGS_REQUEST_SECONDS,
    )
    response.raise_for_status()
    payload = response.json()
    data = payload.get("data") if isinstance(payload, dict) else None
    if not isinstance(data, dict):
        return []

    rows = data.get("rows")
    if not isinstance(rows, list):
        return []

    as_of = _parse_nasdaq_calendar_date(data.get("asOf")) or day.isoformat()
    results: list[dict[str, Any]] = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        ticker = normalize_ticker(row.get("symbol", ""))
        if not ticker:
            continue
        results.append(
            {
                "ticker": ticker,
                "next_earnings_date": as_of,
                "time": row.get("time"),
                "source": "nasdaq-earnings-calendar",
                "source_url": f"{NASDAQ_EARNINGS_URL}?date={as_of}",
                "confidence": "scheduled",
                "fiscal_quarter_ending": row.get("fiscalQuarterEnding"),
                "eps_forecast": row.get("epsForecast"),
                "estimate_count": row.get("noOfEsts"),
                "last_year_report_date": row.get("lastYearRptDt"),
                "last_year_eps": row.get("lastYearEPS"),
                "company_name": row.get("name"),
                "fetched_at": datetime.now(timezone.utc).isoformat(),
            },
        )
    return results


def _estimate_next_earnings_date(ticker: str, reported: dict[str, Any]) -> dict[str, Any] | None:
    filed_date_text = reported.get("filed_date")
    if not filed_date_text:
        return None
    try:
        next_date = datetime.fromisoformat(str(filed_date_text)).date() + timedelta(days=91)
    except ValueError:
        return None

    today = datetime.now(timezone.utc).date()
    while next_date < today:
        next_date += timedelta(days=91)

    return {
        "ticker": ticker,
        "next_earnings_date": next_date.isoformat(),
        "time": None,
        "source": "sec-filing-cadence-estimate",
        "source_url": reported.get("source_url"),
        "confidence": "estimated",
        "fiscal_quarter_ending": None,
        "eps_forecast": None,
        "estimate_count": None,
        "last_year_report_date": None,
        "last_year_eps": None,
        "company_name": None,
        "basis_filed_date": filed_date_text,
        "basis_period_end": reported.get("period_end"),
        "fetched_at": datetime.now(timezone.utc).isoformat(),
    }


def refresh_earnings_calendar(tickers: list[str], days_ahead: int = 180) -> dict[str, Any]:
    requested = {normalize_ticker(ticker) for ticker in tickers if normalize_ticker(ticker)}
    stored = load_earnings_calendar()
    refreshed: list[dict[str, Any]] = []
    errors: list[dict[str, str]] = []
    if not requested:
        return {"refreshed": [], "errors": [], "calendar": stored}

    today = datetime.now(timezone.utc).date()
    days = max(1, min(int(days_ahead or 180), 365))
    dates = [today + timedelta(days=offset) for offset in range(days + 1)]
    found: dict[str, dict[str, Any]] = {}

    fetched_days: set[str] = set()
    first_error = ""
    executor = ThreadPoolExecutor(max_workers=8)
    futures = {executor.submit(_nasdaq_earnings_for_date, day): day for day in dates}
    try:
        for future in as_completed(futures, timeout=EARNINGS_REFRESH_SECONDS):
            day = futures[future]
            try:
                rows = future.result()
            except Exception as exc:
                first_error = first_error or f"{day.isoformat()}: {exc}"
                continue
            fetched_days.add(day.isoformat())
            for row in rows:
                ticker = row.get("ticker")
                if ticker in requested and (
                    ticker not in found
                    or row["next_earnings_date"] < found[ticker]["next_earnings_date"]
                ):
                    found[ticker] = row
    except FuturesTimeout:
        pass
    finally:
        # Don't wait for requests still hanging; they end on their own timeout.
        executor.shutdown(wait=False, cancel_futures=True)
    missed = len(dates) - len(fetched_days)
    if missed:
        detail = f" (first error {first_error})" if first_error else " in time"
        errors.append({"ticker": "*", "error": f"Nasdaq calendar: {missed} of {len(dates)} days not fetched{detail}; saved dates kept for them"})

    today_text = today.isoformat()
    reported_fundamentals = load_reported_fundamentals()
    for ticker in sorted(requested):
        payload = found.get(ticker)
        saved = stored.get(ticker) if isinstance(stored.get(ticker), dict) else None
        saved_date = str((saved or {}).get("next_earnings_date") or "")
        # A saved upcoming date on a day that wasn't fetched still stands
        # unless Nasdaq gave an earlier one.
        saved_unchecked = saved_date >= today_text and saved_date not in fetched_days
        if saved_unchecked and (payload is None or saved_date < payload["next_earnings_date"]):
            continue
        if payload is None:
            reported = reported_fundamentals.get(ticker)
            if isinstance(reported, dict):
                payload = _estimate_next_earnings_date(ticker, reported)
        if payload is None:
            errors.append({"ticker": ticker, "error": "No scheduled date or SEC estimate available"})
            continue
        stored[ticker] = payload
        refreshed.append(payload)

    save_earnings_calendar(stored)
    return {
        "refreshed": refreshed,
        "errors": errors,
        "days_missed": missed,
        "calendar": stored,
    }


# ---------------------------------------------------------------------------
# Trailing-twelve-month EPS history, for the earnings and P/E chart lines.

EPS_FACT_CANDIDATES = ("EarningsPerShareDiluted", "EarningsPerShareBasic")
_eps_history_cache: dict[str, tuple[float, dict[str, Any]]] = {}
EPS_HISTORY_TTL_SECONDS = 12 * 3600


def _parse_day(value: Any):
    try:
        return datetime.fromisoformat(str(value)).date()
    except ValueError:
        return None


def _split_events(facts: list[dict[str, Any]]) -> list[tuple[str, float]]:
    """Stock splits seen as a period re-reported at a round multiple.

    SEC facts keep each filing's own figure. After a split, later filings
    restate the comparative periods (NVDA's 10-for-1 turns $2.70 into $0.27),
    while older periods stay as first reported. Returns (filed date of the
    restating filing, ratio) pairs.
    """
    by_period: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for fact in facts:
        by_period.setdefault((fact["start"], fact["end"]), []).append(fact)
    # (older filing, restating filing, ratio) for each re-reported period.
    pairs: list[tuple[str, str, float]] = []
    for rows in by_period.values():
        rows.sort(key=lambda row: row["filed"])
        for older, newer in zip(rows, rows[1:]):
            if older["val"] == 0 or newer["val"] == 0 or (older["val"] > 0) != (newer["val"] > 0):
                continue
            ratio = older["val"] / newer["val"]
            if ratio < 1.8:
                continue
            rounded = round(ratio * 2) / 2  # 2, 3, 4, 10, 1.5-style ratios
            if abs(ratio - rounded) / rounded > 0.04:
                continue
            pairs.append((older["filed"], newer["filed"], rounded))
    # A split is restated by the next 10-Q and again by later filings' year-
    # ago comparatives. A pair whose older figure was filed before an
    # existing split's first restatement is that same split.
    events: list[list[Any]] = []  # [first restating filing, ratio]
    for older_filed, newer_filed, ratio in sorted(pairs, key=lambda pair: pair[1]):
        same = next((event for event in events if event[1] == ratio and older_filed < event[0]), None)
        if same is None:
            events.append([newer_filed, ratio])
    return sorted((filed, ratio) for filed, ratio in events)


def _known_date(quarter: dict[str, Any]) -> str:
    """When the quarter was reported. Before XBRL (about 2010) a quarter's
    first appearance can be a comparative a year later, so cap it at about
    45 days after the period ends."""
    end = _parse_day(quarter["end"])
    filed = _parse_day(quarter["filed"])
    if end is None or filed is None or (filed - end).days <= 120:
        return quarter["filed"]
    return (end + timedelta(days=45)).isoformat()


def build_ttm_eps_history(company_facts: dict[str, Any]) -> list[dict[str, Any]]:
    """EPS after each quarterly report.

    Each entry: period_end, filed (the first filing that reported the
    quarter, i.e. when the market knew it), quarter_eps (that quarter alone)
    and ttm_eps (the trailing four quarters, or None when a quarter is
    missing), adjusted to today's share basis. Fourth quarters are the fiscal year less the nine months
    before it (or less the three reported quarters).
    """
    facts: list[dict[str, Any]] = []
    for concept in EPS_FACT_CANDIDATES:
        for fact in _fact_units(company_facts, concept, "USD/shares"):
            value = safe_float(fact.get("val"))
            if value is None or str(fact.get("form") or "") not in {"10-Q", "10-K", "10-Q/A", "10-K/A"}:
                continue
            if not fact.get("start") or not fact.get("end") or not fact.get("filed"):
                continue
            duration = _duration_days(fact)
            if duration is None:
                continue
            facts.append({"start": str(fact["start"]), "end": str(fact["end"]), "filed": str(fact["filed"]), "val": value, "days": duration})
        if facts:
            break
    if not facts:
        return []

    splits = _split_events(facts)

    def adjusted(fact: dict[str, Any]) -> float:
        value = fact["val"]
        for filed, ratio in splits:
            if fact["filed"] < filed:
                value /= ratio
        return value

    # Latest (restated) figure per period, plus when it was first reported.
    periods: dict[tuple[str, str], dict[str, Any]] = {}
    for fact in facts:
        key = (fact["start"], fact["end"])
        current = periods.get(key)
        value = adjusted(fact)
        if current is None:
            periods[key] = {**fact, "val": value, "first_filed": fact["filed"]}
        else:
            if fact["filed"] >= current["filed"]:
                current.update({"val": value, "filed": fact["filed"]})
            current["first_filed"] = min(current["first_filed"], fact["filed"])

    quarters: dict[str, dict[str, Any]] = {}
    for period in periods.values():
        if 80 <= period["days"] <= 100:
            quarters[period["end"]] = {"end": period["end"], "start": period["start"], "eps": period["val"], "filed": period["first_filed"]}
    for period in periods.values():
        if not (350 <= period["days"] <= 380) or period["end"] in quarters:
            continue
        nine_months = next(
            (other for other in periods.values() if other["start"] == period["start"] and 260 <= other["days"] <= 285),
            None,
        )
        if nine_months is not None:
            q4 = period["val"] - nine_months["val"]
        else:
            inside = [q for q in quarters.values() if q["start"] >= period["start"] and q["end"] < period["end"]]
            if len(inside) != 3:
                continue
            q4 = period["val"] - sum(q["eps"] for q in inside)
        quarters[period["end"]] = {"end": period["end"], "start": period["start"], "eps": q4, "filed": period["first_filed"]}

    ordered = sorted(quarters.values(), key=lambda q: q["end"])
    history: list[dict[str, Any]] = []
    for index, quarter in enumerate(ordered):
        # Trailing four quarters, when the four before and including this one
        # are all there (no missing quarter in between).
        ttm_eps = None
        if index >= 3:
            window = ordered[index - 3:index + 1]
            first_end = _parse_day(window[0]["end"])
            last_end = _parse_day(window[-1]["end"])
            if first_end is not None and last_end is not None and 250 <= (last_end - first_end).days <= 300:
                ttm_eps = round(sum(q["eps"] for q in window), 4)
        history.append({
            "period_end": quarter["end"],
            "filed": _known_date(quarter),
            "quarter_eps": round(quarter["eps"], 4),
            "ttm_eps": ttm_eps,
        })
    return history


def get_ttm_eps_history(ticker: str) -> dict[str, Any]:
    normalized = normalize_ticker(ticker)
    if not normalized:
        raise ValueError("Ticker is required")
    cached = _eps_history_cache.get(normalized)
    now = datetime.now(timezone.utc).timestamp()
    if cached and now - cached[0] < EPS_HISTORY_TTL_SECONDS:
        return cached[1]
    cik = load_sec_ticker_map().get(normalized)
    if not cik:
        payload = {"ticker": normalized, "history": [], "source": None}
    else:
        company_facts = _sec_get_json(SEC_COMPANY_FACTS_URL.format(cik=cik))
        payload = {"ticker": normalized, "history": build_ttm_eps_history(company_facts), "source": "sec-companyfacts"}
    _eps_history_cache[normalized] = (now, payload)
    return payload
