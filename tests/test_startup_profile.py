#!/usr/bin/env python3
"""A start that finds its profile taken, or cannot take it, gives way and
says why (review of 2026-12-18, R5). One Spola writes in a profile at a
time: the lock of app/control.py is taken before the settings are read.
Until now a start that found it taken (a command in a terminal still at
work) or could not take it (the disk, the permissions) quit without a word:
from the desktop or at login nothing showed that Spola had not started.

The application is too large to build here (it needs the engine and a
display): its methods are run on a stand-in that holds only what they
touch, as in test_terminate.py. The real Spola given a taken profile is in
test_session_end.py (Linux)."""

import contextlib
import io
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

import _setup  # noqa: F401

try:
    import gi
    gi.require_version("Gtk", "4.0")
    gi.require_version("Adw", "1")
    from gi.repository import GLib
    from spola.gui import application
except (ImportError, ValueError):
    raise unittest.SkipTest("GTK 4 and libadwaita") from None

import spola.app  # noqa: E402
from spola import APP_ID, APP_NAME, SLUG  # noqa: E402
from spola.app import control  # noqa: E402
from spola.app.runner import PairBusy  # noqa: E402
from spola.app.storage import Paths  # noqa: E402


def stand_in(tell=None):
    app = types.SimpleNamespace(tray=None, told=[], _profile=None, get_dbus_connection=lambda: None)
    app._tell = tell or (lambda message, title=APP_NAME: app.told.append(message))
    app._take_profile = types.MethodType(application.SpolaApp._take_profile, app)
    return app


class TakeProfileTest(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.paths = Paths(root / "config", root / "state", root / "data")

    def take(self, app):
        said = io.StringIO()
        with contextlib.redirect_stderr(said):
            taken = app._take_profile(self.paths)
        return taken, said.getvalue()

    def test_a_free_profile_is_taken_and_kept_and_nothing_is_said(self):
        app = stand_in()
        taken, said = self.take(app)
        self.addCleanup(lambda: app._profile.__exit__(None, None, None))
        self.assertTrue(taken)
        self.assertEqual((app.told, said), ([], ""))
        with self.assertRaises(PairBusy), control.owner(self.paths):       # one writer: nobody else gets it
            self.fail("two owners")

    def test_a_profile_in_use_makes_the_start_give_way_and_say_so(self):
        app = stand_in()
        with control.owner(self.paths):
            taken, said = self.take(app)
            self.assertFalse(taken)
            self.assertIsNone(app._profile)         # nothing of its own to release at the end
            # the owner keeps the profile: the start did not take it from them
            with self.assertRaises(PairBusy), control.owner(self.paths):
                self.fail("two owners")
        self.assertEqual(len(app.told), 1)
        self.assertIn("already working on this profile", app.told[0])
        self.assertIn("spola: taking the profile: PairBusy", said.splitlines())
        self.assertIn("spola: " + app.told[0], said.splitlines())      # in a terminal too, and in errors.log
        self.assertNotIn(str(self.paths.config), said)

    def test_a_lock_that_cannot_be_taken_is_not_taken_for_a_busy_profile(self):
        app = stand_in()
        marker = str(self.paths.config / "owner.lock")
        with mock.patch.object(control, "take_pair_lock", side_effect=PermissionError(13, "denied", marker)):
            taken, said = self.take(app)
        self.assertFalse(taken)
        self.assertIsNone(app._profile)
        self.assertEqual(len(app.told), 1)
        self.assertIn("could not start", app.told[0])
        self.assertNotIn("already working", app.told[0])
        self.assertIn("spola: taking the profile: PermissionError", said.splitlines())
        # what failed is in the log by its kind: no path, no words of the system
        self.assertNotIn("owner.lock", said)
        self.assertNotIn("denied", said)
        self.assertNotIn("owner.lock", app.told[0])

    def test_a_notification_that_fails_does_not_keep_spola_from_giving_way(self):
        def broken(message, title=APP_NAME):
            raise GLib.Error("The connection is closed")
        app = stand_in(broken)
        with control.owner(self.paths):
            taken, said = self.take(app)
        self.assertFalse(taken)
        self.assertIn("spola: saying why Spola did not start: Error", said.splitlines())
        self.assertIn("already working on this profile", said)      # the terminal and errors.log still have it


class TellBeforeTheTrayTest(unittest.TestCase):
    def test_windows_shows_a_toast_of_its_own_before_the_tray_icon_is_there(self):
        """On Windows the notifications are the tray icon's, which a start
        that gives way never makes: the same toasts, asked directly, with
        the app's identity and without touching its icon in the registry."""
        toasts = mock.Mock()
        app = types.SimpleNamespace(tray=None)
        with mock.patch.object(application, "WINDOWS", True), \
                mock.patch.dict(sys.modules, {"spola.app.wintoast": toasts}), \
                mock.patch.object(spola.app, "wintoast", toasts, create=True):
            application.SpolaApp._tell(app, "why")
        toasts.register_app.assert_called_once_with(APP_ID, APP_NAME)
        toasts.Toasts.assert_called_once_with(APP_ID, SLUG)
        toasts.Toasts.return_value.show.assert_called_once_with(APP_NAME, "why")

    def test_with_the_tray_icon_the_notification_is_the_icons(self):
        app = types.SimpleNamespace(tray=mock.Mock())
        with mock.patch.object(application, "WINDOWS", True):
            application.SpolaApp._tell(app, "why")
        app.tray.notify.assert_called_once_with(APP_NAME, "why")


if __name__ == "__main__":
    unittest.main()
