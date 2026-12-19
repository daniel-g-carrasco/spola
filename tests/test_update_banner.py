#!/usr/bin/env python3
"""A newer version is a banner in the window for as long as the window is
there, also when it was found while Spola had no window (in the tray); the
dialog opens only when asked for; a notification when the window is not in
front; nothing while a sync runs, offered when it is over. A check made by
itself comes every 4 hours at most. The window and the application are too large to build here (they
need the engine): their two methods are run on stand-ins that hold only
what the methods touch."""

import datetime
import locale
import types
import unittest
from unittest import mock

import _setup  # noqa: F401

_before = locale.setlocale(locale.LC_ALL)
try:
    import gi
    gi.require_version("Gtk", "4.0")
    gi.require_version("Adw", "1")
    from gi.repository import Adw, Gdk
except (ImportError, ValueError):
    raise unittest.SkipTest("GTK 4 and libadwaita") from None
Adw.init()
# GTK sets the user's locale: the other tests read numbers as in C ("2000")
locale.setlocale(locale.LC_ALL, _before)
if Gdk.Display.get_default() is None:
    raise unittest.SkipTest("no display")

from spola.app import updates  # noqa: E402
from spola.gui import application  # noqa: E402
from spola.gui.window import MainWindow  # noqa: E402

RELEASE = updates.Release("99.0.0", "https://example/release", "Notes", [])


class FakeWindow:
    def __init__(self, active: bool):
        self.active, self.shown = active, []
        self.update_banner = Adw.Banner(button_label="Update…", revealed=False)
        self.update_banner.connect("button-clicked", lambda *_: self._update_asked())
        self._update_asked = lambda: None

    def is_active(self) -> bool:
        return self.active

    show_update = MainWindow.show_update


def app_with(window, syncing: bool = False):
    app = types.SimpleNamespace(window=window, dialogs=[], notes=[], _held_update=None,
                                engine=types.SimpleNamespace(active=object() if syncing else None))
    app._show_update = lambda release: app.dialogs.append(release.version)
    for name in ("_offer_update", "_syncing", "sync_finished"):
        setattr(app, name, types.MethodType(getattr(application.SpolaApp, name), app))
    app.tray = types.SimpleNamespace(notify=lambda title, body, on_click, tag=None: app.notes.append((title, on_click)))
    return app


def check(app, manual: bool) -> None:
    with mock.patch.object(application, "run_in_thread", lambda work, done: done(RELEASE, None)):
        application.SpolaApp.check_updates(app, manual)


class BannerTest(unittest.TestCase):
    def test_the_window_says_it_and_its_button_asks(self):
        window, asked = FakeWindow(active=True), []
        window.show_update("99.0.0", lambda: asked.append(1))
        self.assertTrue(window.update_banner.get_revealed())
        self.assertIn("99.0.0", window.update_banner.get_title())
        window.update_banner.emit("button-clicked")
        self.assertEqual(asked, [1])

    def test_found_by_itself_with_the_window_in_front_a_banner_and_nothing_else(self):
        app = app_with(FakeWindow(active=True))
        check(app, manual=False)
        self.assertTrue(app.window.update_banner.get_revealed())
        self.assertEqual((app.dialogs, app.notes), ([], []))
        app.window.update_banner.emit("button-clicked")
        self.assertEqual(app.dialogs, ["99.0.0"])

    def test_found_by_itself_with_the_window_behind_a_banner_and_a_notification(self):
        app = app_with(FakeWindow(active=False))
        check(app, manual=False)
        self.assertTrue(app.window.update_banner.get_revealed())
        self.assertEqual(app.dialogs, [])
        self.assertEqual(len(app.notes), 1)
        app.notes[0][1]()                               # the notification clicked
        self.assertEqual(app.dialogs, ["99.0.0"])

    def test_found_with_no_window_it_waits_for_the_window(self):
        app = app_with(None)
        check(app, manual=False)
        self.assertEqual(len(app.notes), 1)
        self.assertIs(app.update_found, RELEASE)
        # the window made later shows it (SpolaApp._window)
        made = FakeWindow(active=True)
        with mock.patch.object(application, "MainWindow", lambda _app, _engine: made):
            app.engine = None
            self.assertIs(application.SpolaApp._window(app), made)
        self.assertTrue(made.update_banner.get_revealed())
        made.update_banner.emit("button-clicked")
        self.assertEqual(app.dialogs, ["99.0.0"])

    def test_a_banner_clicked_after_a_sync_started_waits_and_reuses_the_dialog(self):
        app = app_with(FakeWindow(active=True), syncing=True)
        app._window = mock.Mock()
        app._quitting = False
        app._update_dialog = None
        app._show_update = types.MethodType(application.SpolaApp._show_update, app)
        with mock.patch("spola.gui.update_dialog.UpdateDialog") as build, \
                mock.patch.object(application, "present_secondary"):
            build.return_value.release = RELEASE
            self.assertIsNone(app._show_update(RELEASE))
            build.assert_not_called()
            app.engine.active = None
            app.sync_finished()
            self.assertIs(app._show_update(RELEASE), build.return_value)
            build.assert_called_once()
            can_install = build.call_args.kwargs["can_install"]
            self.assertTrue(can_install())
            app.engine.active = object()  # a sync starts during the download
            self.assertFalse(can_install())
            build.return_value.connect.call_args.args[1](build.return_value)
            self.assertIsNone(app._update_dialog)

    def test_asked_for_from_the_menu_the_dialog_at_once(self):
        app = app_with(FakeWindow(active=True))
        check(app, manual=True)
        self.assertEqual(app.dialogs, ["99.0.0"])
        self.assertEqual(app.notes, [])
        self.assertTrue(app.window.update_banner.get_revealed())

    def test_nothing_newer_and_nothing_shows(self):
        app = app_with(FakeWindow(active=True))
        old = updates.Release("0.0.1", "https://example/release", "", [])
        with mock.patch.object(application, "run_in_thread", lambda work, done: done(old, None)):
            application.SpolaApp.check_updates(app, manual=False)
        self.assertFalse(app.window.update_banner.get_revealed())
        self.assertEqual((app.dialogs, app.notes), ([], []))


