#!/usr/bin/env python3
"""The end of the session on Linux, with the real Spola: started in a child
process on a session bus of its own, with its tray icon on that bus, it
quits in a hurry and with exit code 0 on SIGTERM (what systemd sends at the
logout) and when its session bus goes away (GDBus raises SIGTERM then).
Without the watch registered in do_startup SIGTERM kills it (exit -15) and
the test fails: test_terminate.py calls the handler by hand and would not
see the watch gone (maintenance audit of 2026-12-06, MN-04). The method is
the model's (gtk/template/tests/test_session_end.py). The same real Spola
shows that a click on its tray icon brings the window forward with the
activation token the panel gave for the click: on Wayland (Umbriel) the
window comes forward only with one."""

import json
import os
import select
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

import _setup

if _setup.WINDOWS:
    raise unittest.SkipTest("SIGTERM and the session bus: Linux")
try:
    import gi
    gi.require_version("Gtk", "4.0")
    gi.require_version("Adw", "1")
    gi.require_version("Gdk", "4.0")
    from gi.repository import Gdk, Gio, GLib, Gtk  # noqa: F401
except (ImportError, ValueError):
    raise unittest.SkipTest("GTK 4 and libadwaita") from None
if Gdk.Display.get_default() is None:
    raise unittest.SkipTest("no display")

from spola.app import config, services  # noqa: E402
from spola.gui.tray import ITEM_PATH  # noqa: E402

HERE = Path(__file__).resolve().parent

# the child: the real application, which says when its window is up, how it
# quits, whether the window kept its size, and its exit code
CHILD = """
import sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
from spola import SLUG, TEXTDOMAIN, i18n
i18n.setup(TEXTDOMAIN, Path(sys.argv[2]), "en")
from spola.app import log
log.setup(SLUG)
from spola.gui import application as app_mod


class Watched(app_mod.SpolaApp):
    def do_activate(self):
        app_mod.SpolaApp.do_activate(self)
        if getattr(self, "told", False):
            print("activated", flush=True)
            return
        self.told = True
        startup_id = self.window.set_startup_id

        def told_startup_id(token):
            print("startup id", token, flush=True)
            startup_id(token)
        self.window.set_startup_id = told_startup_id
        print("ready", self.get_dbus_connection().get_unique_name() if self.tray is not None else "no tray",
              flush=True)

    def _quit(self, hurry=False):
        print("quit in a hurry" if hurry else "quit", flush=True)
        app_mod.SpolaApp._quit(self, hurry)


app = Watched()
code = app.run([sys.argv[0]])
print("state kept", app.window is not None and app.window._state_file.is_file(), flush=True)
print("exit", code, flush=True)
"""

BUS_CONFIG = """<!DOCTYPE busconfig PUBLIC "-//freedesktop//DTD D-Bus Bus Configuration 1.0//EN"
 "http://www.freedesktop.org/standards/dbus/1.0/busconfig.dtd">
<busconfig>
  <type>session</type>
  <listen>unix:dir={folder}</listen>
  <policy context="default">
    <allow send_destination="*" eavesdrop="true"/>
    <allow eavesdrop="true"/>
    <allow own="*"/>
  </policy>
</busconfig>
"""


