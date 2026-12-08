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

    def _quotes(self, **moves):
        """Quotes at 11 AM New York on 2026-12-01, each moved by the given percent."""
        stamp = int(news.datetime(2026, 12, 1, 11, 0, tzinfo=news.MARKET_TZ).timestamp())
        return {ticker: {"timestamp": stamp, "close": 100 * (1 + pct / 100), "previous_close": 100.0} for ticker, pct in moves.items()}

    def _movers(self, quotes, samples=None, now=None, baseline=None):
        now = now or news.datetime(2026, 12, 1, 11, 0, tzinfo=news.MARKET_TZ)
        fake_now = mock.Mock(wraps=news.datetime)
        fake_now.now = lambda tz=None: now.astimezone(tz) if tz else now
        with mock.patch.object(news, "stored_quotes", return_value=quotes), \
                mock.patch.object(news, "_market_today", return_value="2026-12-01"), \
                mock.patch.object(news, "datetime", fake_now), \
                mock.patch.object(news, "load_price_history_store", return_value={}), \
                mock.patch.object(news, "latest_session_prices", return_value=samples or {}), \
                mock.patch.object(news.move_watch, "baseline", return_value=baseline or {"beta": 2.0, "swing_pct": 2.0, "days": 126}):
            return news.news_movers(x_import_secret="s3cret")

    def _check_move(self, ticker, move_pct, unexplained_pct, at="2026-12-01T15:00:00+00:00"):
        body = news.IngestRequest.model_validate({"run": "moves", "tickers": {ticker: {"move_check": {"move_pct": move_pct, "unexplained_pct": unexplained_pct, "explanation": "Guidance raised."}}}})
        with mock.patch.object(news, "_market_today", return_value="2026-12-01"), mock.patch.object(news, "_now", return_value=at):
            news.ingest_news(body, x_import_secret="s3cret")

    def test_a_move_the_market_explains_is_not_a_mover(self):
        # Beta 2 and a normal swing of 2%: the day bar is 5% beyond 2x the Nasdaq.
        result = self._movers(self._quotes(AMD=7.0, NVDA=10.0, ONEQ=3.0, SPY=2.0))
        self.assertEqual([m["ticker"] for m in result["movers"]], [])
        result = self._movers(self._quotes(AMD=-6.0, NVDA=10.0, ONEQ=1.0, SPY=1.0))
        self.assertEqual([(m["ticker"], m["triggers"]) for m in result["movers"]], [("AMD", ["day"]), ("NVDA", ["day"])])
        amd = result["movers"][0]
        self.assertEqual((amd["expected_move_pct"], amd["unexplained_pct"], amd["day_bar_pct"]), (2.0, -8.0, 5.0))
        self.assertEqual(result["market_move_pct"], {"SPY": 1.0, "ONEQ": 1.0})

    def test_a_sudden_move_in_the_last_hour_is_a_mover(self):
        an_hour_ago = int(news.datetime(2026, 12, 1, 9, 55, tzinfo=news.MARKET_TZ).timestamp())
        samples = {"AMD": [{"timestamp": an_hour_ago, "close": 100.0}], "ONEQ": [{"timestamp": an_hour_ago, "close": 100.0}]}
        # Up 3% on the day (under the day bar) but all of it in the last hour, with the market flat.
        result = self._movers(self._quotes(AMD=3.0, ONEQ=0.0, SPY=0.0), samples=samples)
        self.assertEqual([(m["ticker"], m["triggers"]) for m in result["movers"]], [("AMD", ["hour"])])
        self.assertEqual(result["movers"][0]["hour"]["bar_pct"], 2.5)

    def test_a_checked_stock_comes_back_only_when_its_move_grows_a_full_bar(self):
        self._check_move("AMD", -6.0, -8.0)
        self.assertEqual(self._movers(self._quotes(AMD=-9.0, ONEQ=1.0, SPY=1.0))["movers"], [])
        again = self._movers(self._quotes(AMD=-11.5, ONEQ=1.0, SPY=1.0))["movers"]
        self.assertEqual([(m["ticker"], m["checked_earlier_today"]) for m in again], [("AMD", "Guidance raised.")])
        check = self.store["news_feed.json"]["tickers"]["AMD"]["move_checks"][-1]
        self.assertEqual((check["date"], check["unexplained_pct"]), ("2026-12-01", -8.0))

    def test_stored_quotes_pair_todays_last_sample_with_the_previous_close(self):
        history = {"AMD": [{"date": "2026-11-27", "close": 90.0}, {"date": "2026-11-30", "close": 100.0}, {"date": "2026-12-01", "close": 104.0}]}
        samples = {"AMD": [{"timestamp": 1, "close": 103.0}, {"timestamp": 2, "close": 105.0}], "NVDA": [{"timestamp": 2, "close": 5.0}]}
        quotes = news.stored_quotes(["AMD", "NVDA"], "2026-12-01", history, samples)
        self.assertEqual(quotes, {"AMD": {"timestamp": 2, "close": 105.0, "previous_close": 100.0}})

    def test_overnight_moves_use_extended_quotes_and_the_day_bar(self):
        night = news.datetime(2026, 12, 8, 1, 0, tzinfo=news.MARKET_TZ)
        extended = {
            "AMD": {"ticker": "AMD", "price": 112.0, "close": 100.0, "change_pct": 12.0, "close_at": "2026-12-07T16:00:00-05:00", "liquid": True, "traded_at": "2026-12-08T00:55:00-05:00"},
            "NVDA": {"ticker": "NVDA", "price": 104.0, "close": 100.0, "change_pct": 4.0, "close_at": "2026-12-07T16:00:00-05:00", "liquid": True, "traded_at": "2026-12-08T00:55:00-05:00"},
            # A few odd-lot trades on a wide spread are not a move.
            "VENU": {"ticker": "VENU", "price": 0.5, "close": 1.0, "change_pct": -50.0, "close_at": None, "liquid": False, "traded_at": "2026-12-08T00:55:00-05:00"},
            "ONEQ": {"ticker": "ONEQ", "price": 101.0, "close": 100.0, "change_pct": 1.0, "close_at": None, "liquid": True, "traded_at": "2026-12-08T00:50:00-05:00"},
        }
        with mock.patch("backend.extended_quotes.extended_quotes", return_value=extended):
            result = self._movers({}, now=night)
        self.assertEqual(result["session"], "overnight")
        # Beta 2: AMD's 12% is 10% beyond the Nasdaq (bar 5%); NVDA's 4% is 2%.
        self.assertEqual([(m["ticker"], m["unexplained_pct"], m["session"]) for m in result["movers"]], [("AMD", 10.0, "overnight")])
        body = news.IngestRequest.model_validate({"run": "moves", "tickers": {"AMD": {"move_check": {"move_pct": 12.0, "unexplained_pct": 10.0, "session": "overnight", "explanation": "Deal announced."}}}})
        with mock.patch.object(news, "_now", return_value="2026-12-08T06:00:00+00:00"):
            news.ingest_news(body, x_import_secret="s3cret")
        with mock.patch("backend.extended_quotes.extended_quotes", return_value=extended):
            self.assertEqual(self._movers({}, now=night.replace(hour=2))["movers"], [])

    def test_a_move_check_is_not_the_regular_run(self):
        self._check_move("AMD", 7.0, 6.0)
        self.assertNotIn("last_run_at", self.store["news_feed.json"])

    def test_no_movers_before_the_open_or_without_a_market_quote(self):
        early = int(news.datetime(2026, 12, 1, 9, 0, tzinfo=news.MARKET_TZ).timestamp())
        quotes = {t: {"timestamp": early, "close": 80.0, "previous_close": 100.0} for t in ("AMD", "ONEQ", "SPY")}
        self.assertEqual(self._movers(quotes)["movers"], [])
        self.assertEqual(self._movers(self._quotes(AMD=-20.0))["movers"], [])

    def test_news_for_stocks_no_longer_held_is_hidden(self):
        news.ingest_news(report("https://a"), x_import_secret="s3cret")
        with mock.patch.object(news, "held_tickers", return_value=["NVDA"]):
            self.assertEqual(news.get_news()["tickers"], {})

    def _ingest_at(self, at, tickers, run="full"):
        body = news.IngestRequest.model_validate({"run": run, "tickers": tickers})
        with mock.patch.object(news, "_now", return_value=at):
            return news.ingest_news(body, x_import_secret="s3cret")

    def _amd(self):
        return self.store["news_feed.json"]["tickers"]["AMD"]

    def test_noise_keeps_only_its_link(self):
        self._ingest_at("2026-12-01T15:00:00+00:00", {"AMD": {"items": [
            {"headline": "5 stocks to buy", "url": "https://noise", "impact": "noise"},
            {"headline": "New chip", "url": "https://watch", "impact": "watch"}]}})
        self.assertEqual([item["url"] for item in self._amd()["items"]], ["https://watch"])
        self.assertIn("https://noise", self._amd_context()["covered_urls"])
        self.assertNotIn("seen_urls", news.get_news()["tickers"]["AMD"])
        again = self._ingest_at("2026-12-02T15:00:00+00:00", {"AMD": {"items": [{"headline": "5 stocks to buy", "url": "https://noise", "impact": "watch"}]}})
        self.assertEqual(again["items_added"], 0)

    def test_watch_stories_are_archived_after_30_days(self):
        self._ingest_at("2026-11-01T15:00:00+00:00", {"AMD": {"items": [{"headline": "Old", "url": "https://old", "impact": "watch"}]}})
        self._ingest_at("2026-11-25T15:00:00+00:00", {"AMD": {"items": [{"headline": "New", "url": "https://new", "impact": "watch"}]}})
        with mock.patch.object(news, "datetime", mock.Mock(wraps=news.datetime, now=lambda tz=None: news.datetime(2026, 11, 26, 15, tzinfo=news.timezone.utc))):
            soon = self._amd_context()["aging_out"]
        self.assertEqual([item["url"] for item in soon], ["https://old"])
        self._ingest_at("2026-12-02T15:00:00+00:00", {})
        self.assertEqual([item["url"] for item in self._amd()["items"]], ["https://new"])
        self.assertEqual([item["url"] for item in self._amd()["archive"]], ["https://old"])
        self.assertIn("https://old", self._amd_context()["covered_urls"])

    def test_thesis_stays_until_its_suggestion_is_answered(self):
        cut = {"reason": "Guidance cut", "changes": {"base": {"net_income_growth_rates": [15, 14, 13]}}}
        self._ingest_at("2026-11-01T15:00:00+00:00", {"AMD": {"items": [{"headline": "Guidance cut", "url": "https://cut", "impact": "thesis"}], "suggestion": cut}})
        self._ingest_at("2026-12-20T15:00:00+00:00", {})
        self.assertEqual([item["url"] for item in self._amd()["items"]], ["https://cut"])  # still pending after 49 days
        suggestion = self._amd()["suggestions"][-1]
        with mock.patch.object(news, "_now", return_value="2026-12-21T15:00:00+00:00"):
            news.answer_suggestion("AMD", suggestion["id"], news.SuggestionAction(action="dismiss"))
        self.assertEqual(self._amd()["items"], [])
        self.assertEqual([item["url"] for item in self._amd()["archive"]], ["https://cut"])

    def test_thesis_without_a_suggestion_waits_for_the_earnings_review(self):
        self._ingest_at("2026-11-01T15:00:00+00:00", {"AMD": {"items": [{"headline": "Merger talks", "url": "https://deal", "impact": "thesis"}]}})
        self._ingest_at("2026-12-20T15:00:00+00:00", {})
        self.assertEqual(len(self._amd()["items"]), 1)
        self._ingest_at("2027-02-04T15:00:00+00:00", {"AMD": {"earnings_review": {"for_date": "2027-02-03", "verdict": "holds", "notes": "In line."}}})
        self.assertEqual(self._amd()["items"], [])

    def test_quarter_recap_archives_the_quarters_watch_stories(self):
        self._ingest_at("2027-01-20T15:00:00+00:00", {"AMD": {"items": [{"headline": "Launch", "url": "https://launch", "impact": "watch"}]}})
        review = {"for_date": "2027-02-03", "verdict": "holds", "notes": "In line.", "quarter": "Q4 2026", "quarter_recap": "A quiet quarter: one launch."}
        self._ingest_at("2027-02-04T15:00:00+00:00", {"AMD": {"earnings_review": review, "items": [{"headline": "Results", "url": "https://results", "impact": "watch"}]}})
        self.assertEqual([item["url"] for item in self._amd()["items"]], ["https://results"])
        self.assertEqual([item["url"] for item in self._amd()["archive"]], ["https://launch"])
        self.assertEqual(self._amd()["quarter_recaps"][-1]["quarter"], "Q4 2026")
        self.assertEqual(self._amd_context()["recent_quarter_recaps"][-1]["text"], "A quiet quarter: one launch.")

    def test_key_facts_replace_the_list_only_when_given(self):
        self._ingest_at("2026-12-01T15:00:00+00:00", {"AMD": {"key_facts": ["MI400 ships in 2027", " "]}})
        self._ingest_at("2026-12-02T15:00:00+00:00", {"AMD": {"summary": "Still on track."}})
        self.assertEqual(self._amd_context()["key_facts"], ["MI400 ships in 2027"])

    def test_archive_keeps_a_year(self):
        self._ingest_at("2025-11-01T15:00:00+00:00", {"AMD": {"items": [{"headline": "Old", "url": "https://old", "impact": "watch"}]}})
        self._ingest_at("2025-12-15T15:00:00+00:00", {})
        self.assertEqual(len(self._amd()["archive"]), 1)
        self._ingest_at("2026-11-02T15:00:00+00:00", {})
        self.assertEqual(self._amd()["archive"], [])
        self.assertIn("https://old", self._amd_context()["covered_urls"])


if __name__ == "__main__":
    unittest.main()
