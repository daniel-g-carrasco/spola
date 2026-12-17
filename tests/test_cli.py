#!/usr/bin/env python3
"""The command line drives the app's own engine (cli.py): the real rclone, a
local folder as the "Koofr" side (SPOLA_DEV_REMOTE), and the same rules and
protections as the window: public links, folders moved and renames by case
alone done on Koofr first, the space on this computer, the bounds of a
confirmation. No session bus: whether Spola runs is given by the test."""

import contextlib
import io
import os
import shutil
import signal
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest import mock

import _setup
from _setup import rclone_binary

from gi.repository import GLib

from spola import cli
from spola.app import config, jobs, versions
from spola.app import engine as engine_mod
from spola.app.engine import Engine
from spola.app.storage import Paths

RCLONE = rclone_binary()
FILES = 60


@unittest.skipUnless(RCLONE, "rclone not installed")
class CliTest(unittest.TestCase):
    def test_incomplete_plan_reports_the_error_even_with_exit_zero(self):
        out = engine_mod.Outcome(engine_mod.Result.OK, 0)
        out.plan.errors.append("unreadable directory")
        with contextlib.redirect_stdout(io.StringIO()) as capture:
            cli._print_plan(out)
        self.assertEqual(capture.getvalue().strip(), "unreadable directory")

    def setUp(self):
        self.addCleanup(setattr, engine_mod, "PREVIEW_AHEAD_DELAY_S", engine_mod.PREVIEW_AHEAD_DELAY_S)
        engine_mod.PREVIEW_AHEAD_DELAY_S = 3600
        self.tmp = Path(tempfile.mkdtemp(prefix="spola-cli-"))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.local = self.tmp / "local"
        self.remote_root = self.tmp / "remote"
        self.remote = self.remote_root / "test"
        self.local.mkdir()
        for i in range(FILES):
            (self.local / f"f{i:02}.txt").write_text(str(i))
        for rel in ("Shared/a.txt", "Shared/b.txt", "events/one.txt", "events/two.txt", "events/three.txt"):
            (self.local / rel).parent.mkdir(exist_ok=True)
            (self.local / rel).write_text(rel)
        for name, value in (("SPOLA_DEV_REMOTE", str(self.remote_root)), ("SPOLA_RCLONE", RCLONE)):
            patch = mock.patch.dict(os.environ, {name: value})
            patch.start()
            self.addCleanup(patch.stop)
        self.paths = Paths(self.tmp / "config", self.tmp / "state", self.tmp / "data")
        for target in (mock.patch.object(cli.services, "app_paths", return_value=self.paths),
                       mock.patch.object(cli, "_app_running", return_value=False),
                       # the folders of the test are not in the home folder
                       mock.patch("spola.app.preflight.home_dir", return_value=str(self.tmp))):
            target.start()
            self.addCleanup(target.stop)

    def cli(self, *argv, answer="y"):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err), \
                mock.patch("builtins.input", return_value=answer):
            code = cli.main(list(argv))
        return code, out.getvalue(), err.getvalue()

    def pair(self) -> config.Pair:
        return config.load(self.paths.config_file).pairs[0]

    def aligned(self) -> str:
        code, out, err = self.cli("add", str(self.local), "/test")
        self.assertEqual(code, 0, err)
        code, out, err = self.cli("align", str(self.local))
        self.assertEqual(code, 0, out + err)
        self.assertTrue(self.pair().initialized)
        self.assertTrue((self.remote / "f00.txt").exists())
        self.assertTrue((self.remote / "Shared/a.txt").exists())
        return str(self.local)

    def test_add_align_preview_sync_verify(self):
        key = self.aligned()
        # the engine's own work after a run: the state reached kept for a bad day
        self.assertTrue(jobs.kept_listings(self.paths, self.pair().id))
        (self.local / "f01.txt").write_text("changed here")
        code, out, err = self.cli("preview", key)
        self.assertEqual(code, 0, err)
        self.assertIn("Copied to Koofr: 1 file", out)
        self.assertIn("f01.txt", out)
        code, out, err = self.cli("sync", key, "--dry-run")
        self.assertEqual(code, 0, err)
        self.assertIn("f01.txt", out)
        self.assertEqual((self.remote / "f01.txt").read_text(), "1")         # a preview changes nothing
        code, out, err = self.cli("sync", key)
        self.assertEqual(code, 0, out + err)
        self.assertEqual((self.remote / "f01.txt").read_text(), "changed here")
        # a file replaced here by Koofr's newer version: the old one among the folder's versions
        (self.remote / "f03.txt").write_text("changed on Koofr first")
        code, out, err = self.cli("sync", key)
        self.assertEqual(code, 0, out + err)
        self.assertEqual((self.local / "f03.txt").read_text(), "changed on Koofr first")
        self.assertTrue(list(self.paths.backup_dir(self.pair().id).glob("*" + versions.MANIFEST)))
        code, out, err = self.cli("verify", key)
        self.assertEqual(code, 0, out + err)
        self.assertIn(f"{FILES + 5} files the same on both sides", out)
        (self.remote / "f02.txt").write_text("changed on Koofr")
        code, out, err = self.cli("verify", key)
        self.assertEqual(code, 1)
        self.assertIn("f02.txt", out)
        self.assertEqual((self.local / "f02.txt").read_text(), "2")          # a verification changes nothing

    def test_align_asks_and_a_no_changes_nothing(self):
        code, out, err = self.cli("add", str(self.local), "/test")
        self.assertEqual(code, 0, err)
        code, out, err = self.cli("align", str(self.local), answer="n")
        self.assertEqual(code, 1)
        self.assertIn("Copied to Koofr", out)
        self.assertFalse(self.pair().initialized)
        self.assertFalse((self.remote / "f00.txt").exists())
        code, out, err = self.cli("sync", str(self.local))
        self.assertEqual(code, 1)
        self.assertIn("first alignment", err)

    def test_many_deletions_stop_and_force_confirms_them(self):
        key = self.aligned()
        for i in range(20):
            (self.local / f"f{i:02}.txt").unlink()
        code, out, err = self.cli("sync", key)
        self.assertEqual(code, 1)
        self.assertIn("spola sync", out)                          # how to go on
        self.assertTrue((self.remote / "f00.txt").exists())
        code, out, err = self.cli("sync", key, "--force", answer="n")
        self.assertEqual(code, 1)
        self.assertIn("Deleted on Koofr: 20 files", out)
        self.assertTrue((self.remote / "f00.txt").exists())
        code, out, err = self.cli("sync", key, "--force")
        self.assertEqual(code, 0, out + err)
        self.assertFalse((self.remote / "f00.txt").exists())
        self.assertTrue((self.remote / "f20.txt").exists())

    def test_every_file_changed_here_stops_and_force_uploads_them(self):
        key = self.aligned()
        for i in range(FILES):
            (self.local / f"f{i:02}.txt").write_text(f"new {i}")
        code, out, err = self.cli("sync", key)
        self.assertEqual(code, 1)
        self.assertIn(f"{FILES} of {FILES + 5} files changed on this computer at once", err)
        self.assertEqual((self.remote / "f00.txt").read_text(), "0")
        code, out, err = self.cli("sync", key, "--force")
        self.assertEqual(code, 0, out + err)
        self.assertEqual((self.remote / "f00.txt").read_text(), "new 0")
        self.assertEqual((self.remote / f"f{FILES - 1}.txt").read_text(), f"new {FILES - 1}")

    def test_a_folder_moved_here_is_moved_on_koofr_as_a_folder(self):
        key = self.aligned()
        before = os.stat(self.remote / "events").st_ino
        os.rename(self.local / "events", self.local / "archive")
        code, out, err = self.cli("sync", key)
        self.assertEqual(code, 0, out + err)
        self.assertFalse((self.remote / "events").exists())
        self.assertEqual(os.stat(self.remote / "archive").st_ino, before)     # the folder itself, moved

    def test_a_rename_by_case_alone_is_done_on_koofr_first(self):
        if not _setup.case_sensitive(self.tmp):
            self.skipTest("a file system that does not tell the two names apart")
        key = self.aligned()
        before = os.stat(self.remote / "events").st_ino
        os.rename(self.local / "events", self.local / "Events")
        code, out, err = self.cli("sync", key)
        self.assertEqual(code, 0, out + err)
        self.assertEqual(sorted(p.name for p in self.remote.iterdir() if p.name.lower() == "events"), ["Events"])
        self.assertEqual(os.stat(self.remote / "Events").st_ino, before)

    def test_a_sync_that_would_remove_a_public_link_stops_and_says_so(self):
        key = self.aligned()
        asked = []

        class Linked(Engine):
            def __init__(engine, *args, **kwargs):
                super().__init__(*args, **kwargs)
                engine.koofr_links = lambda creds, mount_id: (asked.append(mount_id) or [
                    NS(id="l1", path="/test/Shared", counter=4), NS(id="l2", path="/elsewhere", counter=0)])
        patch = mock.patch.object(cli, "Engine", Linked, create=True)
        patch.start()
        self.addCleanup(patch.stop)
        shutil.rmtree(self.local / "Shared")
        code, out, err = self.cli("sync", key)
        self.assertEqual(code, 1)
        self.assertTrue(asked)
        self.assertIn("“Shared” has a public link", err)
        self.assertIn("spola sync", out)
        self.assertTrue((self.remote / "Shared/a.txt").exists())          # nothing was removed
        # past it only after the preview that names the link, and a yes
        code, out, err = self.cli("sync", key, "--force", answer="n")
        self.assertEqual(code, 1)
        self.assertIn("Shared", out)
        self.assertIn("Opened 4 times", out)
        self.assertNotIn("elsewhere", out)
        self.assertTrue((self.remote / "Shared/a.txt").exists())
        code, out, err = self.cli("sync", key, "--force")
        self.assertEqual(code, 0, out + err)
        self.assertFalse((self.remote / "Shared").exists())
        self.assertIn("The public link to “Shared” no longer works", out)

    def test_no_run_when_the_disk_is_nearly_full(self):
        key = self.aligned()
        self.addCleanup(setattr, engine_mod, "MIN_FREE_LOCAL", engine_mod.MIN_FREE_LOCAL)
        engine_mod.MIN_FREE_LOCAL = 2**62
        (self.local / "f01.txt").write_text("changed here")
        code, out, err = self.cli("sync", key)
        self.assertEqual(code, 1)
        self.assertIn("nearly full", err)
        self.assertEqual((self.remote / "f01.txt").read_text(), "1")

    @unittest.skipIf(_setup.WINDOWS, "Ctrl+C is not a signal sent to oneself there")
    def test_ctrl_c_stops_the_run_gracefully(self):
        key = self.aligned()
        drivers = []

        class Watched(cli.Driver):
            def __init__(driver, *args):
                super().__init__(*args)
                drivers.append(driver)

        def press() -> bool:
            rt = drivers[-1].engine.runtime[self.pair().id] if drivers else None
            if rt is None or not rt.transferring:
                return True
            os.kill(os.getpid(), signal.SIGINT)
            return False
        (self.local / "big.bin").write_bytes(os.urandom(300_000))
        with mock.patch.dict(os.environ, {"SPOLA_DEV_BWLIMIT": "20k"}), mock.patch.object(cli, "Driver", Watched):
            source = GLib.timeout_add(100, press)
            self.addCleanup(lambda: GLib.MainContext.default().find_source_by_id(source) and GLib.source_remove(source))
            code, out, err = self.cli("sync", key)
        self.assertEqual(code, 1)
        self.assertIn("Stopping", err)
        self.assertIsNone(drivers[-1].engine.active)
        # the next run starts clean: no lock left, nothing to repair
        code, out, err = self.cli("sync", key)
        self.assertEqual(code, 0, out + err)
        self.assertEqual((self.remote / "big.bin").stat().st_size, 300_000)

    def test_read_only_with_legacy_spola_without_a_channel(self):
        key = self.aligned()
        before = self.paths.config_file.read_bytes()
        (self.local / "f01.txt").write_text("changed here")
        with mock.patch.object(cli, "_app_running", return_value=True):
            for argv in (["add", str(self.tmp / "other"), "/other"], ["remove", key], ["align", key],
                         ["repair", key], ["sync", key], ["sync", key, "--force"], ["preview", key],
                         ["verify", key], ["logout"], ["import-koofr-desktop"]):
                code, out, err = self.cli(*argv)
                self.assertEqual(code, 1, argv)
                self.assertIn("Spola is running", err, argv)
            code, out, err = self.cli("status")
        self.assertEqual(code, 0)
        self.assertIn("/test", out)
        self.assertEqual(self.paths.config_file.read_bytes(), before)
        self.assertEqual((self.remote / "f01.txt").read_text(), "1")

    def test_remove_forgets_the_pair_and_deletes_no_file(self):
        key = self.aligned()
        code, out, err = self.cli("remove", key)
        self.assertEqual(code, 0, err)
        self.assertEqual(config.load(self.paths.config_file).pairs, [])
        self.assertTrue((self.local / "f00.txt").exists())
        self.assertTrue((self.remote / "f00.txt").exists())

    def test_the_command_line_has_no_run_of_its_own(self):
        # one preparation and one confirmation, the engine's: none here
        for name in ("BisyncRun", "bisync_args", "confirmed_max_delete", "confirmed_max_changes", "_run"):
            self.assertFalse(hasattr(cli, name), name)


if __name__ == "__main__":
    unittest.main()
