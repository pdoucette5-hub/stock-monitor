"""Online projection: analyst consensus EPS growth from Nasdaq."""

import unittest
from unittest import mock

from fastapi import HTTPException

from backend import fundamentals_service
from backend.fundamentals_service import online_projection_from_nasdaq
from backend.routers import fundamentals


def quarter(kind, period, consensus, earnings=0.0):
    return {"type": kind, "period": period, "consensus": consensus, "earnings": earnings}


YEARS = [
    {"fiscalEnd": "Dec 2026", "lowEPSForecast": 6.5, "consensusEPSForecast": 7.0, "highEPSForecast": 7.5, "noOfEstimates": 20},
    {"fiscalEnd": "Dec 2027", "lowEPSForecast": 8.0, "consensusEPSForecast": 10.0, "highEPSForecast": 13.0, "noOfEstimates": 18},
    {"fiscalEnd": "Dec 2028", "lowEPSForecast": 9.0, "consensusEPSForecast": 12.5, "highEPSForecast": 16.9, "noOfEstimates": 12},
    {"fiscalEnd": "Dec 2029", "lowEPSForecast": 10.0, "consensusEPSForecast": 15.0, "highEPSForecast": 20.0, "noOfEstimates": 2},
]


def steady_quarters(reported=1.0, upcoming=1.5):
    quarters = [quarter("PreviousQuarter", p, reported, reported) for p in ("Dec 2025", "Mar 2026", "Jun 2026", "Sep 2026")]
    return quarters + [quarter("UpcomingQuarter", p, upcoming) for p in ("Dec 2026", "Mar 2027", "Jun 2027", "Sep 2027")]


class OnlineProjectionTests(unittest.TestCase):
    def test_next_four_quarters_against_the_last_four_then_the_next_forecast_year(self):
        quarters = [quarter("PreviousQuarter", p, 1.0, 1.0) for p in ("Dec 2025", "Mar 2026", "Jun 2026", "Sep 2026")]
        quarters += [quarter("UpcomingQuarter", p, 1.5) for p in ("Dec 2026", "Mar 2027", "Jun 2027", "Sep 2027")]
        result = online_projection_from_nasdaq(quarters, YEARS)
        self.assertAlmostEqual(result["earnings_growth"][0], 50.0)
        self.assertAlmostEqual(result["earnings_growth"][1], 25.0)  # FY2028 vs FY2027, not the current year
        self.assertIsNone(result["earnings_growth"][2])
        self.assertEqual(result["periods"][1], "FY Dec 2028 vs FY Dec 2027")
        self.assertEqual(result["revenue_growth"], [None, None, None])

    def test_year_one_starts_from_the_latest_quarter_times_four(self):
        quarters = [quarter("PreviousQuarter", "Jun 2026", 0.8, 0.8), quarter("PreviousQuarter", "Sep 2026", 1.0, 1.0)]
        quarters += [quarter("UpcomingQuarter", p, 1.5) for p in ("Dec 2026", "Mar 2027", "Jun 2027", "Sep 2027")]
        result = online_projection_from_nasdaq(quarters, YEARS)
        self.assertEqual(result["run_rate_eps"], 4.0)
        self.assertAlmostEqual(result["earnings_growth"][0], 50.0)
        self.assertEqual(result["periods"][0], "Next 4 quarters vs latest quarter (Sep 2026) x 4")

    def test_a_surprise_analysts_did_not_follow_counts_at_its_consensus(self):
        # Reported 4.0 against 1.0 expected, and the next quarter is expected back at 1.1.
        quarters = [quarter("PreviousQuarter", "Sep 2026", 1.0, 4.0), quarter("UpcomingQuarter", "Dec 2026", 1.1)]
        quarters += [quarter("UpcomingQuarter", p, 1.2) for p in ("Mar 2027", "Jun 2027", "Sep 2027")]
        result = online_projection_from_nasdaq(quarters, YEARS)
        self.assertEqual(result["run_rate_eps"], 4.0)
        self.assertEqual(len(result["one_off_quarters"]), 1)

    def test_a_surprise_analysts_followed_is_real(self):
        # A newly profitable company: reported 0.35 against 0.10, next quarter expected at 0.31.
        quarters = [quarter("PreviousQuarter", "Dec 2025", 0.0, 0.0), quarter("PreviousQuarter", "Mar 2026", 0.0, 0.0),
                    quarter("PreviousQuarter", "Jun 2026", -0.26, -0.09), quarter("PreviousQuarter", "Sep 2026", 0.1, 0.35)]
        quarters += [quarter("UpcomingQuarter", p, eps) for p, eps in (("Dec 2026", 0.31), ("Mar 2027", 0.67), ("Jun 2027", 0.82), ("Sep 2027", 0.98))]
        result = online_projection_from_nasdaq(quarters, YEARS)
        self.assertEqual(result["one_off_quarters"], [])
        self.assertAlmostEqual(result["run_rate_eps"], 1.4)
        self.assertAlmostEqual(result["earnings_growth"][0], (2.78 / 1.4 - 1) * 100)

    def test_growth_from_a_loss_or_near_zero_is_left_out(self):
        losses = [quarter("PreviousQuarter", p, -0.1, -0.1) for p in ("Dec 2025", "Mar 2026", "Jun 2026", "Sep 2026")]
        upcoming = [quarter("UpcomingQuarter", p, 0.2) for p in ("Dec 2026", "Mar 2027", "Jun 2027", "Sep 2027")]
        loss = online_projection_from_nasdaq(losses + upcoming, YEARS)
        self.assertIsNone(loss["earnings_growth"][0])
        self.assertIn("was a loss", loss["scenarios"]["base"]["notes"][0])
        tiny = [quarter("PreviousQuarter", p, 0.01, 0.01) for p in ("Dec 2025", "Mar 2026", "Jun 2026", "Sep 2026")]
        self.assertIsNone(online_projection_from_nasdaq(tiny + upcoming, YEARS)["earnings_growth"][0])

    def test_bear_and_bull_follow_the_lowest_and_highest_estimates(self):
        result = online_projection_from_nasdaq(steady_quarters(), YEARS)
        bear, base, bull = (result["scenarios"][s] for s in ("bear", "base", "bull"))
        # Y1: the consensus 12 months ahead (6.0 vs 4.0) scaled by low/high vs consensus for FY2027.
        self.assertAlmostEqual(bear["earnings_growth"][0], 20.0)   # 6.0 * 0.8 = 4.8
        self.assertAlmostEqual(base["earnings_growth"][0], 50.0)
        self.assertAlmostEqual(bull["earnings_growth"][0], 95.0)   # 6.0 * 1.3 = 7.8
        # Y2: each path's own FY2028 level against its FY2027 level.
        self.assertAlmostEqual(bear["earnings_growth"][1], 12.5)
        self.assertAlmostEqual(bull["earnings_growth"][1], 30.0)
        self.assertEqual([bear["eps_levels"][1], base["eps_levels"][1], bull["eps_levels"][1]], [9.0, 12.5, 16.9])
        self.assertEqual(result["earnings_growth"], base["earnings_growth"])

    def test_the_range_needs_five_analysts_and_no_outliers(self):
        thin = [dict(YEARS[0]), dict(YEARS[1]), dict(YEARS[2], noOfEstimates=4)]
        bear = online_projection_from_nasdaq(steady_quarters(), thin)["scenarios"]["bear"]
        self.assertIsNotNone(bear["earnings_growth"][0])
        self.assertIsNone(bear["earnings_growth"][1])
        self.assertEqual(bear["notes"], ["FY Dec 2028: only 4 analysts"])
        outlier = [dict(YEARS[0]), dict(YEARS[1], lowEPSForecast=0.5), dict(YEARS[2])]
        result = online_projection_from_nasdaq(steady_quarters(), outlier)["scenarios"]
        self.assertEqual(result["bear"]["earnings_growth"], [None, None, None])
        self.assertIn("outlier", result["bear"]["notes"][0])
        self.assertIsNotNone(result["bull"]["earnings_growth"][0])

    def test_too_few_years_leaves_year_two_out(self):
        result = online_projection_from_nasdaq([], YEARS[:2])
        self.assertEqual(result["earnings_growth"], [None, None, None])


