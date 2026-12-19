"""The local channel, the command grammar and the owner's actual engine."""
import contextlib
import io
import json
import os
import secrets
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

import _setup  # noqa: F401
from gi.repository import GLib

from spola import cli
from spola.app import (account, commands, config, control, engine, preferences, preflight, services,
                       sharing, trash)
from spola.app.runner import PairBusy


class Commands(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.local, self.remote = self.home / "library", self.home / "remote"
        self.local.mkdir()
        self.remote.mkdir()
        env = dict(SPOLA_DEV_REMOTE=str(self.remote), PYTHONPATH=str(Path(__file__).resolve().parents[1] / "src"))
        for key in ("CONFIG", "STATE", "CACHE", "DATA"):
            env[f"XDG_{key}_HOME"] = str(self.home / key)
        self.enterContext(mock.patch.dict(os.environ, env))
        self.paths = services.app_paths()
        self.pair = config.Pair("0123456789ab", str(self.local), "/library", initialized=True)
        self.cfg = config.Config(pairs=[self.pair])
        self.e = engine.Engine(self.paths, self.cfg)
        self.e.watch_folders = False
        self.e.creds = account.Credentials("dev", "")
        self.rt = self.e.runtime[self.pair.id]
        self.rt.status = engine.Status.OK
        self.enterContext(mock.patch.object(cli, "_app_running", return_value=False))
        self.enterContext(mock.patch.object(preflight, "home_dir", return_value=str(self.home)))

    def invoke(self, *args, error=False):
        a = cli.parse([*args, "--json"])
        command = commands.Command(self.e, vars(a), live=True)
        command.guard(command.start)
        self.spin(command.result.done)
        result = command.result.result()
        self.assertEqual(bool(result.get("error")), error, result)
        return json.loads(json.dumps(result))

    def spin(self, done):
        end = time.monotonic() + 15
        while not done():
            self.assertLess(time.monotonic(), end)
            GLib.MainContext.default().iteration(False)
            time.sleep(.005)

    def test_another_process_uses_the_locked_profile(self):
        with control.owner(self.paths):
            with self.assertRaises(PairBusy), control.owner(self.paths):
                self.fail("two owners")
            server = control.Server(self.paths, lambda data: commands.serve(self.e, data))
            try:
                def run(*args):
                    with subprocess.Popen([sys.executable, "-m", "spola", *args, "--json"],
                                          stdout=subprocess.PIPE, stderr=subprocess.PIPE) as proc:
                        self.spin(lambda: proc.poll() is not None)
                        out, err = proc.communicate()
                        self.assertEqual(proc.returncode, 0, (out, err))
                        return json.loads(out)
                # The engine is in memory only. An accidental second engine
                # loading the file cannot know this pair.
                self.assertTrue(run("status", "library")["live"])
                self.assertTrue(run("exclusions", "library", "add", "- /games/**")["changed"])
                self.assertEqual(self.rt.status, engine.Status.NEEDS_REPAIR)
                self.assertEqual(run("status", self.pair.id)["pairs"][0]["status"], "needs_repair")
                run("settings", "upload_limit_kb", "123")
                self.assertEqual(self.cfg.upload_limit_kb, 123)
            finally:
                server.close()
        self.assertTrue(config.load(self.paths.config_file).pairs[0].needs_realign)

    def test_unexpected_errors_are_private_across_every_command_boundary(self):
        marker = secrets.token_urlsafe()
        self.e.dev_remote = None
        log, out = io.StringIO(), io.StringIO()
        with contextlib.redirect_stderr(log), contextlib.redirect_stdout(out):
            with mock.patch.object(commands, "describe", side_effect=ValueError(marker)):
                guarded = self.invoke("status", "library", error=True)
            with mock.patch.object(sharing, "Client") as client:
                client.return_value.load.side_effect = RuntimeError(marker)
                worker = self.invoke("sharing", "library", "list", error=True)
            with control.owner(self.paths):
                server = control.Server(self.paths, mock.Mock(side_effect=OSError(marker)))
                try:
                    remote = control.request(self.paths, {"command": "status"})
                finally:
                    server.close()
            with mock.patch.object(cli, "run", side_effect=Exception(marker)):
                self.assertEqual(cli.main(["status", "--json"]), 1)
            with mock.patch.object(config, "save", side_effect=OSError(marker)):
                failed = self.invoke("settings", "upload_limit_kb", "123", error=True)
        for response in (guarded, worker, remote, json.loads(out.getvalue())):
            self.assertEqual(response["error_code"], "command_failed")
            self.assertNotIn(marker, str(response))
        self.assertNotIn(marker, str(failed))
        # the log has the label and the kind of each failure, straight from
        # complain: no text of the error, no traceback, nothing of the request
        said = log.getvalue().splitlines()
        for kind in ("ValueError", "RuntimeError", "OSError", "Exception"):
            self.assertIn(f"spola: command_failed: {kind}", said)
        self.assertIn("spola: saving the settings: OSError", said)
        self.assertNotIn("Traceback", log.getvalue())
        self.assertNotIn(marker, log.getvalue())
        invalid = self.invoke("settings", "pause_on_metered", "42", error=True)
        self.assertIn("true, false", invalid["error"])
        self.assertNotIn("error_code", invalid)

    def test_json_syntax_error_and_windows_startup_target(self):
        with contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(cli.main(["--json", "exclusions"]), 1)
        self.assertIn("error", json.loads(out.getvalue()))
        with mock.patch.object(sys, "frozen", True, create=True), \
                mock.patch.object(sys, "executable", str(self.home / "Spola-cli.exe")):
            self.assertEqual(preferences.autostart.windows_command(), f'"{self.home / "Spola.exe"}" --background')

    def test_changed_rules_prevent_listing_recovery_even_from_the_window(self):
        with mock.patch.object(commands.jobs, "kept_listings", return_value=[("old", 123)]), \
                mock.patch.object(commands.jobs, "restore_listings") as restore:
            self.assertTrue(self.invoke("listings", "library")["listings"])
            self.invoke("exclusions", "library", "add", "- /games/**")
            self.assertFalse(self.invoke("listings", "library")["listings"])
            self.invoke("recover", "library", "old", error=True)
            self.assertFalse(self.e.restore_listings(self.pair.id, "old"))
            restore.assert_not_called()

    def test_unreachable_owner_never_writes(self):
        with control.owner(self.paths), contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(cli.main(["pause-all", "--json"]), 1)
        self.assertIn("error", json.loads(out.getvalue()))
        self.assertFalse(self.paths.config_file.exists())

    def test_offline_filters_and_selectors(self):
        config.save(self.cfg, self.paths.config_file)

        def run(*args):
            with contextlib.redirect_stdout(io.StringIO()) as out:
                self.assertEqual(cli.main(["--json", *args]), 0, out.getvalue())
            return json.loads(out.getvalue())
        old = run("exclusions", self.pair.id)["text"]
        self.assertTrue(run("exclusions", "library", "add", "- /games/**")["changed"])
        self.assertFalse(run("exclusions", str(self.local), "add", "- /games/**")["changed"])
        self.assertEqual(run("status")["pairs"][0]["status"], "needs_repair")
        self.assertEqual(run("exclusions", "library", "remove", "- /games/**")["text"], old)
        self.assertEqual(run("exclusions", "library", "replace", "- other")["rules"], ["- other"])
        self.cfg.pairs.append(config.Pair("123456789abc", str(self.home / "other" / "library"), "/other"))
        with self.assertRaises(ValueError):
            commands.select(self.cfg, "library")

    def test_settings_validate_and_apply(self):
        with mock.patch.object(self.e, "conditions_changed") as changed, \
                mock.patch.object(preferences.autostart, "apply") as startup, \
                mock.patch.object(preferences.file_managers, "install"), \
                mock.patch.object(self.e, "sync_all", return_value="") as sync:
            for name, spec in preferences.GENERAL.items():
                value = str(spec.limits[1] if spec.limits else spec.choices[-1] if spec.choices else "true")
                self.invoke("settings", name, value)
            changed.assert_called()
            startup.assert_called()
            self.invoke("pause-all")
            self.assertTrue(self.cfg.paused_all)
            self.invoke("resume-all")
            self.assertFalse(self.cfg.paused_all)
            self.invoke("sync-all")
            sync.assert_called_with("manual")
        self.invoke("settings", "user", "other", error=True)
        self.invoke("settings", "pause_on_metered", "42", error=True)
        self.invoke("settings", "--pair", "library", "max_delete_percent", "101", error=True)
        self.invoke("settings", "--pair", "library", "max_delete_percent", "5")
        self.invoke("settings", "--pair", "library", "conflict_rule", "koofr")
        self.assertEqual(self.invoke("settings", "--pair", "library")["conflict_rule"], "koofr")
        self.invoke("pause", self.pair.id)
        self.assertTrue(self.pair.paused)
        with mock.patch.object(self.e, "request_sync"):
            self.invoke("resume", str(self.local))
        self.assertFalse(self.pair.paused)

    def test_network_notification_cannot_start_a_sync_during_an_offline_command(self):
        with mock.patch.object(self.e, "blocked_reason", return_value=""), mock.patch.object(self.e, "sync_all") as sync:
            self.e._on_conditions()
            sync.assert_not_called()
            self.e.watch_folders = True
            try:
                self.e._on_conditions()
                sync.assert_called_once_with("conditions")
            finally:
                self.e.watch_folders = False

    def test_retention_rechecks_exact_backup_identities(self):
        pair = self.pair.id
        root = self.paths.backup_dir(pair)
        run = root / "20200101-000000"
        run.mkdir(parents=True)
        (run / "first").write_bytes(b"same")
        removed = self.paths.backup_dir("removed") / run.name
        removed.mkdir(parents=True)
        with mock.patch.object(self.e, "prune_now") as prune:
            args = ("settings", "backup_days", "1")
            with self.assertRaises(ValueError):
                preferences.apply(self.e, "backup_days", 1)
            preview = self.invoke(*args)
            self.assertEqual(preview["preview"]["runs"], 2)
            (run / "first").rename(run / "second")
            self.invoke(*args, "--confirm", preview["confirm"], error=True)
            prune.assert_not_called()
            self.assertGreater(self.cfg.backup_days, 1)
            preview = self.invoke(*args)
            run = run.rename(root / "20200102-000000")
            self.invoke(*args, "--confirm", preview["confirm"], error=True)
            prune.assert_not_called()
            before = self.cfg.backup_days
            code = self.invoke(*args)["confirm"]
            with mock.patch.object(config, "save", side_effect=OSError()), contextlib.redirect_stderr(io.StringIO()):
                self.invoke(*args, "--confirm", code, error=True)
            prune.assert_not_called()
            self.assertEqual(self.cfg.backup_days, before)
            self.invoke(*args, "--confirm", self.invoke(*args)["confirm"])
            prune.assert_called_once()
            plan = prune.call_args.args[0]
        # A late change between confirmation and actual cleanup is not approved.
        (run / "second").rename(run / "third")
        added = root / "20200103-000000"
        added.mkdir()
        self.e._prune_backups(plan)
        self.assertTrue((run / "third").is_file())
        self.assertTrue(added.is_dir())
        self.assertFalse(removed.exists())

    def test_review_is_bound_to_the_new_dry_run(self):
        p = self.pair
        result = engine.Outcome(engine.Result.OK, 0)
        result.plan.delete_remote = ["a"]

        def preview(pid, mode, force, callback, refresh):
            kept = self.rt.preview = engine.Preview(mode, force, "preview", outcome=result, finished=time.time())
            GLib.idle_add(callback, result, "")
            return kept

        with mock.patch.object(self.e, "preview", side_effect=preview) as dry, \
                mock.patch.object(self.e, "confirm", side_effect=lambda pid, mode, force, cb: cb(result, "")) as real:
            code = self.invoke("preview", p.id, "--force")["confirm"]
            self.invoke("repair", p.id, "--confirm", code, error=True)
            result.plan.delete_remote = ["b"]
            self.invoke("sync", p.id, "--force", "--confirm", code, error=True)
            self.assertTrue(dry.call_args.kwargs["refresh"])
            real.assert_not_called()
            code = self.invoke("preview", p.id, "--force")["confirm"]
            self.invoke("sync", p.id, "--force", "--confirm", code)
            self.invoke("sync", p.id, "--force", "--confirm", code, error=True)
            real.assert_called_once()
            result.plan.errors.append("incomplete")
            self.assertNotIn("confirm", self.invoke("preview", p.id, "--force", error=True))

    def test_expired_code_and_changed_exclusions(self):
        with mock.patch.object(commands.time, "time", return_value=1):
            code = commands.receipt(self.paths, self.pair.id, ["x"], None)
        with self.assertRaises(ValueError):
            commands.receipt(self.paths, self.pair.id, ["x"], code)
        code = commands.receipt(self.paths, self.pair.id, ["x"], None)
        with self.assertRaises(ValueError):
            commands.receipt(self.paths, self.pair.id, ["y"], code)

    def test_information_and_actions(self):
        p = self.pair.id
        self.rt.last_failure = "problem"
        self.assertEqual(self.invoke("status", p)["pairs"][0]["last_error"], "problem")
        self.assertIn("recent", self.invoke("activity"))
        self.assertIsNone(self.invoke("log", p)["path"])
        self.assertEqual(self.invoke("conflicts", p)["conflicts"], [])
        self.invoke("resolve", p, "local", "--all", error=True)
        self.assertEqual(self.invoke("unsynced", p)["files"], [])
        self.invoke("rename", p, "--all", error=True)
        self.assertEqual(self.invoke("versions", p)["versions"], [])
        self.invoke("restore", p, "unknown", error=True)
        self.invoke("stop", p)
        self.invoke("cancel-preview", p)
        self.invoke("cancel-restore", p)
        self.invoke("listings", p)
        self.invoke("recover", p, "../anything", error=True)
        self.invoke("folders", "/test", "--create")
        self.assertIn("test", self.invoke("folders")["folders"])
        with mock.patch.object(self.e, "make_koofr_folder", side_effect=lambda pid, cb: cb("")):
            self.invoke("mkdir", p)
        with mock.patch.object(commands.report, "storage", return_value="files"):
            self.assertEqual(self.invoke("diagnostics")["storage"], "files")
        with mock.patch.object(preflight, "koofr_desktop_state", return_value=preflight.KoofrDesktopState(False, False)):
            self.invoke("koofr-desktop")
            self.invoke("import-koofr-desktop", "--config", str(self.home / "missing"))
        self.e.app = mock.Mock()
        for argv in (["show", "preferences"], ["show", "review", "--pair", p], ["open", p],
                     ["share", p], ["quit"]):
            self.assertTrue(self.invoke(*argv)["accepted"])
            self.e.app.command_action.assert_called()
        with mock.patch("spola.WINDOWS", True):
            self.e.app.check_updates.side_effect = lambda **kw: kw["reply"](version="test")
            self.assertEqual(self.invoke("check-updates")["version"], "test")
        for c in ("login", "quota", "logout"):
            with mock.patch("sys.stdin", io.StringIO("fake\n")):
                self.invoke(c, *(["--user", "test", "--password-stdin"] if c == "login" else []), error=True)

    def test_real_renames_and_conflicts(self):
        p = self.pair.id
        self.pair.root_dev, self.pair.root_ino = preflight.root_identity(str(self.local))
        preflight.claim_root(self.pair)
        with mock.patch.object(self.e, "request_sync"), mock.patch.object(self.e, "refresh_versions"):
            refused = "play\U0001f381.txt"
            (self.local / refused).write_text("private")
            suggested = self.invoke("unsynced", p)["files"][0]["suggested"]
            self.assertEqual(self.invoke("rename", p, "--path", refused)["renamed"], 1)
            self.assertEqual((self.local / suggested).read_text(), "private")
            for side in ("local", "koofr"):
                path = f"doc.conflict-{side}-2026-10-10-1.odt"
                (self.local / path).write_text(side)
                self.rt.conflicts.append(path)
            self.assertEqual(self.invoke("conflicts", p)["conflicts"][0]["original"], "doc.odt")
            self.assertEqual(self.invoke("resolve", p, "local", "--path", "doc.odt")["resolved"], 1)
            self.assertEqual((self.local / "doc.odt").read_text(), "local")
            copies = self.invoke("versions", p)["versions"]
            self.assertTrue(copies)
            self.e.app = mock.Mock()
            self.invoke("versions", p, "--open", copies[0]["id"])
            self.e.app.show_kept_copy.assert_called_once()
            result = self.invoke("restore", p, copies[0]["id"])
            self.assertEqual((self.local / result["path"]).read_text(), "koofr")

    def test_login_and_logout_with_fake_store(self):
        self.e.dev_remote = None
        quota = account.Quota(100, 25, 75)
        with mock.patch.object(account, "forget_password") as clear, mock.patch.object(account, "login", return_value=(
                account.Credentials("dev", ""), "m", quota)), mock.patch.object(account, "check", return_value=quota), \
                mock.patch("sys.stdin", io.StringIO("secret\n")):
            out = self.invoke("login", "--user", "dev", "--password-stdin")
            self.assertNotIn("secret", str(out))
            self.assertEqual(self.invoke("quota")["free"], 75)
            self.invoke("logout")
            self.assertIsNone(self.e.creds)
            clear.assert_called_once_with("dev")

    def test_trash_scope(self):
        self.rt.status = engine.Status.OK
        self.e.trash_read.read_at = time.time()
        self.e.trash_read.entries = [trash.Entry("", "/library/one", 4, 12), trash.Entry("", "/other/two", 6, 12)]
        self.assertEqual(len(self.invoke("trash", "library")["entries"]), 1)
        self.invoke("restore-trash", "library", "12", "/other/two", error=True)
        with mock.patch.object(self.e, "restore_from_trash", side_effect=lambda p, files, progress, done:
                               done(trash.Result(restored=len(files)), 0, "") or True):
            self.assertEqual(self.invoke("restore-trash", "library", "12", "/library/one")["restored"]["restored"], 1)

    def test_sharing_discards_late_links_and_stops_before_writing(self):
        self.e.dev_remote = None
        self.e.app = mock.Mock()
        client = mock.Mock()
        state = sharing.Snapshot(link=sharing.Link(id="link", url="https://example.org"))

        def pending(_path):
            # The worker is done, but the result has not reached the main loop.
            GLib.idle_add(lambda: setattr(self.e.cfg, "mount_id", "another"))
            return state

        with mock.patch.object(sharing, "Client", return_value=client):
            client.load.side_effect = pending
            result = self.invoke("copy-link", "library", error=True)
            self.assertNotIn("url", result)
            self.e.app.copy_share_url.assert_not_called()

            def changed(_path):
                self.e.login_serial += 1
                return state
            client.load.side_effect = changed
            self.invoke("sharing", "library", "revoke", error=True)
            client.revoke_links.assert_not_called()

        session = sharing.Session(self.e)
        bound = session.client()
        self.e.creds = account.Credentials("other", "")
        with mock.patch.object(sharing, "_open") as network:
            with self.assertRaises(sharing.SharingError):
                bound.load("/library")
            network.assert_not_called()

    def test_sharing_does_not_disclose_passwords(self):
        self.e.dev_remote = None
        client = mock.Mock()
        password = secrets.token_urlsafe()
        link = sharing.Link(id="link", url="https://example.org", password=password)
        client.load.return_value = sharing.Snapshot(link=link, can_invite=True, access=sharing.Access(
            can_manage=True, members=(sharing.Member(id="test"),)))
        client.create_link.return_value = client.update_link.return_value = link
        with mock.patch.object(sharing, "Client", return_value=client):
            for action in ("list", "create", "edit", "revoke", "invite", "update", "remove"):
                out = self.invoke("sharing", "library", action, "--member", "test", "--role", "viewer",
                                  "--email", "test@example.org")
                self.assertNotIn(password, str(out))
            client.remove_member.assert_called_once()
            self.assertEqual(self.invoke("copy-link", "library")["url"], link.url)
