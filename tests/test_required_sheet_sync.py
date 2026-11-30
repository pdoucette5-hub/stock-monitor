"""Required tickers missing from the price sheet's push get synced to the sheet."""

import unittest
from unittest import mock

from backend import sheets_service


class RequiredSheetSyncTests(unittest.TestCase):
    def setUp(self):
        sheets_service._LAST_REQUIRED_SYNC = 0.0

    def test_missing_required_ticker_syncs_once_an_hour(self):
        push = mock.Mock()
        self.assertTrue(sheets_service.sync_sheet_if_missing_required({"SPY", "AAPL"}, push=push, now=10_000))
        self.assertFalse(sheets_service.sync_sheet_if_missing_required({"SPY", "AAPL"}, push=push, now=10_600))
        self.assertTrue(sheets_service.sync_sheet_if_missing_required({"SPY", "AAPL"}, push=push, now=13_700))
        self.assertEqual(push.call_count, 2)

    def test_nothing_missing_does_nothing(self):
        push = mock.Mock()
        self.assertFalse(sheets_service.sync_sheet_if_missing_required({"spy", "ONEQ", "AAPL"}, push=push, now=10_000))
        push.assert_not_called()

    def test_failed_push_is_only_logged(self):
        push = mock.Mock(side_effect=RuntimeError("sheet down"))
        self.assertTrue(sheets_service.sync_sheet_if_missing_required({"SPY"}, push=push, now=10_000))


if __name__ == "__main__":
    unittest.main()
