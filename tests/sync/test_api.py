from datetime import UTC, datetime, timedelta
from email.utils import format_datetime
import logging
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event, Thread
import traceback
import unittest
from unittest.mock import patch

import requests

from trophytracker.domain import Account, Credentials
from trophytracker.errors import AuthenticationError, Cancelled, NotFoundError, RateLimitError, RequestError
from trophytracker.jobs import Cancellation, JobProgress, Jobs, JobState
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
        self.wall = NOW
        self.api = self.make_api()

    def make_api(self, path=None, **kwargs):
        return WebApi(lambda: self, monotonic=lambda: self.token.now,
                      clock=lambda: self.wall + timedelta(seconds=self.token.now), cooldown_path=path, **kwargs)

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
                allow_retry.wait()

        self.api = WebApi(Session, monotonic=lambda: self.token.now, clock=lambda: NOW)
        self.responses = [Response(429, hint="30"), Response(payload={}), Response(payload={})]
        bulk_result = []

        def bulk():
            bulk_result.append(self.api.get(ENDPOINT, CREDENTIALS, {}, BulkToken(), bulk=True))

        worker = Thread(target=bulk, daemon=True)
        worker.start()
        try:
            self.assertTrue(hash_waiting.wait(2))
            self.token.now = 0.1
            with self.assertRaises(RateLimitError):
                self.api.get("API_GetUserSummary.php", CREDENTIALS, {}, self.token)
            self.assertEqual(len(self.calls), 1)
            self.token.now = 30
            self.api.get("API_GetUserSummary.php", CREDENTIALS, {}, self.token)
            self.token.now = 30.3
        finally:
            allow_retry.set()
            worker.join(2)
        self.assertEqual(bulk_result, [{}])
        self.assertEqual(self.calls[-1][0], 30.3)
        self.assertEqual(len(session_ids), 2)

    def test_long_cooldown_survives_restart_and_uses_whole_hint(self):
        """PLAN-NET-2: seconds and HTTP dates persist across restarts and accounts."""
        for seconds, date_form in ((600, False), (86400, True)):
            with self.subTest(seconds=seconds), TemporaryDirectory() as directory:
                self.setUp()
                path = Path(directory) / "cooldown"
                self.api = self.make_api(path)
                hint = format_datetime(NOW + timedelta(seconds=seconds), usegmt=True) if date_form else str(seconds)
                self.responses = [Response(429, hint=hint), Response(payload={})]
                with self.assertLogs("trophytracker.sync.api") as logs, self.assertRaises(RateLimitError) as result:
                    self.api.get(ENDPOINT, CREDENTIALS, {}, self.token, bulk=True)
                self.assertEqual(result.exception.retry_seconds, seconds)
                local = (NOW + timedelta(seconds=seconds)).astimezone()
                self.assertIn(local.strftime("%Y-%m-%d %H:%M:%S"), str(result.exception))
                self.assertIn("HTTP 429", logs.output[0])
                self.assertNotIn("https://", logs.output[0])
                self.assertNotIn(KEY, logs.output[0])
                self.assertNotIn(KEY, path.read_text(encoding="ascii"))
                self.assertEqual(self.token.waits, [])

                self.token.now = 15
                restarted = self.make_api(path)
                other = Credentials(Account(2, "Other"), "another-secret")
                for endpoint in ("API_GetUserSummary.php", "API_GetUsersIFollow.php",
                                 "API_GetGameInfoAndUserProgress.php", ENDPOINT):
                    with self.assertRaises(RateLimitError) as blocked:
                        restarted.get(endpoint, other, {}, self.token, bulk=endpoint == ENDPOINT)
                    self.assertEqual(blocked.exception.retry_seconds, seconds - 15)
                self.assertFalse(restarted.artwork_allowed())
                self.token.now = seconds - 0.1
                with self.assertRaises(RateLimitError):
                    restarted.get(ENDPOINT, other, {}, self.token)
                self.assertEqual(len(self.calls), 1)
                self.token.now = seconds
                restarted.get(ENDPOINT, other, {}, self.token)
                self.assertEqual([call[0] for call in self.calls], [0, seconds])
                self.assertTrue(restarted.artwork_allowed())

    def test_clock_change_cannot_shorten_wait_during_session_or_restart(self):
        """PLAN-NET-2: an in-session jump and a same-boot restart both use elapsed time."""
        with TemporaryDirectory() as directory:
            path = Path(directory) / "cooldown"
            self.api = self.make_api(path)
            self.responses = [Response(429, hint="600"), Response(payload={})]
            with self.assertRaises(RateLimitError):
                self.api.get(ENDPOINT, CREDENTIALS, {}, self.token, bulk=True)
            self.wall += timedelta(days=1)
            self.token.now = 100
            with self.assertRaises(RateLimitError):
                self.api.get(ENDPOINT, CREDENTIALS, {}, self.token)
            self.api = self.make_api(path)
            with self.assertRaises(RateLimitError) as result:
                self.api.get(ENDPOINT, CREDENTIALS, {}, self.token)
            self.assertEqual(result.exception.retry_seconds, 500)
            self.wall -= timedelta(days=2)
            self.api = self.make_api(path)
            with self.assertRaises(RateLimitError) as result:
                self.api.get(ENDPOINT, CREDENTIALS, {}, self.token)
            self.assertEqual(result.exception.retry_seconds, 500)
            self.token.now = 600
            self.api.get(ENDPOINT, CREDENTIALS, {}, self.token)
            self.assertEqual([call[0] for call in self.calls], [0, 600])

    def test_account_removed_during_short_wait_aborts_retry(self):
        """PLAN-NET-2 and SYNC-42: the client rechecks account ownership after waiting."""
        removed = False

        def account(account_id):
            if removed:
                raise NotFoundError("Account removed")

        def waiting(message):
            nonlocal removed
            if message is not None:
                removed = True

        self.api = self.make_api(check_account=account)
        self.token._report_wait = waiting
        self.responses = [Response(429, hint="30")]
        with self.assertRaises(NotFoundError):
            self.api.get(ENDPOINT, CREDENTIALS, {}, self.token, bulk=True)
        self.assertEqual(len(self.calls), 1)

    def test_invalid_hints_use_backoff_and_http_date_can_use_server_clock(self):
        """PLAN-NET-2: invalid, expired and absurd hints use fallback pacing."""
        for hint in ("invalid", "0", "-9", "9" * 140, "99999999999",
                     "Wed, 23 Dec 2026 11:59:00 GMT"):
            with self.subTest(hint=hint):
                self.setUp()
                self.responses = [Response(429, hint=hint)]
                with self.assertRaises(RateLimitError) as result:
                    self.api.get(ENDPOINT, CREDENTIALS, {}, self.token)
                self.assertEqual(result.exception.retry_seconds, 1)
        self.setUp()
        self.wall += timedelta(hours=2)
        response = Response(429, hint="Wed, 23 Dec 2026 12:10:00 GMT")
        response.headers["Date"] = "Wed, 23 Dec 2026 12:00:00 GMT"
        self.responses = [response]
        with self.assertRaises(RateLimitError) as result:
            self.api.get(ENDPOINT, CREDENTIALS, {}, self.token, bulk=True)
        self.assertEqual(result.exception.retry_seconds, 600)

    def test_short_wait_is_reported_and_resumes_after_thirty_seconds(self):
        """PLAN-NET-2, SYNC-40: a short wait is visible and held within the job."""
        messages = []
        self.token._report_wait = messages.append
        self.responses = [Response(429, hint="30"), Response(payload={})]
        self.api.get(ENDPOINT, CREDENTIALS, {}, self.token, bulk=True)
        self.assertEqual(self.token.waits, [30])
        self.assertIn("Waiting for RetroAchievements", messages[0])
        self.assertIsNone(messages[1])
        self.assertEqual([call[0] for call in self.calls], [0, 30])

    def test_cancel_and_shutdown_interrupt_reported_wait(self):
        """PLAN-NET-2, SYNC-41: cancel and close stop a held wait without another GET."""
        for close in (False, True):
            with self.subTest(close=close):
                self.setUp()
                requesting = Event()
                allow_response = Event()
                jobs = Jobs()
                self.addCleanup(jobs.shutdown)

                def fetch(ctx):
                    ctx.report(JobProgress("Hashes", 1, 3))
                    return self.api.get(ENDPOINT, CREDENTIALS, {}, ctx.token, bulk=True)

                response = Response(429, hint="30")

                def transport(url, **options):
                    self.calls.append(url)
                    requesting.set()
                    allow_response.wait(2)
                    return response

                self.api = WebApi(lambda: type("Session", (), {"get": staticmethod(transport)})(),
                                  monotonic=lambda: 0, clock=lambda: NOW)
                with self.assertLogs("trophytracker.sync.api"):
                    handle = jobs.start("Hashes", 1, fetch)
                    self.assertTrue(requesting.wait(2))
                    waiting = Event()
                    original_wait = Cancellation.wait

                    def wait(token, seconds):
                        self.assertEqual(seconds, 30)
                        waiting.set()
                        original_wait(token, seconds)

                    with patch.object(Cancellation, "wait", wait):
                        allow_response.set()
                        self.assertTrue(waiting.wait(2))
                        active = jobs.active()
                        self.assertEqual(active.progress.completed, 1)
                        self.assertIn("Waiting for RetroAchievements", active.progress.detail)
                        jobs.shutdown() if close else handle.cancel()
                        with self.assertRaises(Cancelled):
                            handle.result(2)
                self.assertEqual(len(self.calls), 1)
                self.assertEqual(jobs.updates()[-1].state, JobState.CANCELLED)

    def test_sync_03_04_bulk_backoff_and_attempt_cap(self):
        self.responses = [Response(429)] * 4
        with self.assertLogs("trophytracker.sync.api"), self.assertRaises(RateLimitError) as result:
            self.api.get(ENDPOINT, CREDENTIALS, {}, self.token, bulk=True)
        self.assertEqual([call[0] for call in self.calls], [0, 1, 3, 7])
        self.assertEqual(result.exception.retry_seconds, 4)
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
