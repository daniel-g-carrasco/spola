#!/usr/bin/env python3
"""A sync that ended abruptly, and a folder whose turn comes after another.

The case of 2026-12-06: the session ended during an upload (Spola and
rclone stopped with it), and bisync's lock stayed behind with 9 seconds of
life left. Spola started again at once: the folder failed on that lock
("A previous sync was interrupted: trying again in 3 min"), another folder
took the turn for a 35 GB upload, and the page said "Error, trying again in
3 min" for hours, with Sync Now doing nothing one could see.

With the real rclone and a local folder as the "Koofr" side, in temporary
folders only (the fixture of test_pair_exclusions)."""

import datetime
import json
import os
import signal
import sys
import tempfile
import time
import unittest
from pathlib import Path

import _setup  # noqa: F401

import test_pair_exclusions as fixture
from spola.app import bisync_lock
from spola.app.config import Pair
from spola.app.engine import Status
from spola.app.preflight import root_identity

spin_until = fixture.spin_until
LOCK_MESSAGE = "A previous sync was interrupted: trying again in 3 min."


def go_time(seconds_from_now: float) -> str:
    """A time as bisync writes it: local, with nanoseconds."""
    moment = datetime.datetime.now().astimezone() + datetime.timedelta(seconds=seconds_from_now)
    text = moment.isoformat(timespec="microseconds")
    return text[:26] + "273" + text[26:]


class LockExpiryTest(unittest.TestCase):
    def test_bisyncs_lock_read_as_bisync_writes_it(self):
        with tempfile.TemporaryDirectory() as tmp:
            workdir = Path(tmp)
            self.assertIsNone(bisync_lock.expires(workdir))
            lock = workdir / "local__a..koofr_a.lck"
            lock.write_text(json.dumps({"Session": "x", "PID": "1057", "TimeRenewed": go_time(-60),
                                        "TimeExpires": go_time(60)}))
            self.assertAlmostEqual(bisync_lock.expires(workdir), time.time() + 60, delta=2)
            lock.write_text(json.dumps({"TimeExpires": go_time(-1)}))          # expired: bisync ignores it
            self.assertIsNone(bisync_lock.expires(workdir))
            lock.write_text("not json")                                         # bisync decides
            self.assertIsNone(bisync_lock.expires(workdir))
            lock.write_text(json.dumps({"TimeExpires": "2026-12-06T09:46:24.560486273Z"}))
            self.assertEqual(bisync_lock.expires(workdir, now=0),
                             datetime.datetime(2026, 12, 6, 9, 46, 24, 560486, datetime.UTC).timestamp())


    def test_the_lock_of_an_rclone_that_ended_is_removed_another_kept(self):
        with tempfile.TemporaryDirectory() as tmp:
            workdir = Path(tmp)
            mine = workdir / "local__a..koofr_a.lck"
            other = workdir / "local__b..koofr_b.lck"
            mine.write_text(json.dumps({"PID": "1057", "TimeExpires": go_time(60)}))
            other.write_text(json.dumps({"PID": "2048", "TimeExpires": go_time(60)}))
            self.assertTrue(bisync_lock.remove_dead(workdir, 1057))
            self.assertEqual(sorted(p.name for p in workdir.iterdir()), [other.name])
            self.assertFalse(bisync_lock.remove_dead(workdir, 1057))         # nothing more to remove
            other.write_text("not json")                                      # never what cannot be read
            self.assertFalse(bisync_lock.remove_dead(workdir, 2048))
            self.assertTrue(other.exists())


