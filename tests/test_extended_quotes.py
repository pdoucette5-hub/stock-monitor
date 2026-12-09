"""Prices outside the regular session, from Nasdaq's quote data."""

import unittest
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


if __name__ == "__main__":
    unittest.main()
