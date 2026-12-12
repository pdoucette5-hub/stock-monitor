"""Price-move push alerts: which moves alert, when, and to whom."""
import base64
import unittest
from datetime import datetime, timezone
from unittest import mock

from backend import push_alerts

# Wednesday 10 Dec 2026, 11:00 AM New York.
WEDNESDAY_11AM = datetime(2026, 12, 10, 16, 0, tzinfo=timezone.utc)


def quote(ticker, price, close, session="regular"):
    return {"ticker": ticker, "price": price, "reference_close": close, "session": session}


class FindAlertsTests(unittest.TestCase):
    def test_alerts_at_each_new_five_percent_step(self):
        alerts, log = push_alerts.find_alerts([quote("NVDA", 104.9, 100), quote("MU", 94.0, 100)], {}, WEDNESDAY_11AM)
        self.assertEqual([a["ticker"] for a in alerts], ["MU"])
        self.assertEqual(alerts[0]["pct"], -6.0)

        # Still down 6-9%: no repeat. Down 10%: the next step.
        alerts, log = push_alerts.find_alerts([quote("MU", 92.0, 100)], log, WEDNESDAY_11AM)
        self.assertEqual(alerts, [])
        alerts, log = push_alerts.find_alerts([quote("MU", 89.5, 100)], log, WEDNESDAY_11AM)
        self.assertEqual([a["pct"] for a in alerts], [-10.5])

        # Swinging back up past +5% is news too.
        alerts, _ = push_alerts.find_alerts([quote("MU", 105.5, 100)], log, WEDNESDAY_11AM)
        self.assertEqual([a["pct"] for a in alerts], [5.5])

    def test_a_new_close_starts_over(self):
        _, log = push_alerts.find_alerts([quote("MU", 106, 100)], {}, WEDNESDAY_11AM)
        alerts, _ = push_alerts.find_alerts([quote("MU", 112, 106, "after_hours")], log, WEDNESDAY_11AM)
        self.assertEqual(len(alerts), 1)

    def test_old_entries_are_dropped(self):
        old = {"MU|100.0000": {"up": 1, "at": "2026-11-01T00:00:00+00:00"}}
        _, log = push_alerts.find_alerts([], old, WEDNESDAY_11AM)
        self.assertEqual(log, {})


class SendingTests(unittest.TestCase):
    def test_sending_hours_are_weekdays_7am_to_8pm_new_york(self):
        self.assertTrue(push_alerts.sending_hours(WEDNESDAY_11AM))
        self.assertFalse(push_alerts.sending_hours(datetime(2026, 12, 10, 11, 30, tzinfo=timezone.utc)))  # 6:30 AM
        self.assertTrue(push_alerts.sending_hours(datetime(2026, 12, 10, 12, 0, tzinfo=timezone.utc)))  # 7:00 AM
        self.assertFalse(push_alerts.sending_hours(datetime(2026, 12, 11, 1, 0, tzinfo=timezone.utc)))  # 8:00 PM
        self.assertFalse(push_alerts.sending_hours(datetime(2026, 12, 12, 16, 0, tzinfo=timezone.utc)))  # Saturday

    def test_messages(self):
        [one] = push_alerts.notification_for([{**quote("NVDA", 124.1, 132.3, "after_hours"), "pct": -6.2}])
        self.assertEqual(one["title"], "NVDA down 6.2%")
        self.assertEqual(one["body"], "$124.10 after hours · today's close $132.30")
        self.assertEqual(one["url"], "/?ticker=NVDA")

        many = [{**quote(t, 90, 100), "pct": pct} for t, pct in [("A", -6), ("B", -9), ("C", -5.5), ("D", -7)]]
        [summary] = push_alerts.notification_for(many)
        self.assertEqual(summary["title"], "4 holdings moved 5%+")
        self.assertEqual(summary["body"], "B -9.0%, D -7.0%, A -6.0%, C -5.5%")

    def test_nothing_is_recorded_outside_sending_hours(self):
        with mock.patch.object(push_alerts, "load_subscriptions", return_value={"local": [{"endpoint": "https://x", "keys": {}}]}), \
             mock.patch.object(push_alerts, "save_json_file") as save, \
             mock.patch.object(push_alerts, "send_to") as send:
            result = push_alerts.check_and_send([quote("MU", 80, 100)], datetime(2026, 12, 10, 3, 0, tzinfo=timezone.utc))
        self.assertEqual(result["reason"], "outside sending hours")
        save.assert_not_called()
        send.assert_not_called()

    def test_only_full_users_receive_alerts(self):
        data = {"owner@example.com": [{"endpoint": "https://a"}], "limited@example.com": [{"endpoint": "https://b"}]}
        with mock.patch.object(push_alerts, "GOOGLE_AUTH_ENABLED", True), \
             mock.patch.object(push_alerts, "ALLOWED_USER_EMAILS", {"owner@example.com"}):
            self.assertEqual([s["endpoint"] for s in push_alerts._recipients(data)], ["https://a"])

    def test_alerts_are_sent_and_logged(self):
        subs = {"local": [{"endpoint": "https://push.example/1", "keys": {"p256dh": "k", "auth": "a"}}]}
        with mock.patch.object(push_alerts, "load_subscriptions", return_value=subs), \
             mock.patch.object(push_alerts, "load_json_file", return_value={}), \
             mock.patch.object(push_alerts, "save_json_file") as save, \
             mock.patch.object(push_alerts, "send_to", return_value={"sent": 1, "failed": 0}) as send:
            result = push_alerts.check_and_send([quote("MU", 94, 100), quote("NVDA", 101, 100)], WEDNESDAY_11AM)
        self.assertEqual(result["alerts"], ["MU -6.0%"])
        self.assertEqual(send.call_args.args[1]["title"], "MU down 6.0%")
        self.assertEqual(save.call_args.args[1]["MU|100.0000"]["down"], 1)


class KeyTests(unittest.TestCase):
    def test_the_signing_key_is_fixed_by_the_secret(self):
        with mock.patch.object(push_alerts, "PRICE_IMPORT_SECRET", "one"):
            first = push_alerts.public_key()
            self.assertEqual(first, push_alerts.public_key())
        with mock.patch.object(push_alerts, "PRICE_IMPORT_SECRET", "two"):
            self.assertNotEqual(first, push_alerts.public_key())
        raw = base64.urlsafe_b64decode(first + "=" * (-len(first) % 4))
        self.assertEqual((len(raw), raw[0]), (65, 4))  # an uncompressed P-256 point

    def test_bad_subscriptions_are_refused(self):
        with self.assertRaises(ValueError):
            push_alerts.add_subscription("x", {"endpoint": "http://insecure", "keys": {"p256dh": "a", "auth": "b"}})


if __name__ == "__main__":
    unittest.main()