class RealSpolaCase(unittest.TestCase):
    """The real Spola in a child process, on a session bus of the test's
    own, with its window up and its tray icon on that bus (STARTS False:
    the bus and the folders only, for a test that starts Spola itself)."""

    STARTS = True

    def setUp(self):
        daemon = shutil.which("dbus-daemon")
        if daemon is None:
            self.skipTest("no dbus-daemon for a session bus of the test's own")
        tmp = tempfile.TemporaryDirectory(prefix="spola-session-end-")
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        # a bus that starts no service: the session's own would start the
        # desktop's portals, which outlive the test (and the user's Spola
        # is on the user's bus: this one is another, with no keyring either)
        conf = self.tmp / "bus.conf"
        conf.write_text(BUS_CONFIG.format(folder=self.tmp), encoding="utf-8")
        self.bus = subprocess.Popen([daemon, f"--config-file={conf}", "--nofork", "--print-address=1"],
                                    stdout=subprocess.PIPE, text=True)
        self.addCleanup(self._end, self.bus)
        address = self._line(self.bus, 10)
        self.assertTrue(address.startswith("unix:"), address)
        # every folder of its own, HOME too; a local folder as Koofr; no
        # start at login written, the tray icon on (it is on the bus that goes)
        env = {**os.environ, "DBUS_SESSION_BUS_ADDRESS": address.strip(), "HOME": str(self.tmp / "home"),
               "SPOLA_DEV_REMOTE": str(self.tmp / "remote"), "SPOLA_DEV_USER": "me@example.com"}
        for name in ("CONFIG", "STATE", "DATA", "CACHE"):
            env[f"XDG_{name}_HOME"] = str(self.tmp / name.lower())
        (self.tmp / "remote").mkdir()
        # (no pause for the computer's own state: on a laptop in power saver
        # mode or on a metered network the folder of RunningCommandsTest
        # stayed "paused" and the test failed for where it ran)
        config.save(config.Config(autostart=False, tray_icon=True, pause_on_metered=False,
                                  pause_on_power_saver=False), services.app_paths(env).config_file)
        self.env = env
        if not self.STARTS:
            return
        self.app = subprocess.Popen([sys.executable, "-c", CHILD, str(_setup.ROOT / "src"), str(_setup.ROOT)],
                                    env=env, cwd=self.tmp, stdout=subprocess.PIPE, text=True)
        self.addCleanup(self._end, self.app)
        ready = self._line(self.app, 60).split()
        self.assertEqual(ready[:1], ["ready"], ready)
        self.assertNotEqual(ready[1:], ["no", "tray"])
        self.address, self.app_name = address.strip(), ready[1]

    @staticmethod
    def _end(process) -> None:
        if process.poll() is None:
            process.kill()
            process.wait(10)
        process.stdout.close()

    @staticmethod
    def _line(process, timeout: float) -> str:
        """The next line the process prints, or why there is none. Read from
        the pipe with os.read and kept in `process.unread`: readline() would
        take two lines printed together into the file's own buffer, where
        select() no longer sees the second."""
        unread = getattr(process, "unread", b"")
        end = time.monotonic() + timeout
        while b"\n" not in unread and time.monotonic() < end:
            ready, _, _ = select.select([process.stdout], [], [], 0.2)
            if ready:
                chunk = os.read(process.stdout.fileno(), 4096)
                if not chunk:
                    break
                unread += chunk
            elif process.poll() is not None:
                break
        line, newline, process.unread = unread.partition(b"\n")
        if newline:
            return line.decode() + "\n"
        process.unread = unread
        return f"ended with {process.returncode}" if process.poll() is not None else "no answer"

    @staticmethod
    def _rest(process, timeout: float) -> str:
        """All the process prints from here to its end, the part _line has
        read and not given included."""
        out, _ = process.communicate(timeout=timeout)
        return getattr(process, "unread", b"").decode() + out


@unittest.skipUnless(_setup.rclone_binary(), "rclone not installed")
class RunningCommandsTest(RealSpolaCase):
    def command(self, *args, succeeds=True):
        env = dict(self.env, PYTHONPATH=str(_setup.ROOT / "src"), SPOLA_RCLONE=_setup.rclone_binary())
        proc = subprocess.run([sys.executable, "-m", "spola", *args, "--json"], env=env, cwd=self.tmp,
                              capture_output=True, timeout=90)
        self.assertEqual(proc.returncode, 0 if succeeds else 1, (proc.stdout, proc.stderr))
        return json.loads(proc.stdout)

    def test_library_exclusion_and_repair_in_the_running_app(self):
        local = self.tmp / "home" / "library"
        local.mkdir(parents=True)
        (local / "readme").write_text("first")
        remote = self.tmp / "remote" / "library"
        remote.mkdir()
        self.assertTrue(self.command("status")["live"])
        pid = self.command("add", str(local), "/library")["id"]
        code = self.command("preview", pid)["confirm"]
        self.command("align", pid, "--confirm", code)
        self.assertEqual((remote / "readme").read_text(), "first")
        self.wait_for_ok(pid)
        self.command("exclusions", "library", "add", "- /games/**")
        self.assertEqual(self.command("status", str(local))["pairs"][0]["status"], "needs_repair")
        (local / "games").mkdir()
        (local / "games" / "private").write_text("never upload")
        code = self.command("preview", pid)["confirm"]
        (remote / "added").write_text("since the preview")
        self.command("repair", pid, "--confirm", code, succeeds=False)
        self.assertFalse((local / "added").exists())
        plan = self.command("preview", pid)
        self.assertIn("added", plan["plan"]["download"])
        self.command("repair", pid, "--confirm", plan["confirm"])
        self.wait_for_ok(pid)
        self.assertEqual((local / "added").read_text(), "since the preview")
        self.assertFalse((remote / "games" / "private").exists())
        self.command("quit")
        self.assertEqual(self.app.wait(timeout=30), 0)

    def wait_for_ok(self, pid):
        end = time.monotonic() + 30
        while True:
            state = self.command("status", pid)["pairs"][0]
            if state["status"] == "ok" and not (state["preview"] or {}).get("running"):
                return
            self.assertLess(time.monotonic(), end, state)
            time.sleep(.2)


