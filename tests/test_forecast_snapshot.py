"""The news agent's forecast numbers match the targets Holdings shows."""

import unittest
from unittest import mock

import pandas as pd

from backend import portfolio_service as ps
from backend.logic import merge_global_settings

STATE = {
    "latest_quarter_revenue": 7.4e9, "latest_quarter_net_income": 1.2e9, "shares_outstanding": 1.63e9,
    "bear": {"rev_growth_rates": [20, 18, 16], "net_income_growth_rates": [25, 22, 20], "durable_growth_view": 12, "growth_weight_pct": 60},
    "base": {"rev_growth_rates": [30, 26, 22], "net_income_growth_rates": [40, 34, 28], "durable_growth_view": 18, "growth_weight_pct": 60},
    "bull": {"rev_growth_rates": [40, 34, 28], "net_income_growth_rates": [55, 45, 35], "durable_growth_view": 25, "growth_weight_pct": 60},
}
MARKET = pd.DataFrame([{"ticker": "AMD", "price": 210.0, "cache_source": "live", "status": "OK"}])


class ForecastSnapshotTests(unittest.TestCase):
    def snapshot(self, **kwargs):
        with mock.patch.object(ps, "get_live_market_data", return_value=MARKET), \
             mock.patch.object(ps, "load_price_history_store", return_value={}), \
             mock.patch.object(ps, "latest_session_prices", return_value={}):
            return ps.forecast_snapshots({"AMD": STATE}, merge_global_settings({}), {}, **kwargs)["AMD"]

    def test_matches_the_holdings_row(self):
        settings = merge_global_settings({})
        state = ps.prepare_ticker_state(STATE, MARKET.iloc[0].to_dict())
        row = ps._build_summary_row("AMD", MARKET.iloc[0].to_dict(), state, settings, 10.0, [])
        snap = self.snapshot()
        for scenario in ("bear", "base", "bull"):
            self.assertAlmostEqual(snap["scenarios"][scenario]["price_y3"], row[f"{scenario}_price_y3"])
        base = snap["scenarios"]["base"]
        self.assertAlmostEqual(base["eps_y3"] * base["exit_pe"], base["price_y3"])
        self.assertAlmostEqual(base["eps_now"], 1.2e9 * 4 / 1.63e9)
        self.assertEqual(snap["price"], 210.0)

    def test_share_count_override_scales_the_target(self):
        plain = self.snapshot()["scenarios"]["base"]["price_y3"]
        diluted = self.snapshot(actuals_overrides={"AMD": {"shares_outstanding": 1.63e9 * 1.1}})["scenarios"]["base"]["price_y3"]
        self.assertLess(diluted, plain)


if __name__ == "__main__":
    unittest.main()
