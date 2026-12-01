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
    {"fiscalEnd": "Dec 2026", "consensusEPSForecast": 7.0, "noOfEstimates": 20},
    {"fiscalEnd": "Dec 2027", "consensusEPSForecast": 10.0, "noOfEstimates": 18},
    {"fiscalEnd": "Dec 2028", "consensusEPSForecast": 12.5, "noOfEstimates": 4},
    {"fiscalEnd": "Dec 2029", "consensusEPSForecast": 15.0, "noOfEstimates": 2},
]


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

    def test_a_one_off_quarter_counts_at_its_consensus(self):
        quarters = [quarter("PreviousQuarter", "Dec 2025", 1.0, 1.0), quarter("PreviousQuarter", "Mar 2026", 1.0, 4.0),
                    quarter("PreviousQuarter", "Jun 2026", 1.0, 1.2), quarter("PreviousQuarter", "Sep 2026", 1.0, 0.8)]
        quarters += [quarter("UpcomingQuarter", p, 1.2) for p in ("Dec 2026", "Mar 2027", "Jun 2027", "Sep 2027")]
        result = online_projection_from_nasdaq(quarters, YEARS)
        self.assertAlmostEqual(result["trailing_eps"], 4.0)
        self.assertAlmostEqual(result["earnings_growth"][0], 20.0)
        self.assertEqual(result["one_off_quarters"], ["Mar 2026: reported 4 vs consensus 1"])

    def test_growth_from_a_loss_or_near_zero_is_left_out(self):
        losses = [quarter("PreviousQuarter", p, -0.1, -0.1) for p in ("Dec 2025", "Mar 2026", "Jun 2026", "Sep 2026")]
        upcoming = [quarter("UpcomingQuarter", p, 0.2) for p in ("Dec 2026", "Mar 2027", "Jun 2027", "Sep 2027")]
        self.assertIsNone(online_projection_from_nasdaq(losses + upcoming, YEARS)["earnings_growth"][0])
        tiny = [quarter("PreviousQuarter", p, 0.01, 0.01) for p in ("Dec 2025", "Mar 2026", "Jun 2026", "Sep 2026")]
        self.assertIsNone(online_projection_from_nasdaq(tiny + upcoming, YEARS)["earnings_growth"][0])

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
