import smtplib
import unittest
from unittest import mock

import requests

import db
import state
import twitch
from notifiers import EmailNotifier
from tests.base import DbTestCase

try:
    import main
except ImportError:
    main = None

CAMPAIGN = {
    "game": "Rust", "game_id": "1", "campaign_id": "c1", "name": "Campaign", "game_box_art_url": "",
    "start_at": "2026-01-01T00:00:00Z", "ends_at": "2027-01-01T00:00:00Z", "drops": [],
}


def response(status=200, body=None, headers=None):
    result = mock.Mock(status_code=status, headers=headers or {})
    result.json.side_effect = body if isinstance(body, Exception) else None
    result.json.return_value = body
    result.raise_for_status.side_effect = requests.HTTPError("boom") if status >= 400 else None
    return result


class FetchTest(unittest.TestCase):
    def fetch(self, *responses, client=None):
        with mock.patch("twitch.requests.get", side_effect=responses) as get, mock.patch("twitch.time.sleep"):
            return (client or twitch.TwitchClient()).get_active_drops(), get

    def test_empty_list_is_a_success(self):
        self.assertEqual(self.fetch(response(body={"games": []}))[0], [])

    def test_failures_raise(self):
        cases = [response(429), response(500), response(body=ValueError()), response(body=[]), response(body={})]
        for case in cases:
            with self.assertRaises(twitch.FetchError):
                self.fetch(case)
        with self.assertRaises(twitch.FetchError):
            self.fetch(*[requests.ConnectionError()] * twitch.MAX_NETWORK_RETRIES)

    def test_retry_after(self):
        for header, expected in [("240", 240), ("Wed, 21 Oct 2026 07:28:00 GMT", 0), ("-5", 0)]:
            with self.assertRaises(twitch.FetchError) as caught:
                self.fetch(response(429, headers={"Retry-After": header}))
            self.assertEqual(caught.exception.retry_after, expected)

    def test_not_modified_reuses_data_and_bad_response_keeps_etag(self):
        client = twitch.TwitchClient()
        self.fetch(response(body={"games": []}, headers={"ETag": "good"}), client=client)
        with self.assertRaises(twitch.FetchError):
            self.fetch(response(body=ValueError(), headers={"ETag": "bad"}), client=client)
        result, get = self.fetch(response(304), client=client)
        self.assertEqual(result, [])
        self.assertEqual(get.call_args.kwargs["headers"]["If-None-Match"], "good")


class EmailTest(unittest.TestCase):
    def test_send_failure_raises(self):
        notifier = EmailNotifier({
            "smtp_host": "h", "smtp_port": 1, "smtp_user": "u", "smtp_password": "p",
            "from_address": "a@example.com", "to_addresses": ["b@example.com"],
        })
        with mock.patch("smtplib.SMTP", side_effect=smtplib.SMTPException("down")):
            with self.assertRaises(smtplib.SMTPException):
                notifier.send([CAMPAIGN])


@unittest.skipIf(main is None, "web dependencies not installed")
class CycleTest(DbTestCase):
    def setUp(self):
        super().setUp()
        state.update(last_error=None, last_notification_at=None, last_success_at=None, last_all_active_count=None)
        self.client = mock.Mock()
        self.client.get_active_drops.return_value = [CAMPAIGN]
        self.seen = set()

    def run_cycle(self, *notifiers, test_mode=False):
        return main.run_cycle(self.client, ["Rust"], list(notifiers), self.seen, test_mode)

    def notifier(self, error=None):
        return mock.Mock(send=mock.Mock(side_effect=error))

    def test_delivered_once(self):
        notifier = self.notifier()
        self.run_cycle(notifier)
        self.run_cycle(notifier)
        self.assertEqual(notifier.send.call_count, 1)
        self.assertEqual(db.load_seen_ids(), {"c1"})
        self.assertIsNotNone(state.get()["last_notification_at"])

    def test_failed_delivery_is_retried(self):
        notifier = self.notifier(error=[OSError("down"), None])
        self.run_cycle(notifier)
        self.assertEqual((db.load_seen_ids(), self.seen), (set(), set()))
        self.assertIn("down", state.get()["last_error"])
        self.assertIsNone(state.get()["last_notification_at"])
        self.run_cycle(notifier)
        self.assertEqual(db.load_seen_ids(), {"c1"})
        self.assertIsNone(state.get()["last_error"])

    def test_without_notifier_nothing_is_marked_seen(self):
        self.run_cycle()
        self.assertEqual(db.load_seen_ids(), set())
        notifier = self.notifier()
        self.run_cycle(notifier)
        notifier.send.assert_called_once()

    def test_one_working_notifier_is_enough(self):
        self.run_cycle(self.notifier(error=OSError("down")), self.notifier())
        self.assertEqual(db.load_seen_ids(), {"c1"})
        self.assertIn("down", state.get()["last_error"])

    def test_failed_fetch_keeps_counts_and_shows_error(self):
        self.run_cycle(self.notifier())
        success = state.get()["last_success_at"]
        self.client.get_active_drops.side_effect = twitch.FetchError("rate limit", 240)
        self.assertEqual(self.run_cycle(self.notifier()), 240)
        status = state.get()
        self.assertIn("rate limit", status["last_error"])
        self.assertEqual(status["last_all_active_count"], 1)
        self.assertEqual(status["last_success_at"], success)

    def test_test_mode_saves_nothing(self):
        self.run_cycle(self.notifier(), test_mode=True)
        self.assertEqual((db.load_seen_ids(), self.seen, db.query_drop_log()), (set(), set(), []))
