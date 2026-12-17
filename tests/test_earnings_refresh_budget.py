"""The earnings-calendar refresh stays inside its time budget when Nasdaq
hangs, and keeps saved dates for the days it couldn't fetch."""
import threading
import time
import unittest
from datetime import date, datetime, timedelta, timezone
from unittest import mock

from backend import fundamentals_service as fs

TODAY = datetime.now(timezone.utc).date()


def day(offset):
    return (TODAY + timedelta(days=offset)).isoformat()


class RefreshBudgetTests(unittest.TestCase):
    def run_refresh(self, fetch, stored, tickers=("AAA", "BBB", "CCC"), reported=None):
        saved = {}
        with mock.patch.object(fs, "EARNINGS_REFRESH_SECONDS", 0.5), \
             mock.patch.object(fs, "_nasdaq_earnings_for_date", side_effect=fetch), \
             mock.patch.object(fs, "load_earnings_calendar", return_value=dict(stored)), \
             mock.patch.object(fs, "load_reported_fundamentals", return_value=reported or {}), \
             mock.patch.object(fs, "save_earnings_calendar", side_effect=saved.update):
            started = time.monotonic()
            result = fs.refresh_earnings_calendar(list(tickers), days_ahead=20)
            elapsed = time.monotonic() - started
        return result, saved, elapsed

    def test_a_hanging_nasdaq_stops_at_the_budget_and_keeps_saved_dates(self):
        release = threading.Event()

        def fetch(when: date):
            # Days 0-9 answer (AAA reports on day 9); later days hang.
            if (when - TODAY).days < 10:
                return [{"ticker": "AAA", "next_earnings_date": day(9), "source": "nasdaq-earnings-calendar"}] if (when - TODAY).days == 9 else []
            release.wait(5)
            return []

        stored = {
            "AAA": {"ticker": "AAA", "next_earnings_date": day(30)},
            "BBB": {"ticker": "BBB", "next_earnings_date": day(15)},  # on an unfetched day
            "CCC": {"ticker": "CCC", "next_earnings_date": day(3)},  # on a fetched day, not listed
        }
        try:
            result, saved, elapsed = self.run_refresh(fetch, stored, reported={"CCC": {"filed_date": day(-30)}})
        finally:
            release.set()
        self.assertLess(elapsed, 2)
        self.assertEqual(result["days_missed"], 11)
        self.assertEqual(saved["AAA"]["next_earnings_date"], day(9))   # Nasdaq's earlier date wins
        self.assertEqual(saved["BBB"]["next_earnings_date"], day(15))  # kept: its day wasn't fetched
        self.assertEqual(saved["CCC"]["next_earnings_date"], day(61))  # checked and gone: SEC estimate
        self.assertEqual(len([e for e in result["errors"] if e["ticker"] == "*"]), 1)

    def test_a_full_fetch_replaces_dates_as_before(self):
        def fetch(when: date):
            return [{"ticker": "BBB", "next_earnings_date": when.isoformat()}] if (when - TODAY).days == 12 else []

        result, saved, _ = self.run_refresh(fetch, {"BBB": {"ticker": "BBB", "next_earnings_date": day(15)}}, tickers=("BBB",))
        self.assertEqual(result["days_missed"], 0)
        self.assertEqual(saved["BBB"]["next_earnings_date"], day(12))
        self.assertEqual(result["errors"], [])


if __name__ == "__main__":
    unittest.main()
