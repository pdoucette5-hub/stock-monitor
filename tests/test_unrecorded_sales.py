"""Sales of shares the ledger never shows coming in are money from outside."""

import unittest

from backend.routers.transactions import _mark_unrecorded_sales


def trade(date, kind, shares, cash, account="Rollover"):
    return {"date": date, "type": kind, "shares": shares, "price_per_share": abs(cash) / shares, "account": account, "cash": cash}


class UnrecordedSalesTests(unittest.TestCase):
    def test_rolled_over_shares_sold(self):
        window = {"USD": [trade("2025-07-09", "sell", 63, 4931.0)]}
        _mark_unrecorded_sales({"USD": []}, window, "2025-01-01")
        self.assertEqual(window["USD"][0]["unrecorded_cash"], 4931.0)

    def test_only_shares_beyond_what_was_held(self):
        ledger = {"AAA": [{"date": "2024-05-01", "type": "buy", "shares": 4, "account": "Rollover"}]}
        window = {"AAA": [trade("2025-07-09", "buy", 2, -200.0), trade("2025-07-10", "sell", 10, 1000.0)]}
        _mark_unrecorded_sales(ledger, window, "2025-01-01")
        sale = window["AAA"][1]
        self.assertAlmostEqual(sale["unrecorded_cash"], 400.0)  # 4 of the 10 shares were never on record
        self.assertNotIn("unrecorded_cash", window["AAA"][0])

    def test_held_in_another_account_does_not_count(self):
        ledger = {"AAA": [{"date": "2024-05-01", "type": "buy", "shares": 10, "account": "Roth"}]}
        window = {"AAA": [trade("2025-07-10", "sell", 10, 1000.0, account="Rollover")]}
        _mark_unrecorded_sales(ledger, window, "2025-01-01")
        self.assertAlmostEqual(window["AAA"][0]["unrecorded_cash"], 1000.0)

    def test_normal_round_trip(self):
        window = {"AAA": [trade("2025-07-09", "buy", 10, -1000.0), trade("2025-07-10", "sell", 10, 1100.0)]}
        _mark_unrecorded_sales({"AAA": []}, window, "2025-01-01")
        self.assertTrue(all("unrecorded_cash" not in row for row in window["AAA"]))


if __name__ == "__main__":
    unittest.main()
