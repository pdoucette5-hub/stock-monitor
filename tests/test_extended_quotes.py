"""Prices outside the regular session, from Nasdaq's quote data."""

import unittest
from unittest import mock
from datetime import datetime

from backend import extended_quotes as eq


def at(day, hour, minute=0):
    return datetime(2026, 12, day, hour, minute, tzinfo=eq.MARKET_TZ)


def quote(price, stamp, close=None, close_stamp=None, net_change="0", bid="", ask=""):
    data = {"symbol": "AMD", "primaryData": {"lastSalePrice": f"${price}", "lastTradeTimestamp": stamp, "netChange": net_change, "isRealTime": True, "bidPrice": bid and f"${bid}", "askPrice": ask and f"${ask}"}}
    if close is not None:
        data["secondaryData"] = {"lastSalePrice": f"${close}", "lastTradeTimestamp": f"Closed at {close_stamp}"}
    return data


class SessionTests(unittest.TestCase):
    def test_sessions_through_a_week(self):
        # Mon Dec 7 2026 ... Sun Dec 13.
        self.assertEqual(eq.session_at(at(7, 3, 59)), "overnight")  # Sunday night's session
        self.assertEqual(eq.session_at(at(7, 4)), "pre_market")
        self.assertEqual(eq.session_at(at(7, 9, 30)), "regular")
        self.assertEqual(eq.session_at(at(7, 16)), "after_hours")
        self.assertEqual(eq.session_at(at(7, 20, 30)), "closed")  # nightly pause
        self.assertEqual(eq.session_at(at(7, 21)), "overnight")
        self.assertEqual(eq.session_at(at(11, 21)), "closed")  # Friday night
        self.assertEqual(eq.session_at(at(12, 2)), "closed")  # Saturday
        self.assertEqual(eq.session_at(at(13, 21)), "overnight")  # Sunday night


class ParseTests(unittest.TestCase):
    def test_overnight_trade_against_the_official_close(self):
        parsed = eq.parse_quote("AMD", quote("231.00", "Dec 8, 2026 1:15 AM ET", "220.00", "Dec 7, 2026 4:00 PM ET"))
        self.assertEqual((parsed["session"], parsed["label"], parsed["close"]), ("overnight", "Overnight", 220.0))
        self.assertEqual(parsed["change_pct"], 5.0)

    def test_close_from_the_change_when_there_is_no_closed_line(self):
        parsed = eq.parse_quote("AMD", quote("105.00", "Dec 8, 2026 7:00 AM ET", net_change="+5.00"))
        self.assertEqual((parsed["session"], parsed["close"], parsed["change_pct"]), ("pre_market", 100.0, 5.0))

    def test_regular_session_or_stale_trades_are_not_extended(self):
        self.assertIsNone(eq.parse_quote("AMD", quote("100", "Dec 8, 2026 10:00 AM ET", net_change="1")))
        # Last trade was after hours yesterday, before today's close: nothing since.
        self.assertIsNone(eq.parse_quote("AMD", quote("100", "Dec 7, 2026 5:00 PM ET", "101", "Dec 8, 2026 4:00 PM ET")))

    def test_a_tight_quote_prices_at_the_midpoint(self):
        # The last trade was a stray print far from the market.
        parsed = eq.parse_quote("AMD", quote("684.26", "Dec 8, 2026 4:45 PM ET", "650.00", "Dec 8, 2026 4:00 PM ET", bid="657.00", ask="658.00"))
        self.assertEqual((parsed["price"], parsed["last_trade"], parsed["liquid"]), (658.0, 684.26, True))
        self.assertEqual(parsed["change_pct"], 1.23)

    def test_a_wide_spread_keeps_the_last_trade_inside_the_quote(self):
        # VENU, Dec 8: the midpoint would be 12% above any trade.
        parsed = eq.parse_quote("VENU", quote("1.10", "Dec 8, 2026 4:45 PM ET", "1.10", "Dec 8, 2026 4:00 PM ET", bid="0.962", ask="1.50"))
        self.assertEqual((parsed["price"], parsed["liquid"], parsed["change_pct"]), (1.1, False, 0.0))

    def test_no_quote_uses_the_last_trade(self):
        parsed = eq.parse_quote("AMD", quote("1.10", "Dec 8, 2026 4:45 PM ET", "1.16", "Dec 8, 2026 4:00 PM ET"))
        self.assertEqual((parsed["price"], parsed["liquid"], parsed["spread_pct"]), (1.1, False, None))


