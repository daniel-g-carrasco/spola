"""The troubleshooting text of the About window, with a stand-in engine:
the shared lines of diagnostics.py with Spola's on top (MN-11), and nothing
of the user's in a text made to be pasted in a public issue (S-06)."""

import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import _setup  # noqa: F401
from spola.app import diagnostics, report
from spola.app.config import Config, Notice, Pair
from spola.app.storage import Paths


def runtime(**values):
    base = dict(status=SimpleNamespace(name="ERROR"), message="", safety="", gone="", retries=0, last_failure="",
                conflicts=[], refused=[], last_outcome=None, last_sync=0)
    return SimpleNamespace(**{**base, **values})


def engine(cfg, paths, runtimes, rclone="/no/rclone"):
    return SimpleNamespace(cfg=cfg, paths=paths, rclone=rclone, creds=None, space=None, runtime=runtimes,
                           blocked_reason=lambda: "")


class ReportTest(unittest.TestCase):
    def test_summary_and_storage(self):
        with tempfile.TemporaryDirectory() as tmp:
            paths = Paths(Path(tmp) / "config", Path(tmp) / "state", Path(tmp) / "data")
            (paths.state / "logs" / "p1").mkdir(parents=True)
            (paths.state / "logs" / "p1" / "a.jsonl").write_text("x" * 2500)
            cfg = Config(user="daniel@example.com", mount_id="m", pairs=[Pair("p1", "/h/docs", "/docs")],
                         instance_id="abcd")
            rt = runtime(message="the disk is nearly full", retries=2, conflicts=["a"],
                         last_outcome=SimpleNamespace(result=SimpleNamespace(name="FAILED"), exit_code=2,
                                                      message="boom"))
            text = report.summary(engine(cfg, paths, {"p1": rt}))
            self.assertIn("Spola ", text)
            self.assertIn("account: yes", text)
            self.assertNotIn("example.com", text)
            self.assertIn("[p1] folder-1 (outside ~) <-> folder-1 on Koofr", text)
            self.assertIn("status: ERROR 'the disk is nearly full', retries 2", text)
            self.assertIn("last run: FAILED, exit 2, 'boom'", text)
            self.assertIn("conflicts: 1", text)
            self.assertNotIn("listings", text)                     # read in the slow part, in a thread
            slow = report.storage(paths, "/no/rclone", ["p1"])
            self.assertIn("[p1] listings: none", slow)
            self.assertIn("logs: 1 files, 2.5 kB", slow)
            self.assertIn("backups: none", slow)
            self.assertIn("rclone version: ", slow)                 # not found: said, not raised

    def test_the_shared_lines_are_there(self):
        """MN-11: the lines every app of the template has come from
        diagnostics.py (whether Spola runs from the sources or built
        included), Spola's follow."""
        with tempfile.TemporaryDirectory() as tmp:
            paths = Paths(Path(tmp) / "config", Path(tmp) / "state", Path(tmp) / "data")
            cfg = Config(notices=[Notice("recovered", "config.json.damaged")])
            with mock.patch.object(report.diagnostics, "summary", wraps=diagnostics.summary) as shared, \
                    mock.patch.object(report.diagnostics, "storage", wraps=diagnostics.storage) as shared_storage:
                text = report.summary(engine(cfg, paths, {}), "GTK 4.99")
                slow = report.storage(paths, None)
            shared.assert_called_once()
            shared_storage.assert_called_once_with(paths)
            first = text.splitlines()[0]
            self.assertRegex(first, r"^Spola \S+ \((Flatpak|host|Windows)(, from the sources)?\), Python ")
            self.assertEqual(text.splitlines()[1], "GTK 4.99")
            self.assertIn("check updates True", text)
            self.assertIn("settings file: recovered config.json.damaged", text)
            self.assertIn("rclone: /no/rclone", text)
            self.assertIn("\nstate: ", slow)
            self.assertIn("\npython: ", slow)

    def test_helpers(self):
        self.assertEqual(report.human(0), "0 B")
        self.assertEqual(report.human(1500), "1.5 kB")
        self.assertEqual(report.human(73 * 10**9), "73.0 GB")
        self.assertEqual(report.human(None), "?")
        self.assertEqual(report.rclone_version(None), "not found")