class RefreshTests(unittest.TestCase):
    def test_refresh_replaces_projections_and_keeps_sec_actuals(self):
        stored = {"AMD": {"latest_quarter_revenue": 9e9, "online_projection": {"source": "old"}},
                  "VENU": {"latest_quarter_revenue": 1e7, "online_projection": {"source": "old"}}}
        saved = {}

        def fetch(ticker):
            if ticker == "VENU":
                raise ValueError("Nasdaq has no analyst EPS consensus for VENU")
            return {"source": "nasdaq-consensus"}

        with mock.patch.object(fundamentals_service, "load_reported_fundamentals", return_value=stored), \
                mock.patch.object(fundamentals_service, "save_reported_fundamentals", side_effect=saved.update), \
                mock.patch.object(fundamentals_service, "fetch_online_projection", side_effect=fetch):
            result = fundamentals_service.refresh_online_projections(["amd", "VENU", "SOFI"])
        self.assertEqual(result["refreshed"], ["AMD", "SOFI"])
        self.assertIn("VENU", result["errors"])
        self.assertEqual(saved["AMD"], {"latest_quarter_revenue": 9e9, "online_projection": {"source": "nasdaq-consensus"}})
        self.assertNotIn("online_projection", saved["VENU"])
        self.assertEqual(saved["VENU"]["latest_quarter_revenue"], 1e7)
        self.assertEqual(saved["SOFI"]["ticker"], "SOFI")

    def test_endpoint_needs_the_secret(self):
        with mock.patch.object(fundamentals, "PRICE_IMPORT_SECRET", "s3cret"):
            with self.assertRaises(HTTPException) as caught:
                fundamentals.refresh_online_projections_endpoint(x_import_secret="wrong")
        self.assertEqual(caught.exception.status_code, 403)


if __name__ == "__main__":
    unittest.main()
