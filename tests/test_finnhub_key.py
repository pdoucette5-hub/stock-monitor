"""The Finnhub key goes in a header, never the URL that error messages quote."""
import unittest
from unittest import mock

import requests

from backend import data_ingest
from backend.routers import prices


def forbidden(url, params=None, headers=None, timeout=None):
    request = requests.Request("GET", url, params=params, headers=headers).prepare()
    response = requests.Response()
    response.status_code = 403
    response.url = request.url
    response.request = request
    return response


class FinnhubKeyTests(unittest.TestCase):
    def test_quote_errors_do_not_carry_the_key(self):
        with mock.patch.object(prices, "INTRADAY_FINNHUB_API_KEY", "secret-key"), \
             mock.patch.object(prices.requests, "get", side_effect=forbidden) as get:
            with self.assertRaises(requests.HTTPError) as caught:
                prices._finnhub_quote("CWGIX")
        self.assertNotIn("secret-key", str(caught.exception))
        self.assertEqual(get.call_args.kwargs["headers"], {"X-Finnhub-Token": "secret-key"})

    def test_ingest_errors_do_not_carry_the_key(self):
        with mock.patch.object(data_ingest, "FINNHUB_API_KEY", "secret-key"), \
             mock.patch.object(data_ingest.requests, "get", side_effect=forbidden):
            with self.assertRaises(requests.HTTPError) as caught:
                data_ingest._finnhub_get("stock/candle", {"symbol": "CWGIX"})
        self.assertNotIn("secret-key", str(caught.exception))


if __name__ == "__main__":
    unittest.main()
