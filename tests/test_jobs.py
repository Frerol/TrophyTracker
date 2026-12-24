from threading import Event
import unittest

from trophytracker.errors import BusyError, Cancelled, TrackerError, ValidationError
from trophytracker.jobs import Cancellation, JobContext, JobProgress, JobState, Jobs


class JobTests(unittest.TestCase):
    def test_cancellable_wait_and_one_active_owner(self) -> None:
        """SYNC-39, SYNC-40, SYNC-41, DATA-10."""
        jobs = Jobs()
        entered = Event()
        captured = []

        def work(ctx: JobContext) -> None:
            captured.append(ctx.account_id)
            ctx.report(JobProgress("Scanning", 1, 2))
            entered.set()
            ctx.token.wait(60)

        job = jobs.start("Library scan", 4, work)
        try:
            self.assertTrue(entered.wait(2))
            self.assertEqual(jobs.active().progress.completed, 1)
            with self.assertRaises(BusyError) as busy:
                jobs.start("Sync Everything", 5, lambda ctx: None)
            self.assertEqual(busy.exception.running, "Library scan")
            self.assertEqual(captured, [4])
        finally:
            job.cancel()
        with self.assertRaises(Cancelled):
            job.result(2)
        self.assertEqual(jobs.updates()[-1].state, JobState.CANCELLED)
        self.assertEqual(jobs.start("Next", 5, lambda ctx: ctx.account_id).result(2), 5)
        self.assertEqual(jobs.updates()[-1].state, JobState.SUCCEEDED)

    def test_failure_releases_slot_and_shutdown_rejects_work(self) -> None:
        """SYNC-40, SYNC-41, GUI-WIN-4."""
        jobs = Jobs()

        def fail(ctx: JobContext) -> None:
            raise ValidationError("A safe error.")

        with self.assertRaisesRegex(TrackerError, "A safe error"):
            jobs.start("Test", None, fail).result(2)
        self.assertEqual(jobs.updates()[-1].state, JobState.FAILED)
        job = jobs.start("Waiting", None, lambda ctx: ctx.token.wait(60))
        jobs.shutdown()
        self.assertTrue(jobs.wait_idle(2))
        self.assertTrue(job.done())
        with self.assertRaises(Cancelled):
            jobs.start("Late", None, fail)

    def test_cancelled_token_checks_before_work(self) -> None:
        """SYNC-41."""
        token = Cancellation()
        token.wait(0)
        token.cancel()
        self.assertTrue(token.cancelled)
        with self.assertRaises(Cancelled):
            token.check()
