"""The sampler outside the regular session: every stock's Nasdaq quote."""

import unittest
from datetime import datetime
from unittest import mock
from zoneinfo import ZoneInfo

from backend.routers import prices

ET = ZoneInfo("America/New_York")


def clock(hour, minute):
    class Fixed(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime(2026, 12, 8, hour, minute, tzinfo=ET).astimezone(tz)
    return Fixed


class SamplerTests(unittest.TestCase):
    def run_at(self, hour, minute, quotes):
        stored = {}
        finnhub_ts = int(datetime(2026, 12, 8, 16, 0, tzinfo=ET).timestamp())
        snapshot = {"shares_by_mode": {"MU": {"managed": 1}, "VENU": {"managed": 1}}}
        with mock.patch.object(prices, "PRICE_IMPORT_SECRET", "s"), \
             mock.patch.object(prices, "datetime", clock(hour, minute)), \
             mock.patch.object(prices, "build_management_snapshot", return_value=snapshot), \
             mock.patch.object(prices, "_finnhub_quote", side_effect=lambda t: {"ticker": t, "timestamp": finnhub_ts, "close": 100.0, "previous_close": 99.0}), \
             mock.patch("backend.venu_price_fallback.fetch_venu_latest_trade", return_value={"fetched_at": "2026-12-08T16:00:00-05:00", "close": 1.2, "previous_close": 1.1}), \
             mock.patch("backend.extended_quotes.extended_quotes", return_value=quotes), \
             mock.patch.object(prices, "add_intraday_samples", side_effect=lambda samples: stored.setdefault("samples", samples) and {"sample_count": len(samples)}), \
             mock.patch.object(prices, "previous_close_corrections", return_value=[]) as corrections, \
             mock.patch.object(prices, "invalidate_response_cache"):
            result = prices.sample_intraday_prices(x_import_secret="s")
        return result, stored["samples"], corrections

    def test_after_hours_samples_every_quote_and_leaves_them_out_of_close_fixes(self):
        quotes = {
            "MU": {"price": 101.5, "liquid": True, "session": "after_hours", "traded_at": "2026-12-08T17:00:00-05:00"},
            # Thin and not traded for a while: still its latest price.
            "VENU": {"price": 1.0, "liquid": False, "session": "after_hours", "traded_at": "2026-12-08T16:20:00-05:00"},
        }
        result, samples, corrections = self.run_at(17, 0, quotes)
        self.assertEqual(result["session"], "after_hours")
        self.assertEqual(sorted((s["ticker"], s["close"], s.get("session")) for s in samples), [("MU", 101.5, "after_hours"), ("VENU", 1.0, "after_hours")])
        self.assertTrue(all(quote.get("previous_close") is not None for call in corrections.call_args_list for quote in call.args[0]))

    def test_right_after_the_close_takes_the_official_close_too(self):
        traded = "2026-12-08T16:10:00-05:00"
        _, samples, _ = self.run_at(16, 15, {"MU": {"price": 101.0, "liquid": True, "session": "after_hours", "traded_at": traded}})
        self.assertEqual(sorted((s["ticker"], s.get("session") or "") for s in samples), [("MU", ""), ("MU", "after_hours"), ("ONEQ", ""), ("SPY", ""), ("VENU", "")])


class VenuSourceTests(unittest.TestCase):
    """During the session VENU's price comes from Finnhub, with Nasdaq only as
    a backup (Nasdaq often hangs for requests from Cloud Run)."""

    def sample(self, finnhub):
        stored = {}
        snapshot = {"shares_by_mode": {"VENU": {"managed": 1}}}
        with mock.patch.object(prices, "PRICE_IMPORT_SECRET", "s"), \
             mock.patch.object(prices, "datetime", clock(11, 0)), \
             mock.patch.object(prices, "build_management_snapshot", return_value=snapshot), \
             mock.patch.object(prices, "_finnhub_quote", side_effect=finnhub), \
             mock.patch("backend.venu_price_fallback.fetch_venu_latest_trade", return_value={"fetched_at": "2026-12-08T11:00:00-05:00", "close": 1.2, "previous_close": 1.1}) as nasdaq, \
             mock.patch.object(prices, "add_intraday_samples", side_effect=lambda samples: stored.setdefault("samples", samples) and {"sample_count": len(samples)}), \
             mock.patch.object(prices, "previous_close_corrections", return_value=[]), \
             mock.patch.object(prices, "invalidate_response_cache"), \
             mock.patch("backend.push_alerts.check_and_send", return_value={}):
            prices.sample_intraday_prices(x_import_secret="s")
        venu = next(s for s in stored["samples"] if s["ticker"] == "VENU")
        return venu["close"], nasdaq.called

    def test_finnhub_price_is_used_without_asking_nasdaq(self):
        quote = lambda t: {"ticker": t, "timestamp": 1, "close": 0.86 if t == "VENU" else 100.0, "previous_close": 0.84}
        self.assertEqual(self.sample(quote), (0.86, False))

    def test_nasdaq_is_the_backup_when_finnhub_fails(self):
        def quote(t):
            if t == "VENU":
                raise ValueError("403")
            return {"ticker": t, "timestamp": 1, "close": 100.0, "previous_close": 99.0}
        self.assertEqual(self.sample(quote), (1.2, True))


if __name__ == "__main__":
    unittest.main()