def cnbc(last, last_time, ext_last=None, ext_time=None, volume="0", ext_type="POST_MKT"):
    quote = {"symbol": "MU", "code": 0, "last": last, "last_time": last_time}
    if ext_last is not None:
        quote["ExtendedMktQuote"] = {"type": ext_type, "last": ext_last, "last_time": ext_time, "volume": volume}
    return quote


class CnbcQuoteTests(unittest.TestCase):
    def test_after_hours_trade_against_todays_close(self):
        parsed = eq.parse_cnbc_quote("MU", cnbc("859.81", "2026-12-17T16:00:00.000-0500", "806.70", "2026-12-17T17:40:56.680-0500", "8,298,706"))
        self.assertEqual((parsed["price"], parsed["close"], parsed["change_pct"], parsed["session"], parsed["liquid"]), (806.70, 859.81, -6.18, "after_hours", True))
        self.assertIsNone(parsed["spread_pct"])

    def test_thin_trading_is_not_liquid(self):
        parsed = eq.parse_cnbc_quote("VENU", cnbc("0.85", "2026-12-17T16:00:00.000-0500", "0.90", "2026-12-17T17:13:45.781-0500", "2,634"))
        self.assertFalse(parsed["liquid"])

    def test_a_trade_from_before_the_close_is_not_after_hours(self):
        # This morning's pre-market trade, read after today's close.
        self.assertIsNone(eq.parse_cnbc_quote("VENU", cnbc("0.851", "2026-12-17T16:00:00.292-0500", "0.90", "2026-12-17T07:13:45.781-0500", ext_type="PRE_MKT")))

    def test_pre_market_against_the_last_close(self):
        parsed = eq.parse_cnbc_quote("MU", cnbc("859.81", "2026-12-17T16:00:00.000-0500", "870.00", "2026-12-18T08:05:00.000-0500", "500,000", ext_type="PRE_MKT"))
        self.assertEqual((parsed["session"], parsed["change_pct"]), ("pre_market", 1.19))

    def test_no_extended_trade(self):
        self.assertIsNone(eq.parse_cnbc_quote("MU", cnbc("859.81", "2026-12-17T16:00:00.000-0500")))


class SourceOrderTests(unittest.TestCase):
    def setUp(self):
        eq._cache.clear()

    def test_cnbc_first_and_nasdaq_only_for_tickers_cnbc_did_not_return(self):
        mu = {"ticker": "MU", "price": 806.7}
        with mock.patch.object(eq, "_cnbc_batch", return_value={"MU": mu, "VENU": None}) as cnbc_batch, \
             mock.patch.object(eq, "_fetch", return_value={"ticker": "XYZ", "price": 5.0}) as nasdaq:
            result = eq.extended_quotes(["MU", "VENU", "XYZ"])
        self.assertEqual(sorted(result), ["MU", "XYZ"])
        cnbc_batch.assert_called_once()
        nasdaq.assert_called_once_with("XYZ")

    def test_nasdaq_for_everything_when_cnbc_fails(self):
        with mock.patch.object(eq, "_cnbc_batch", side_effect=RuntimeError("down")), \
             mock.patch.object(eq, "_fetch", side_effect=lambda t: {"ticker": t, "price": 1.0}) as nasdaq:
            result = eq.extended_quotes(["MU", "VENU"])
        self.assertEqual(sorted(result), ["MU", "VENU"])
        self.assertEqual(nasdaq.call_count, 2)


if __name__ == "__main__":
    unittest.main()