class DuringASyncTest(unittest.TestCase):
    def test_found_during_a_sync_nothing_until_it_is_over(self):
        app = app_with(FakeWindow(active=False), syncing=True)
        check(app, manual=False)
        self.assertFalse(app.window.update_banner.get_revealed())
        self.assertEqual((app.dialogs, app.notes), ([], []))
        app.sync_finished()                              # another state, the sync still running
        self.assertEqual(app.notes, [])
        app.engine.active = None
        app.sync_finished()
        self.assertTrue(app.window.update_banner.get_revealed())
        self.assertEqual((app.dialogs, len(app.notes)), ([], 1))
        app.sync_finished()                              # offered once
        self.assertEqual(len(app.notes), 1)

    def test_asked_for_during_a_sync_the_dialog_when_it_is_over(self):
        app = app_with(FakeWindow(active=True), syncing=True)
        check(app, manual=True)
        self.assertEqual(app.dialogs, [])
        check(app, manual=False)                         # a check by itself later keeps the question
        app.engine.active = None
        app.sync_finished()
        self.assertEqual(app.dialogs, ["99.0.0"])


class WhenTest(unittest.TestCase):
    def run_check(self, last: str, enabled: bool = True) -> tuple[list, str]:
        asked, saved = [], []
        cfg = types.SimpleNamespace(check_updates=enabled, last_update_check=last)
        app = types.SimpleNamespace(_update_timer=7, check_updates=lambda manual: asked.append(manual),
                                    engine=types.SimpleNamespace(cfg=cfg, save_config=lambda: saved.append(1)))
        self.assertFalse(application.SpolaApp._automatic_update_check(app))
        self.assertEqual(app._update_timer, 0)
        self.assertEqual(len(saved), len(asked))
        return asked, cfg.last_update_check

    def test_every_four_hours_at_most(self):
        now = datetime.datetime.now()
        asked, last = self.run_check((now - datetime.timedelta(hours=1)).isoformat(timespec="seconds"))
        self.assertEqual(asked, [])
        asked, last = self.run_check((now - datetime.timedelta(hours=5)).isoformat(timespec="seconds"))
        self.assertEqual(asked, [False])
        self.assertEqual(len(last), len("2026-11-14T10:23:05"))

    def test_a_date_of_the_once_a_day_check_counts_from_its_midnight(self):
        yesterday = (datetime.date.today() - datetime.timedelta(days=1)).isoformat()
        self.assertEqual(self.run_check(yesterday)[0], [False])
        self.assertEqual(self.run_check("")[0], [False])
        self.assertEqual(self.run_check(yesterday, enabled=False)[0], [])


if __name__ == "__main__":
    unittest.main()
