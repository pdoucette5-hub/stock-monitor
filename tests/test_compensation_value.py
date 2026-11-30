"""Matthew compensation: the account's value is its holdings plus cash."""

import unittest
from unittest import mock

from backend import performance_service as ps
from backend import price_store
from backend.routers import performance as pr

ACCOUNT = "Paul ROTH IRA"
DATES = ["2026-11-02", "2026-11-03", "2026-11-04", "2026-11-05", "2026-11-06"]


def buy(day, shares, price):
    return {"date": DATES[day], "type": "buy", "shares": shares, "price_per_share": price}


def sell(day, shares, price):
    return {"date": DATES[day], "type": "sell", "shares": shares, "price_per_share": price}


def dividend(day, amount):
    return {"date": DATES[day], "type": "dividend", "price_per_share": amount}


def compensation(trades, aaa_closes, spy_closes=None, dates=DATES, range_key="1m"):
    store = {
        "AAA": [{"date": d, "close": c} for d, c in zip(dates, aaa_closes)],
        "SPY": [{"date": d, "close": c} for d, c in zip(dates, spy_closes or [500.0] * len(dates))],
    }
    ledger = {"AAA": [dict(trade, account=ACCOUNT) for trade in trades]}
    with mock.patch.object(ps, "load_price_history_store", return_value=store), \
         mock.patch.object(pr, "get_price_points_for_ticker", side_effect=lambda t, range_key="1y": price_store._filter_rows_for_range(store.get(t, []), range_key)), \
         mock.patch.object(pr, "load_transactions", return_value=ledger), \
         mock.patch.object(pr, "build_management_snapshot", return_value={"positions": []}), \
         mock.patch.object(pr, "get_effective_tickers_config", return_value={}):
        return pr.get_compensation_tracker(range=range_key)


class CompensationValueTests(unittest.TestCase):
    def test_price_gain(self):
        result = compensation([buy(0, 10, 100)], [100, 102, 105, 108, 110])
        self.assertAlmostEqual(result["actual_gain"], 100)
        self.assertAlmostEqual(result["excess_gain"], 100)

    def test_reinvested_dividend_counted_once(self):
        result = compensation([buy(0, 10, 100), dividend(2, 50), buy(2, 0.5, 100)], [100] * 5)
        self.assertAlmostEqual(result["actual_terminal_value"], 1050)
        self.assertAlmostEqual(result["actual_gain"], 50)

    def test_dividend_held_as_cash(self):
        result = compensation([buy(0, 10, 100), dividend(2, 50)], [100] * 5)
        self.assertAlmostEqual(result["actual_gain"], 50)

    def test_sale_proceeds_held_as_cash_are_not_a_loss(self):
        result = compensation([buy(0, 10, 100), sell(2, 5, 100)], [100] * 5)
        self.assertAlmostEqual(result["actual_gain"], 0)
        self.assertAlmostEqual(result["end_cash"], 500)

    def test_everything_sold(self):
        result = compensation([buy(0, 10, 100), sell(4, 10, 110)], [100, 102, 105, 108, 110])
        self.assertAlmostEqual(result["actual_gain"], 100)

    def test_benchmark_bought_with_same_money(self):
        # SPY doubles while AAA is flat: Matthew trails by the same money's S&P gain.
        result = compensation([buy(0, 10, 100)], [100] * 5, [250, 300, 350, 400, 500])
        self.assertAlmostEqual(result["benchmark_gain"], 1000)
        self.assertAlmostEqual(result["excess_gain"], -1000)
        self.assertEqual(result["payout"], 0)


    def test_payout_does_not_depend_on_range(self):
        # Bought 90 days ago, with a dividend reinvested and a partial sale
        # before the last month; the payout is since inception either way.
        from datetime import date, timedelta
        dates = [(date(2026, 11, 6) - timedelta(days=n)).isoformat() for n in range(90, -1, -1)]
        aaa = [100 + n * 0.5 for n in range(len(dates))]
        spy = [500 + n for n in range(len(dates))]
        trades = [
            {"date": dates[0], "type": "buy", "shares": 10, "price_per_share": aaa[0]},
            {"date": dates[20], "type": "dividend", "price_per_share": 40},
            {"date": dates[20], "type": "buy", "shares": 40 / aaa[20], "price_per_share": aaa[20]},
            {"date": dates[40], "type": "sell", "shares": 3, "price_per_share": aaa[40]},
        ]
        payouts = {key: compensation(trades, aaa, spy, dates, key)["payout"] for key in ("1m", "3m", "1y", "5y")}
        self.assertTrue(payouts["5y"] > 0)
        for key, payout in payouts.items():
            self.assertAlmostEqual(payout, payouts["5y"], msg=key)


if __name__ == "__main__":
    unittest.main()
