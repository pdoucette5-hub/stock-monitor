"""Beta and normal swing from daily closes, and the bars they set."""

import unittest
from datetime import date, timedelta

from backend import move_watch


def closes(returns, start=100.0):
    rows, price, day = [], start, date(2026, 1, 1)
    rows.append({"date": day.isoformat(), "close": price})
    for r in returns:
        day += timedelta(days=1)
        price *= 1 + r
        rows.append({"date": day.isoformat(), "close": price})
    return rows


class MoveWatchTests(unittest.TestCase):
    def test_beta_and_swing_from_daily_closes(self):
        market = [0.01 * ((i % 5) - 2) for i in range(130)]
        noise = [0.02 if i % 2 else -0.02 for i in range(130)]
        stock = [2 * m + n for m, n in zip(market, noise)]
        base = move_watch.baseline(closes(stock), closes(market), "2027-01-01")
        self.assertAlmostEqual(base["beta"], 2.0, delta=0.05)
        self.assertAlmostEqual(base["swing_pct"], 2.0 * 1.4826, delta=0.1)
        self.assertEqual(base["days"], 126)

    def test_too_little_history_uses_defaults(self):
        base = move_watch.baseline(closes([0.01] * 10), closes([0.01] * 10), "2027-01-01")
        self.assertEqual((base["beta"], base["swing_pct"]), (move_watch.DEFAULT_BETA, move_watch.DEFAULT_SWING_PCT))

    def test_todays_close_is_not_part_of_the_baseline(self):
        market = closes([0.001] * 60)
        stock = closes([0.002] * 60)
        today = stock[-1]["date"]
        with_today = move_watch.baseline(stock, market, "2099-01-01")
        without = move_watch.baseline(stock, market, today)
        self.assertEqual(with_today["days"], 60)
        self.assertEqual(without["days"], 59)

    def test_bars_scale_with_the_normal_swing(self):
        self.assertEqual(move_watch.thresholds(1.0), {"day": 4.0, "hour": 2.5})
        self.assertEqual(move_watch.thresholds(5.0)["day"], 12.5)
        self.assertAlmostEqual(move_watch.thresholds(5.0)["hour"], 5.88, places=2)


if __name__ == "__main__":
    unittest.main()
