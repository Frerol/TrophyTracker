from datetime import UTC, datetime
import logging
from threading import Event, Thread
import traceback
import unittest

import requests

from trophytracker.domain import Account, Credentials
from trophytracker.errors import AuthenticationError, Cancelled, RateLimitError, RequestError
from trophytracker.jobs import Cancellation
from trophytracker.sync import WebApi

NOW = datetime(2026, 12, 23, 12, tzinfo=UTC)
KEY = "fixture-secret-92"
CREDENTIALS = Credentials(Account(1, "MapleArc"), KEY)
ENDPOINT = "API_GetGameHashes.php"


class VirtualToken(Cancellation):
    def __init__(self):
        super().__init__()
        self.now = 0.0
        self.waits = []
        self.interrupt = False

    def wait(self, seconds):
        self.waits.append(seconds)
        if self.interrupt:
            self.cancel()
        self.check()
        self.now += seconds


class Response:
    def __init__(self, status=200, payload=None, hint=None):
        self.status_code = status
        self.payload = payload
        self.headers = {} if hint is None else {"Retry-After": hint}

    def json(self):
        if isinstance(self.payload, Exception):
            raise self.payload
        return self.payload


class WebApiTest(unittest.TestCase):
    def setUp(self):
        self.token = VirtualToken()
        self.responses = []
        self.calls = []
        self.api = WebApi(lambda: self, monotonic=lambda: self.token.now, clock=lambda: NOW)

    def get(self, url, **kwargs):
        self.calls.append((self.token.now, url, kwargs))
        response = self.responses.pop(0)
        if isinstance(response, Exception):
            raise response
        return response

    def test_sync_01_02_pacing_and_account_auth(self):
        self.responses = [Response(payload=[]), Response(payload={})]
        self.api.get(ENDPOINT, CREDENTIALS, {"i": 843}, self.token, bulk=True)
        self.token.now = 0.1
        self.api.get("API_GetUserSummary.php", CREDENTIALS,
                     {"u": "FernArc", "y": "override", "z": "override"}, self.token)
        self.assertAlmostEqual(self.calls[1][0], 0.3)
        _, url, options = self.calls[1]
        self.assertEqual(url, "https://retroachievements.org/API/API_GetUserSummary.php")
        self.assertEqual(options["params"], {"u": "FernArc", "z": "MapleArc", "y": KEY})
        self.assertEqual(options["timeout"], 10)

    def test_sync_02_03_shared_budget_with_separate_worker_sessions(self):
        session_ids = []
        hash_waiting = Event()
        allow_retry = Event()
        self.addCleanup(allow_retry.set)

        class Session:
            def __init__(session):
                session_ids.append(session)

            def get(session, url, **options):
                return self.get(url, **options)

        class BulkToken(Cancellation):
            def wait(token, seconds):
                hash_waiting.set()
                if not allow_retry.wait(2):
                    raise AssertionError("Activity worker never released the bulk retry")

        self.api = WebApi(Session, monotonic=lambda: self.token.now, clock=lambda: NOW)
        self.responses = [Response(429, hint="10"), Response(payload={}), Response(payload={})]
        bulk_result = []

        def bulk():
            bulk_result.append(self.api.get(ENDPOINT, CREDENTIALS, {}, BulkToken(), bulk=True))

        worker = Thread(target=bulk, daemon=True)
        worker.start()
        try:
            self.assertTrue(hash_waiting.wait(2))
            self.token.now = 0.1
            self.api.get("API_GetUserSummary.php", CREDENTIALS, {}, self.token)
            self.assertEqual([call[0] for call in self.calls], [0, 10])
            self.token.now = 10.3
        finally:
            allow_retry.set()
            worker.join(2)
        self.assertEqual(bulk_result, [{}])
        self.assertEqual(self.calls[-1][0], 10.3)
        self.assertEqual(len(session_ids), 2)

    def test_sync_03_shared_cooldown_accepts_seconds_date_and_caps_delay(self):
        cases = [("10", 10), ("Wed, 23 Dec 2026 12:00:15 GMT", 15), ("240", 120),
                 ("invalid", 0.3), ("Wed, 23 Dec 2026 11:59:00 GMT", 0.3)]
        for hint, expected in cases:
            with self.subTest(hint=hint):
                self.setUp()
                self.responses = [Response(429, hint=hint), Response(payload={})]
                with self.assertLogs("trophytracker.sync.api"), self.assertRaises(RateLimitError):
                    self.api.get(ENDPOINT, CREDENTIALS, {}, self.token)
                self.api.get("API_GetUserSummary.php", CREDENTIALS, {}, self.token)
                self.assertEqual([call[0] for call in self.calls], [0, expected])

    def test_sync_03_04_bulk_backoff_and_attempt_cap(self):
        self.responses = [Response(429)] * 4
        with self.assertLogs("trophytracker.sync.api"), self.assertRaises(RateLimitError):
            self.api.get(ENDPOINT, CREDENTIALS, {}, self.token, bulk=True)
        self.assertEqual([call[0] for call in self.calls], [0, 1, 3, 7])
        self.setUp()
        self.responses = [Response(429, hint="10"), Response(payload={})]
        self.api.get(ENDPOINT, CREDENTIALS, {}, self.token, bulk=True)
        self.assertEqual([call[0] for call in self.calls], [0, 10])

    def test_sync_04_41_retry_and_pacing_cancel_without_another_request(self):
        for bulk in (False, True):
            with self.subTest(bulk=bulk):
                self.setUp()
                self.responses = [Response(429)] if bulk else [Response()]
                self.token.interrupt = True
                if not bulk:
                    self.api.get(ENDPOINT, CREDENTIALS, {}, self.token)
                with self.assertRaises(Cancelled):
                    self.api.get(ENDPOINT, CREDENTIALS, {}, self.token, bulk=bulk)
                self.assertEqual(len(self.calls), 1)

    def test_sync_05_06_errors_are_safe_and_never_retry(self):
        responses = [(Response(401), AuthenticationError),
                     (Response(500), RequestError),
                     (Response(payload={"Error": KEY}), RequestError),
                     (Response(payload=ValueError(KEY)), RequestError),
                     (requests.Timeout(f"https://example.test/?y={KEY}"), RequestError)]
        for response, error in responses:
            with self.subTest(error=error, response=type(response)):
                self.setUp()
                self.responses = [response]
                with self.assertLogs("trophytracker.sync.api") as logs:
                    try:
                        self.api.get(ENDPOINT, CREDENTIALS, {}, self.token, bulk=True)
                    except error as exc:
                        formatted = traceback.format_exception(exc)
                        self.assertIn(ENDPOINT, str(exc))
                        self.assertNotIn(KEY, "".join(formatted))
                        if isinstance(response, requests.Timeout):
                            self.assertIsNone(exc.__context__)
                    else:
                        self.fail("The request should have failed")
                self.assertEqual(len(self.calls), 1)
                self.assertNotIn(KEY, "".join(logs.output))
                self.assertIsNone(logs.records[0].exc_info)
        with self.assertLogs("urllib3.connectionpool", "DEBUG") as logs:
            logging.getLogger("urllib3.connectionpool").debug('GET /API/%s?y=%s&z=user', ENDPOINT, KEY)
        self.assertNotIn(KEY, "".join(logs.output))
