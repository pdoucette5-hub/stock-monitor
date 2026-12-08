"""Stale intraday samples must not be shown as today's."""
import unittest
from unittest import mock

from backend import intraday_store


class SessionTests(unittest.TestCase):
    def test_stale_ticker_gets_no_samples(self):
        # Timestamps are 11:00 New York time (inside the session); the date field picks the session.
        store = {
            "MU": [{"timestamp": 1792076400, "date": "2026-10-13", "close": 936.7}],
            "VENU": [{"timestamp": 1792076401, "date": "2026-10-13", "close": 1.2}, {"timestamp": 1792249200, "date": "2026-10-15", "close": 1.13}],
        }
        with mock.patch.object(intraday_store, "load_intraday_prices", return_value=store):
            result = intraday_store.latest_session_prices(["MU", "VENU", "NONE"])
        self.assertEqual(result["MU"], [])
        self.assertEqual([r["close"] for r in result["VENU"]], [1.13])
        self.assertEqual(result["NONE"], [])


    def test_pre_market_and_after_hours_samples_are_left_out(self):
        # 2026-10-20 New York time: 8:30, 9:30, 12:00, 16:00 and 17:00.
        store = {"VENU": [
            {"timestamp": 1792499400, "date": "2026-10-20", "close": 1.14},
            {"timestamp": 1792503000, "date": "2026-10-20", "close": 1.17},
            {"timestamp": 1792512000, "date": "2026-10-20", "close": 1.25},
            {"timestamp": 1792526400, "date": "2026-10-20", "close": 1.3},
            {"timestamp": 1792530000, "date": "2026-10-20", "close": 1.4},
        ]}
        with mock.patch.object(intraday_store, "load_intraday_prices", return_value=store):
            result = intraday_store.latest_session_prices(["VENU"])
        self.assertEqual([r["close"] for r in result["VENU"]], [1.17, 1.25, 1.3])


def ny(day, hour, minute=0):
    from datetime import datetime
    return int(datetime(2026, 12, day, hour, minute, tzinfo=intraday_store.MARKET_TZ).timestamp())


class TradingDayTests(unittest.TestCase):
    def test_overnight_belongs_to_the_next_trading_day(self):
        self.assertEqual(intraday_store.trading_date(ny(7, 21, 15)), "2026-12-08")  # Monday night
        self.assertEqual(intraday_store.trading_date(ny(8, 3, 45)), "2026-12-08")
        self.assertEqual(intraday_store.trading_date(ny(8, 19, 45)), "2026-12-08")  # after hours
        self.assertEqual(intraday_store.trading_date(ny(13, 21, 0)), "2026-12-14")  # Sunday night

    def test_the_whole_trading_day_with_extended_samples_marked(self):
        store = {
            "MU": [
                {"timestamp": ny(7, 12), "close": 90.0},
                {"timestamp": ny(7, 16), "close": 100.0},  # Monday's close
                {"timestamp": ny(7, 17), "close": 101.0, "session": "after_hours"},
                {"timestamp": ny(7, 22), "close": 102.0, "session": "overnight"},
                {"timestamp": ny(8, 7), "close": 103.0, "session": "pre_market"},
                {"timestamp": ny(8, 10), "close": 104.0},
            ],
            # VENU's Nasdaq trade after the close has no session: left out.
            "VENU": [{"timestamp": ny(7, 16), "close": 1.2}, {"timestamp": ny(7, 22), "close": 1.0}],
        }
        with mock.patch.object(intraday_store, "load_intraday_prices", return_value=store):
            result = intraday_store.trading_day_prices(["MU", "VENU"])
        self.assertEqual(result["trading_date"], "2026-12-08")
        self.assertEqual([(r["close"], r.get("session")) for r in result["series"]["MU"]], [(102.0, "overnight"), (103.0, "pre_market"), (104.0, None)])
        self.assertEqual(result["series"]["VENU"], [])
        self.assertEqual(result["previous_close"], {"MU": {"date": "2026-12-07", "close": 100.0}, "VENU": {"date": "2026-12-07", "close": 1.2}})
        # Current prices stay on the regular session.
        from datetime import datetime, timezone
        for row in store["MU"]:
            row["date"] = datetime.fromtimestamp(row["timestamp"], tz=timezone.utc).date().isoformat()
        with mock.patch.object(intraday_store, "load_intraday_prices", return_value=store):
            self.assertEqual([r["close"] for r in intraday_store.latest_session_prices(["MU"])["MU"]], [104.0])


if __name__ == "__main__":
    unittest.main()
