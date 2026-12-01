"""News written by the scheduled task: stored, deduplicated, and suggestions answered."""

import unittest
from unittest import mock

from fastapi import HTTPException

from backend.routers import news


AMD = {
    "shares_outstanding": 1.6e9,
    "latest_quarter_revenue": float("nan"),
    "bear": {"rev_growth_rates": [10.0, 10.0, 10.0], "net_income_growth_rates": [12.0, 12.0, 12.0], "durable_growth_view": 6.0, "growth_weight_pct": 50.0},
    "base": {"rev_growth_rates": [20.0, 18.0, 16.0], "net_income_growth_rates": [25.0, 22.0, 20.0], "durable_growth_view": 10.0, "growth_weight_pct": 50.0},
    "bull": {"rev_growth_rates": [30.0, 28.0, 25.0], "net_income_growth_rates": [35.0, 30.0, 28.0], "durable_growth_view": 14.0, "growth_weight_pct": 50.0},
}


def fake_forecasts(raw_states, actuals_overrides=None):
    """Target = base year-1 net income growth x 10, scaled by shares (stand-in math)."""
    result = {}
    for ticker, raw in raw_states.items():
        shares = ((actuals_overrides or {}).get(ticker) or {}).get("shares_outstanding") or (raw or {}).get("shares_outstanding") or 1.6e9
        scale = 1.6e9 / shares
        result[ticker] = {"price": 100.0, "scenarios": {
            s: {"price_y3": (raw or AMD)[s]["net_income_growth_rates"][0] * 10 * scale, "cagr_y3": 0.1} for s in ("bear", "base", "bull")}}
    return result


def report(*urls, suggestion=None, summary="AMD summary"):
    items = [{"headline": f"Story {url}", "url": url, "impact": "watch"} for url in urls]
    return news.IngestRequest.model_validate({"tickers": {"amd": {"items": items, "summary": summary, "suggestion": suggestion}}})