class NothingOfTheUserTest(unittest.TestCase):
    """S-06, the audit's case (prove/p6.py): a customer's name in the
    folders, a file named in rclone's message, the user's name in the home."""

    def report(self, rt, pairs=(("0123456789ab", "Clienti/Acme-Spa/progetto-segreto"),)):
        """The report with the home in a temporary folder: (pair id, folder
        under the home) for each pair, its folder on Koofr of the same name."""
        with tempfile.TemporaryDirectory() as tmp:
            home = f"{tmp}/home/mario"
            paths = Paths(Path(home) / ".config" / "spola", Path(home) / ".local" / "state" / "spola",
                          Path(home) / ".local" / "share" / "spola")
            pairs = [Pair(pair_id, f"{home}/{folder}", f"/{folder}", initialized=True) for pair_id, folder in pairs]
            cfg = Config(user="mario.rossi@example.com", mount_id="m1", instance_id="a1b2c3d4", pairs=pairs)
            real = report.Redactor

            def redactor(pairs=(), home=None, user=None):
                return real(pairs, home=f"{tmp}/home/mario" if home is None else home, user="mario")

            def fill(text):
                return text.replace("HOME", home)

            rt = SimpleNamespace(**{k: fill(v) if isinstance(v, str) else v for k, v in vars(rt).items()})
            if rt.last_outcome is not None:
                rt.last_outcome = SimpleNamespace(**{**vars(rt.last_outcome),
                                                     "message": fill(rt.last_outcome.message)})
            with mock.patch.object(report, "Redactor", side_effect=redactor), \
                    mock.patch.object(report.diagnostics.sys, "executable", f"{home}/.venv/bin/python3"):
                text = report.summary(engine(cfg, paths, {pairs[0].id: rt}, rclone=f"{home}/bin/rclone"))
                text += "\n" + report.storage(paths, None, [pairs[0].id])
            self.assertNotIn(tmp, text)
            return text

    def test_no_customer_no_user_no_file_no_email(self):
        rt = runtime(message="“progetto-segreto” could not be reached",
                     last_failure="rclone: ERROR : Clienti/Acme-Spa/progetto-segreto/offerta-2026.pdf: "
                                  "Failed to copy: permission denied",
                     last_outcome=SimpleNamespace(result=SimpleNamespace(name="FAILED"), exit_code=1,
                                                  message="cannot open HOME/Clienti/Acme-Spa/progetto-segreto/"
                                                          "bozza finale.docx: busy"))
        text = self.report(rt)
        for secret in ("Acme", "Clienti", "progetto", "segreto", "mario", "offerta", "bozza", "example.com",
                       "a1b2c3d4"):
            self.assertNotIn(secret, text)
        self.assertIn("[0123456789ab] folder-1 (in ~) <-> folder-1 on Koofr", text)
        self.assertIn("settings: " + os.path.join("~", ".config", "spola", "config.json"), text)
        self.assertIn("rclone: ~/bin/rclone", text)
        self.assertIn("python: ~/.venv/bin/python3", text)
        # what happened stays
        self.assertIn("ERROR : <path>: Failed to copy: permission denied", text)
        self.assertIn("“…” could not be reached", text)
        self.assertIn("cannot open <path>", text)

    def test_folders_numbered_as_the_window_lists_them(self):
        text = self.report(runtime(message="Zeta and Alfa"), (("bbbbbbbbbbbb", "Zeta"), ("aaaaaaaaaaaa", "Alfa")))
        self.assertIn("[aaaaaaaaaaaa] folder-1", text)
        self.assertIn("[bbbbbbbbbbbb] folder-2", text)
        self.assertLess(text.index("[aaaaaaaaaaaa]"), text.index("[bbbbbbbbbbbb]"))
        self.assertNotIn("Zeta", text)

    def test_messages_keep_numbers_and_rates(self):
        redact = report.Redactor([], home="/home/mario", user="mario")
        self.assertEqual(redact.message("12 KiB/s, 3/4 done"), "12 KiB/s, 3/4 done")
        self.assertEqual(redact.message("see C:\\Users\\mario\\x.txt."), "see <path>.")
        self.assertEqual(redact.message("at https://app.koofr.net/links/abc"), "at <path>")


if __name__ == "__main__":
    unittest.main()
