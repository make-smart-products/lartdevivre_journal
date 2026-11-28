import copy
import datetime as dt
import hashlib
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from cloud import render_job as job


def at(h, m, day=28):
    return dt.datetime(2026, 11, day, h, m, tzinfo=dt.timezone.utc)


DAY = "2026-11-28"
BASE = {"pending": None, "publications": [], "used_object_ids": []}
LIVE_ENV = {
    "JOURNAL_MODE": "publish", "JOURNAL_FIRST_BATCH_DATE": DAY,
    "JOURNAL_GITHUB_TOKEN": "test", "TELEGRAM_BOT_TOKEN": "test",
}


class RenderJobTests(unittest.TestCase):
    def setUp(self):
        self.store = self.enterContext(patch.object(job.publish, "StateStore"))
        self.store.return_value.load.side_effect = lambda: copy.deepcopy(BASE)
        self.execute = self.enterContext(patch.object(job.publish, "execute"))
        self.preflight = self.enterContext(patch.object(job.publish, "preflight_batch"))
        self.queue = self.enterContext(patch.object(job, "check_queue_revision"))

    def test_2230_and_overnight_share_batch_date(self):
        for now in (at(19, 30), at(20, 30), at(23, 30), at(3, 30, 29)):
            self.assertEqual(job.batch_date(now).isoformat(), DAY)
        self.assertEqual(job.batch_date(at(19, 30, 29)).isoformat(), "2026-11-29")

    def test_default_preview_only_reads_even_with_bot_secret(self):
        self.assertEqual(job.run(at(20, 30), {"TELEGRAM_BOT_TOKEN": "ignored"})["remaining"], 15)
        self.store.assert_called_once_with(None)
        self.store.return_value.save.assert_not_called()
        self.queue.assert_called_once_with(None)
        self.preflight.assert_called_once_with(BASE, 15)
        self.execute.assert_not_called()

    def test_publish_requires_first_date_and_both_secrets(self):
        for key in ("JOURNAL_FIRST_BATCH_DATE", "JOURNAL_GITHUB_TOKEN", "TELEGRAM_BOT_TOKEN"):
            with self.subTest(key=key), self.assertRaises(job.publish.PublishError):
                job.run(at(20, 30), {k: v for k, v in LIVE_ENV.items() if k != key})
        self.store.assert_not_called()
        self.execute.assert_not_called()

    def test_earlier_batch_and_daytime_noop(self):
        first_tomorrow = {**LIVE_ENV, "JOURNAL_FIRST_BATCH_DATE": "2026-11-29"}
        self.assertEqual(job.run(at(3, 30, 29), first_tomorrow)["status"], "before_cutover")
        self.assertEqual(job.run(at(4, 0, 29), LIVE_ENV)["status"], "outside_window")
        self.assertEqual(job.run(at(19, 29, 29), LIVE_ENV)["status"], "outside_window")
        self.store.assert_not_called()

    def test_partial_overnight_uses_original_publisher(self):
        self.store.return_value.load.side_effect = None
        self.store.return_value.load.return_value = {
            **BASE, "daily_batches": {DAY: {"completed": 1}}, "publications": [{"batch_date": DAY}],
        }
        now = at(3, 30, 29)
        job.run(now, LIVE_ENV)
        self.store.assert_called_once_with("test")
        self.queue.assert_called_once_with("test")
        self.execute.assert_called_once_with(now=now, scheduled=True)

    def test_complete_batch_no_queue_check_or_send(self):
        self.store.return_value.load.side_effect = None
        self.store.return_value.load.return_value = {
            **BASE, "daily_batches": {DAY: {"completed": 15}}, "publications": [{"batch_date": DAY}] * 15,
        }
        self.assertEqual(job.run(at(20, 30), LIVE_ENV)["published_this_run"], 0)
        self.queue.assert_not_called()
        self.execute.assert_not_called()

    def test_pending_or_mismatched_receipts_stop_before_send(self):
        self.store.return_value.load.side_effect = [
            {**BASE, "pending": {"object_id": 42}},
            {**BASE, "daily_batches": {DAY: {"completed": 1}}},
        ]
        for _ in range(2):
            with self.assertRaises(job.publish.PublishError):
                job.run(at(20, 30), LIVE_ENV)
        self.queue.assert_not_called()
        self.execute.assert_not_called()

    def test_stale_queue_stops_before_send(self):
        self.queue.side_effect = job.publish.PublishError("stale")
        with self.assertRaises(job.publish.PublishError):
            job.run(at(20, 30), LIVE_ENV)
        self.execute.assert_not_called()


class QueueTests(unittest.TestCase):
    def test_exact_blobs_and_complete_tree_required(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            queue = root / "cloud" / "queue"
            queue.mkdir(parents=True)
            (queue / "post.json").write_bytes(b"{}")
            sha = hashlib.sha1(b"blob 2\0{}").hexdigest()
            blob = {"type": "blob", "path": "cloud/queue/post.json", "sha": sha}
            with patch.object(job.publish, "ROOT", root), patch.object(job.publish, "request") as api:
                api.return_value = {"truncated": False, "tree": [blob, {"type": "blob", "path": "cloud/state.json", "sha": "ignored"}]}
                job.check_queue_revision(None)
                api.return_value = {"truncated": True, "tree": [blob]}
                with self.assertRaises(job.publish.PublishError):
                    job.check_queue_revision(None)
                api.return_value = {"truncated": False, "tree": [dict(blob, sha="old")]}
                with self.assertRaises(job.publish.PublishError):
                    job.check_queue_revision(None)
