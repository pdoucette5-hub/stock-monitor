"""VENU: the official previous close from Nasdaq's quote corrects the stored close."""

import unittest
from datetime import date, datetime
from unittest import mock

from backend import venu_price_fallback as venu
from backend.price_store import previous_close_corrections


def quote_response(last, change, stamp, closed=None):
    payload = {"data": {"symbol": "VENU", "primaryData": {
        "lastSalePrice": last, "netChange": change, "lastTradeTimestamp": stamp,
    }}}
    if closed:
        payload["data"]["secondaryData"] = {
            "lastSalePrice": closed[0], "netChange": closed[1], "lastTradeTimestamp": closed[2],
        }
    response = mock.Mock()
    response.json.return_value = payload
    response.raise_for_status.return_value = None
    return response


class FakeDatetime(datetime):
    @classmethod
    def now(cls, tz=None):
        return datetime(2026, 11, 30, 13, 30, tzinfo=tz)


class VenuQuoteTests(unittest.TestCase):
    def fetch(self, last, change, stamp, closed=None):
        with mock.patch.object(venu.requests, "get", return_value=quote_response(last, change, stamp, closed)), \
             mock.patch.object(venu, "datetime", FakeDatetime):
            return venu.fetch_venu_latest_trade()

    def test_quote_gives_previous_close(self):
        quote = self.fetch("$1.265", "+0.185", "Nov 30, 2026 1:23 PM ET")
        self.assertEqual(quote["date"], "2026-11-30")
        self.assertAlmostEqual(quote["close"], 1.265)
        self.assertAlmostEqual(quote["previous_close"], 1.08)

    def test_falling_day(self):
        quote = self.fetch("$1.00", "-0.08", "Nov 30, 2026 10:05 AM ET")
        self.assertAlmostEqual(quote["previous_close"], 1.08)

    def test_after_hours_trade_is_not_the_day_price(self):
        self.assertIsNone(self.fetch("$1.04", "-0.04", "Nov 30, 2026 4:55 PM ET"))

    def test_after_close_uses_the_official_close_not_the_after_hours_change(self):
        # Nasdaq at 4:00 PM ET on Nov 30: after-hours $1.27 is -0.005 from today's
        # close; the official close $1.275 is +0.195 from Friday's $1.08.
        quote = self.fetch("$1.27", "-0.005", "Nov 30, 2026 4:00 PM ET",
                           closed=("$1.275", "+0.195", "Closed at Nov 30, 2026 4:00 PM ET"))
        self.assertAlmostEqual(quote["close"], 1.275)
        self.assertAlmostEqual(quote["previous_close"], 1.08)

    def test_half_day_close(self):
        quote = self.fetch("$1.04", "-0.04", "Nov 30, 2026 3:00 PM ET",
                           closed=("$1.08", "+0.02", "Closed at Nov 30, 2026 1:00 PM ET"))
        self.assertAlmostEqual(quote["close"], 1.08)
        self.assertAlmostEqual(quote["previous_close"], 1.06)

    def test_pre_market_gives_nothing(self):
        self.assertIsNone(self.fetch("$1.196", "+0.116", "Nov 30, 2026 9:00 AM ET",
                                     closed=("$1.08", "+0.02", "Closed at Nov 27, 2026 1:00 PM ET")))
        self.assertIsNone(self.fetch("$1.196", "+0.116", "Nov 30, 2026 9:00 AM ET"))

    def test_correction_replaces_wrong_stored_close(self):
        store = {"VENU": [{"date": "2026-11-25", "close": 1.06}, {"date": "2026-11-27", "close": 1.04}, {"date": "2026-11-30", "close": 1.265}]}
        rows = previous_close_corrections([{"ticker": "VENU", "date": "2026-11-30", "previous_close": 1.08}], store)
        self.assertEqual([(r["ticker"], r["date"], r["close"]) for r in rows], [("VENU", "2026-11-27", 1.08)])


class PreviousCloseCorrectionTests(unittest.TestCase):
    """Any ticker: the stored close before today's session follows the quote's."""

    def test_any_ticker_mid_day_close_is_fixed(self):
        # The overnight push failed, so Friday kept a mid-day price.
        store = {"MU": [{"date": "2026-11-26", "close": 640.0}, {"date": "2026-11-27", "close": 641.5}]}
        rows = previous_close_corrections([{"ticker": "MU", "date": "2026-11-30", "previous_close": 646.95}], store)
        self.assertEqual(rows, [{"ticker": "MU", "date": "2026-11-27", "close": 646.95, "source": "quote-previous-close"}])

    def test_matching_or_tiny_differences_are_left_alone(self):
        store = {"AAPL": [{"date": "2026-11-27", "close": 358.54}]}
        self.assertEqual(previous_close_corrections([{"ticker": "AAPL", "date": "2026-11-30", "previous_close": 358.54}], store), [])
        self.assertEqual(previous_close_corrections([{"ticker": "AAPL", "date": "2026-11-30", "previous_close": 358.6}], store), [])

    def test_does_not_overwrite_across_a_missing_weekday(self):
        # Friday after Thanksgiving: a holiday looks like a missing day, so
        # Wednesday's close is not touched.
        store = {"AAPL": [{"date": "2026-11-25", "close": 355.58}]}
        self.assertEqual(previous_close_corrections([{"ticker": "AAPL", "date": "2026-11-27", "previous_close": 360.0}], store), [])

    def test_monday_fixes_friday_across_the_weekend(self):
        store = {"SPY": [{"date": "2026-11-27", "close": 700.0}]}
        rows = previous_close_corrections([{"ticker": "SPY", "date": "2026-11-30", "previous_close": 728.32}], store)
        self.assertEqual(rows[0]["date"], "2026-11-27")

    def test_sampler_ignores_quotes_before_the_open(self):
        from zoneinfo import ZoneInfo
        from backend.routers import prices
        et = ZoneInfo("America/New_York")
        pre_open = int(datetime(2026, 11, 30, 8, 0, tzinfo=et).timestamp())
        in_session = int(datetime(2026, 11, 30, 11, 0, tzinfo=et).timestamp())
        store = {"MU": [{"date": "2026-11-27", "close": 600.0}], "AMD": [{"date": "2026-11-27", "close": 400.0}]}
        with mock.patch.object(prices, "datetime", FakeDatetime), \
             mock.patch.object(prices, "previous_close_corrections", side_effect=lambda quotes: previous_close_corrections(quotes, store)):
            rows = prices._previous_close_corrections([
                {"ticker": "MU", "timestamp": pre_open, "close": 700.0, "previous_close": 646.95},
                {"ticker": "AMD", "timestamp": in_session, "close": 435.0, "previous_close": 424.54},
            ])
        self.assertEqual([(r["ticker"], r["close"]) for r in rows], [("AMD", 424.54)])

if __name__ == "__main__":
    unittest.main()