@unittest.skipUnless(fixture.RCLONE, "rclone not installed")
class InterruptedSyncTest(unittest.TestCase):
    FILTERS = fixture.PairExclusionsTest.FILTERS
    setUp = fixture.PairExclusionsTest.setUp
    start = fixture.PairExclusionsTest.start
    tearDown = fixture.PairExclusionsTest.tearDown
    align = fixture.PairExclusionsTest.align
    quiet = fixture.PairExclusionsTest.quiet

    def leave_lock(self, seconds: float) -> Path:
        """bisync's lock as a run that ended abruptly leaves it, under the
        name bisync gives it (next to the listings of the pair)."""
        workdir = self.paths.workdir("p1")
        listing = next(workdir.glob("*.path1.lst"))
        lock = workdir / (listing.name[:-len(".path1.lst")] + ".lck")
        lock.write_text(json.dumps({"Session": str(lock)[:-4], "PID": "1057", "TimeRenewed": go_time(seconds - 120),
                                    "TimeExpires": go_time(seconds)}))
        return lock

    def other_folder(self) -> Pair:
        other = self.tmp / "other"
        other.mkdir()
        (self.remote_root / "other").mkdir()
        dev, ino = root_identity(str(other))
        return Pair("p2", str(other), "/other", root_dev=dev, root_ino=ino)

    def slow_upload_in_other(self) -> None:
        os.environ["SPOLA_DEV_BWLIMIT"] = "40k"                 # some ten seconds
        self.addCleanup(os.environ.pop, "SPOLA_DEV_BWLIMIT", None)
        (self.tmp / "other" / "large.bin").write_bytes(os.urandom(400_000))
        other = self.engine.runtime["p2"]
        self.assertTrue(spin_until(lambda: other.run is not None and other.run.running, 30))

    def fail_on_a_live_lock(self) -> Path:
        """A lock that does not expire soon (a live run, as bisync sees it):
        the run fails on it, as it always did."""
        lock = self.leave_lock(3600)
        self.assertEqual(self.engine.sync_now("p1"), "")
        self.assertTrue(spin_until(lambda: self.rt.status is Status.ERROR, 30), self.rt.status)
        self.assertEqual(self.rt.message, LOCK_MESSAGE)
        self.assertTrue(self.rt.retry_source)
        return lock

    def slow_upload_here(self):
        """An upload of some 70 s at 20 KB/s: what a sync in progress is
        when the session ends."""
        os.environ["SPOLA_DEV_BWLIMIT"] = "20k"
        self.addCleanup(os.environ.pop, "SPOLA_DEV_BWLIMIT", None)
        (self.local / "synced" / "large.bin").write_bytes(os.urandom(1_500_000))
        self.assertEqual(self.engine.sync_now("p1"), "")
        self.assertTrue(spin_until(lambda: self.rt.run is not None and self.rt.stats is not None, 30))
        run = self.rt.run
        sent = []
        real = run._proc.send_signal
        run._proc.send_signal = lambda sig: (sent.append(sig), real(sig))
        return run, sent

    def end_in_a_hurry(self) -> float:
        """Spola's quit on SIGTERM: how long until it may exit."""
        done, t0 = [], time.monotonic()
        self.engine.shutdown(lambda: done.append(time.monotonic() - t0), hurry=True)
        self.assertTrue(spin_until(lambda: done, 15))
        return done[0]

    def restart_and_sync(self):
        """Spola started again after the session ended: the folder syncs,
        with no lock to fail on or to wait for."""
        os.environ.pop("SPOLA_DEV_BWLIMIT", None)
        self.engine = None
        seen = []
        self.start(self.FILTERS)
        self.engine.connect("pair-changed", lambda _e, pid: seen.append((self.rt.status, self.rt.message)))
        self.engine.sync_now("p1")
        self.assertTrue(spin_until(lambda: (self.remote / "synced" / "large.bin").exists()
                                   and self.rt.status is Status.OK, 60), (self.rt.status, self.rt.message))
        self.assertNotIn(Status.ERROR, [status for status, _message in seen])
        self.assertNotIn("Picking up an interrupted sync…", [message for _status, message in seen])

    @unittest.skipIf(sys.platform == "win32", "SIGTERM at the end of the session is Linux's")
    def test_the_session_ending_during_an_upload_leaves_no_lock(self):
        # systemd signals every process of the app, rclone too: rclone starts
        # its graceful stop (30 s with a transfer), Spola ends it at once
        self.start(self.FILTERS)
        self.align()
        self.quiet(1)
        run, sent = self.slow_upload_here()
        os.kill(run.pid, signal.SIGTERM)                        # systemd, to rclone
        took = self.end_in_a_hurry()                            # and to Spola
        self.assertLess(took, 1.0)                              # the compositor quits 0.2 s after: gone by then
        self.assertEqual(sent, [signal.SIGKILL])
        self.assertEqual(list(self.paths.workdir("p1").glob("*.lck")), [])
        self.restart_and_sync()

    @unittest.skipIf(sys.platform == "win32", "SIGTERM at the end of the session is Linux's")
    def test_a_sigterm_to_spola_alone_ends_rclone_too(self):
        # "kill <Spola's pid>": nobody signalled rclone, and it is not left running
        self.start(self.FILTERS)
        self.align()
        self.quiet(1)
        run, sent = self.slow_upload_here()
        self.assertLess(self.end_in_a_hurry(), 1.0)
        self.assertEqual(sent, [signal.SIGKILL])
        self.assertEqual(list(self.paths.workdir("p1").glob("*.lck")), [])
        self.restart_and_sync()

    def test_the_lock_of_a_run_that_ended_abruptly_is_waited_for(self):
        self.start(self.FILTERS)
        self.align()
        self.quiet(1)
        self.runs.clear()
        seen = []
        self.engine.connect("pair-changed", lambda _e, pid: seen.append((self.rt.status, self.rt.message)))
        self.leave_lock(4)
        (self.local / "synced" / "after.txt").write_text("after the restart")
        self.assertEqual(self.engine.sync_now("p1"), "")
        self.assertTrue(spin_until(lambda: "manual" in self.runs, 60), self.runs)
        self.assertIn((Status.SYNCING, "Picking up an interrupted sync…"), seen)
        self.quiet(3)                                           # (a change seen during the run: once more)
        self.assertNotIn(Status.ERROR, [status for status, _message in seen])
        self.assertIs(self.rt.status, Status.OK, self.rt.message)
        self.assertTrue((self.remote / "synced" / "after.txt").exists())

    def test_a_retry_behind_another_folder_waits_for_its_turn_not_in_error(self):
        self.start(self.FILTERS, more=[self.other_folder()])
        self.align()
        self.align("p2")
        self.quiet(1)
        self.fail_on_a_live_lock().unlink()                     # its run is over: the lock goes
        self.slow_upload_in_other()
        self.runs.clear()
        self.engine._retry("p1")                               # its time came, while "other" uploads
        self.assertIs(self.rt.status, Status.PENDING)
        self.assertEqual(self.engine.waits_behind("p1"), "other")
        self.assertTrue(spin_until(lambda: "retry" in self.runs, 60), self.runs)
        self.assertIs(self.rt.status, Status.OK, self.rt.message)

    def test_sync_now_after_an_error_waits_for_its_turn_and_drops_the_timer(self):
        self.start(self.FILTERS, more=[self.other_folder()])
        self.align()
        self.align("p2")
        self.quiet(1)
        self.fail_on_a_live_lock().unlink()
        self.slow_upload_in_other()
        self.runs.clear()
        self.assertEqual(self.engine.sync_now("p1"), "“local” syncs as soon as “other” is done.")
        self.assertIs(self.rt.status, Status.PENDING)           # not "Error, trying again in 3 min"
        self.assertEqual(self.rt.retry_source, 0)               # the run in the queue is the retry
        self.assertTrue(spin_until(lambda: "manual" in self.runs, 60), self.runs)
        self.assertIs(self.rt.status, Status.OK, self.rt.message)

    def test_sync_now_is_next_in_line(self):
        third = self.tmp / "third"
        third.mkdir()
        (self.remote_root / "third").mkdir()
        dev, ino = root_identity(str(third))
        self.start(self.FILTERS, more=[self.other_folder(), Pair("p3", str(third), "/third", root_dev=dev,
                                                                 root_ino=ino)])
        for pair_id in ("p1", "p2", "p3"):
            self.align(pair_id)
        self.quiet(1)
        self.slow_upload_in_other()
        (self.local / "synced" / "one.txt").write_text("1")     # waits first
        self.assertTrue(spin_until(lambda: [t.pair_id for t in self.engine.queue] == ["p1"], 30))
        (third / "two.txt").write_text("2")
        self.assertTrue(spin_until(lambda: [t.pair_id for t in self.engine.queue] == ["p1", "p3"], 30))
        self.engine.sync_now("p3")                              # asked for: it goes first
        self.assertEqual([t.pair_id for t in self.engine.queue], ["p3", "p1"])
        self.assertTrue(spin_until(lambda: not self.engine.queue and self.engine.active is None, 90))


if __name__ == "__main__":
    unittest.main()