class NewsTests(unittest.TestCase):
    def setUp(self):
        self.store = {}
        patches = [
            mock.patch.object(news, "PRICE_IMPORT_SECRET", "s3cret"),
            mock.patch.object(news, "load_json_file", side_effect=lambda path, default: self.store.get(path.name, default)),
            mock.patch.object(news, "save_json_file", side_effect=lambda path, data: self.store.__setitem__(path.name, data)),
            mock.patch.object(news, "held_tickers", return_value=["AMD", "NVDA"]),
            mock.patch.object(news, "load_scenario_inputs", return_value={"AMD": AMD}),
            mock.patch.object(news, "load_earnings_calendar", side_effect=lambda: self.calendar),
            mock.patch.object(news, "forecasts", side_effect=fake_forecasts),
            mock.patch.object(news, "_today", side_effect=lambda: self.today),
        ]
        self.calendar = {"AMD": {"next_earnings_date": "2027-02-03"}}
        self.today = "2026-12-01"
        for patch in patches:
            patch.start()
            self.addCleanup(patch.stop)

    def test_secret_is_required(self):
        with self.assertRaises(HTTPException) as caught:
            news.news_context(x_import_secret="wrong")
        self.assertEqual(caught.exception.status_code, 403)

    def test_items_are_stored_once_and_listed_as_covered(self):
        news.ingest_news(report("https://a", "https://b"), x_import_secret="s3cret")
        result = news.ingest_news(report("https://b", "https://c"), x_import_secret="s3cret")
        self.assertEqual(result["items_added"], 1)
        context = news.news_context(x_import_secret="s3cret")
        amd = next(h for h in context["holdings"] if h["ticker"] == "AMD")
        self.assertEqual(amd["covered_urls"], ["https://a", "https://b", "https://c"])
        self.assertEqual(amd["assumptions"]["base"]["rev_growth_rates"], [20.0, 18.0, 16.0])
        self.assertEqual(amd["next_earnings_date"], "2027-02-03")
        self.assertEqual(news.get_news()["tickers"]["AMD"]["summary"], "AMD summary")

    def test_new_suggestion_replaces_a_pending_one(self):
        cut = {"reason": "Guidance cut", "changes": {"base": {"rev_growth_rates": [15, 14, 13]}}}
        news.ingest_news(report("https://a", suggestion=cut), x_import_secret="s3cret")
        news.ingest_news(report("https://b", suggestion=cut), x_import_secret="s3cret")
        statuses = [s["status"] for s in self.store["news_feed.json"]["tickers"]["AMD"]["suggestions"]]
        self.assertEqual(statuses, ["superseded", "pending"])

    def test_accept_saves_only_the_suggested_fields(self):
        cut = {"reason": "Guidance cut", "changes": {"base": {"rev_growth_rates": [15, 14, 13]}, "bear": {"durable_growth_view": 4}}}
        news.ingest_news(report("https://a", suggestion=cut), x_import_secret="s3cret")
        suggestion = self.store["news_feed.json"]["tickers"]["AMD"]["suggestions"][-1]
        self.assertEqual(suggestion["before"]["base"]["rev_growth_rates"], [20.0, 18.0, 16.0])
        with mock.patch("backend.routers.portfolio.upsert_stock_scenario") as upsert:
            news.answer_suggestion("amd", suggestion["id"], news.SuggestionAction(action="accept"))
        saved = upsert.call_args.args[1]
        self.assertEqual(saved.base.rev_growth_rates, [15.0, 14.0, 13.0])
        self.assertEqual(saved.base.net_income_growth_rates, [25.0, 22.0, 20.0])
        self.assertEqual(saved.bear.durable_growth_view, 4.0)
        self.assertEqual(saved.bull.rev_growth_rates, [30.0, 28.0, 25.0])
        self.assertEqual(suggestion["status"], "accepted")
        with self.assertRaises(HTTPException) as caught:
            news.answer_suggestion("AMD", suggestion["id"], news.SuggestionAction(action="dismiss"))
        self.assertEqual(caught.exception.status_code, 409)

    def test_dismiss_changes_nothing(self):
        cut = {"reason": "Guidance cut", "changes": {"base": {"rev_growth_rates": [15, 14, 13]}}}
        news.ingest_news(report("https://a", suggestion=cut), x_import_secret="s3cret")
        suggestion = self.store["news_feed.json"]["tickers"]["AMD"]["suggestions"][-1]
        with mock.patch("backend.routers.portfolio.upsert_stock_scenario") as upsert:
            news.answer_suggestion("AMD", suggestion["id"], news.SuggestionAction(action="dismiss"))
        upsert.assert_not_called()
        self.assertEqual(suggestion["status"], "dismissed")

    def test_context_has_the_forecast_numbers(self):
        amd = next(h for h in news.news_context(x_import_secret="s3cret")["holdings"] if h["ticker"] == "AMD")
        self.assertEqual(amd["forecast"]["scenarios"]["base"]["price_y3"], 250.0)
        self.assertFalse(amd["actuals_from_filings"])

    def test_suggestion_records_its_effect_on_the_targets(self):
        raise_ni = {"reason": "Guidance raised", "changes": {"base": {"net_income_growth_rates": [30, 25, 22]}}}
        news.ingest_news(report("https://a", suggestion=raise_ni), x_import_secret="s3cret")
        impact = self.store["news_feed.json"]["tickers"]["AMD"]["suggestions"][-1]["impact"]["scenarios"]
        self.assertEqual((impact["base"]["price_y3_before"], impact["base"]["price_y3_after"]), (250.0, 300.0))
        self.assertAlmostEqual(impact["base"]["target_change_pct"], 20.0)
        self.assertAlmostEqual(impact["bull"]["target_change_pct"], 0.0)

    def test_share_count_suggestion_and_what_if(self):
        dilution = {"reason": "10% stock offering", "actuals": {"shares_outstanding": 1.76e9}}
        result = news.news_what_if(news.WhatIfRequest.model_validate({"tickers": {"AMD": dilution}}), x_import_secret="s3cret")
        self.assertAlmostEqual(result["tickers"]["AMD"]["scenarios"]["base"]["target_change_pct"], -9.0909, places=3)
        news.ingest_news(report("https://a", suggestion=dilution), x_import_secret="s3cret")
        suggestion = self.store["news_feed.json"]["tickers"]["AMD"]["suggestions"][-1]
        self.assertEqual(suggestion["actuals"], {"shares_outstanding": 1.76e9})
        self.assertEqual(suggestion["before"]["actuals"]["shares_outstanding"], 1.6e9)
        with mock.patch("backend.routers.portfolio.upsert_stock_scenario") as upsert:
            news.answer_suggestion("AMD", suggestion["id"], news.SuggestionAction(action="accept"))
        self.assertEqual(upsert.call_args.args[1].shares_outstanding, 1.76e9)

    def test_share_count_is_left_out_for_stocks_on_filed_numbers(self):
        reported = dict(AMD, actuals_source_preference="reported")
        dilution = {"reason": "10% stock offering", "actuals": {"shares_outstanding": 1.76e9}}
        with mock.patch.object(news, "load_scenario_inputs", return_value={"AMD": reported}):
            result = news.ingest_news(report("https://a", suggestion=dilution), x_import_secret="s3cret")
        self.assertEqual(result["suggestions_added"], 0)

    def test_earnings_review_is_asked_for_once_the_date_passes(self):
        news.ingest_news(report("https://a"), x_import_secret="s3cret")
        self.assertIsNone(self._amd_context()["earnings_review_due"])
        self.today, self.calendar = "2027-02-04", {"AMD": {"next_earnings_date": "2027-05-05"}}
        self.assertEqual(self._amd_context()["earnings_review_due"], "2027-02-03")
        news.ingest_news(report("https://b"), x_import_secret="s3cret")  # no review yet: still due
        self.assertEqual(self._amd_context()["earnings_review_due"], "2027-02-03")
        reviewed = news.IngestRequest.model_validate({"tickers": {"AMD": {"earnings_review": {"for_date": "2027-02-03", "verdict": "holds", "notes": "Q4 in line."}}}})
        news.ingest_news(reviewed, x_import_secret="s3cret")
        self.assertIsNone(self._amd_context()["earnings_review_due"])
        self.assertEqual(self.store["news_feed.json"]["tickers"]["AMD"]["known_earnings_date"], "2027-05-05")

    def _amd_context(self):
        return next(h for h in news.news_context(x_import_secret="s3cret")["holdings"] if h["ticker"] == "AMD")

    def test_news_for_stocks_no_longer_held_is_hidden(self):
        news.ingest_news(report("https://a"), x_import_secret="s3cret")
        with mock.patch.object(news, "held_tickers", return_value=["NVDA"]):
            self.assertEqual(news.get_news()["tickers"], {})


if __name__ == "__main__":
    unittest.main()
