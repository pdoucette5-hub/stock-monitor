"""Index funds' history is filled from Nasdaq, never replacing stored closes."""

import unittest
from datetime import date, timedelta

from backend.benchmark_backfill import missing_benchmark_rows


def fake_fetch(calls):
    def fetch(ticker, start, end):
        calls.append((ticker, start, end))
        rows, day = [], start
        while day <= end:
            if day.weekday() < 5:
                rows.append({"ticker": ticker, "date": day.isoformat(), "close": 100.0, "source": "nasdaq-history-backfill"})
            day += timedelta(days=1)
        return rows
    return fetch


class BenchmarkBackfillTests(unittest.TestCase):
    today = date(2026, 11, 30)

    def full(self, ticker, first, last):
        rows, day = [], first
        while day <= last:
            rows.append({"date": day.isoformat(), "close": 1.0})
            day += timedelta(days=1)
        return rows

    def test_fills_recent_gap_and_older_history(self):
        calls = []
        store = {
            "SPY": self.full("SPY", date(2025, 5, 27), date(2026, 11, 27)),
            "ONEQ": self.full("ONEQ", date(2025, 5, 27), date(2026, 5, 22)),
        }
        rows = missing_benchmark_rows(store, self.today, fake_fetch(calls))
        spans = {(t, s.isoformat(), e.isoformat()) for t, s, e in calls}
        self.assertIn(("ONEQ", "2026-05-23", "2026-11-29"), spans)  # the missing months
        self.assertIn(("SPY", "2021-11-29", "2025-05-26"), spans)  # back to five years ago
        self.assertNotIn("SPY", {t for t, s, e in calls if s.isoformat() > "2026-01-01"})  # SPY is current
        stored = {(t, r["date"]) for t, rs in store.items() for r in rs}
        self.assertTrue(rows and all((r["ticker"], r["date"]) not in stored for r in rows))

    def test_nothing_to_do_when_complete(self):
        calls = []
        store = {t: self.full(t, date(2021, 11, 20), date(2026, 11, 27)) for t in ("SPY", "ONEQ")}
        self.assertEqual(missing_benchmark_rows(store, self.today, fake_fetch(calls)), [])
        self.assertEqual(calls, [])

    def test_empty_store_fetches_five_years(self):
        calls = []
        missing_benchmark_rows({}, self.today, fake_fetch(calls))
        self.assertEqual(len(calls), 2)
        self.assertTrue(all(s == date(2021, 11, 29) and e == date(2026, 11, 29) for _, s, e in calls))


if __name__ == "__main__":
    unittest.main()