class SessionEndTest(RealSpolaCase):
    def _quit_in_a_hurry(self) -> None:
        try:
            out = self._rest(self.app, 30)
        except subprocess.TimeoutExpired:
            self.fail("Spola did not quit")
        self.assertEqual(self.app.returncode, 0, f"killed or failed: {self.app.returncode}\n{out}")
        self.assertEqual(out.splitlines()[:1], ["quit in a hurry"], out)
        self.assertEqual(out.splitlines()[-2:], ["state kept True", "exit 0"], out)

    def test_sigterm_at_the_end_of_the_session_quits_in_a_hurry(self):
        os.kill(self.app.pid, signal.SIGTERM)
        self._quit_in_a_hurry()

    def test_a_session_bus_that_goes_away_does_not_stop_the_way_out(self):
        self.bus.terminate()
        self.bus.wait(10)
        self._quit_in_a_hurry()


class TakenProfileTest(RealSpolaCase):
    """The real Spola started while its profile has an owner (here the test,
    as a command in a terminal with an engine of its own would be): it gives
    way with exit code 1, says why and leaves the owner its profile. It used
    to quit without a word (review of 2026-12-18, R5)."""

    STARTS = False

    def test_a_start_on_a_taken_profile_gives_way_and_says_why(self):
        from spola.app import control
        from spola.app.runner import PairBusy
        paths = services.app_paths(self.env)
        before = paths.config_file.read_bytes()
        with control.owner(paths):
            app = subprocess.run([sys.executable, "-c", CHILD, str(_setup.ROOT / "src"), str(_setup.ROOT)],
                                 env=self.env, cwd=self.tmp, capture_output=True, text=True, timeout=60)
            # the owner still has the profile
            with self.assertRaises(PairBusy), control.owner(paths):
                self.fail("two owners")
        said = app.stderr.splitlines()
        self.assertEqual(app.stdout.splitlines(), ["state kept False", "exit 1"], (app.stdout, app.stderr))
        self.assertIn("spola: taking the profile: PairBusy", said)
        self.assertTrue([line for line in said if "already working on this profile" in line], app.stderr)
        self.assertEqual(paths.config_file.read_bytes(), before)        # nothing loaded, nothing written
        self.assertFalse((paths.config / "control.json").exists())      # no channel of a Spola that is not there


class TrayClickTest(RealSpolaCase):
    def test_a_click_on_the_icon_brings_the_window_forward_with_the_panels_token(self):
        panel = Gio.DBusConnection.new_for_address_sync(
            self.address, Gio.DBusConnectionFlags.AUTHENTICATION_CLIENT
            | Gio.DBusConnectionFlags.MESSAGE_BUS_CONNECTION, None, None)
        self.addCleanup(panel.close_sync, None)

        def item(method: str, params: GLib.Variant) -> None:
            panel.call_sync(self.app_name, ITEM_PATH, "org.kde.StatusNotifierItem", method, params, None,
                            Gio.DBusCallFlags.NONE, 5000, None)
        item("ProvideXdgActivationToken", GLib.Variant("(s)", ("token-of-the-click",)))
        item("Activate", GLib.Variant("(ii)", (0, 0)))
        self.assertEqual(self._line(self.app, 20).strip(), "startup id token-of-the-click")
        self.assertEqual(self._line(self.app, 20).strip(), "activated")
        # a panel that gives none (Noctalia, 2026-11): the window all the same
        item("Activate", GLib.Variant("(ii)", (0, 0)))
        self.assertEqual(self._line(self.app, 20).strip(), "activated")
        os.kill(self.app.pid, signal.SIGTERM)
        out = self._rest(self.app, 30)
        self.assertEqual(self.app.returncode, 0, out)


if __name__ == "__main__":
    unittest.main()
