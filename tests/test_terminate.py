#!/usr/bin/env python3
"""SIGTERM, the end of the session: Spola quits in a hurry (the runs ended
at once, engine.shutdown with hurry) instead of dying on the spot, and a
session bus or a tray already gone does not keep it from quitting (on
06/12/2026 a closed bus raised in the middle of the quit). The application
is too large to build here (it needs the engine): its methods are run on a
stand-in that holds only what they touch."""

import types
import unittest

import _setup  # noqa: F401

if _setup.WINDOWS:
    raise unittest.SkipTest("SIGTERM is the end of the session on Linux")
try:
    import gi
    gi.require_version("Gtk", "4.0")
    gi.require_version("Adw", "1")
    from gi.repository import GLib
    from spola.gui import application
except (ImportError, ValueError):
    raise unittest.SkipTest("GTK 4 and libadwaita") from None


class ClosedBusTray:
    def set_tooltip(self, title, body):
        raise GLib.Error("The connection is closed")

    def stop(self):
        raise GLib.Error("The connection is closed")


def stand_in():
    app = types.SimpleNamespace(_quitting=False, _quit_done=False, window=None, tray=ClosedBusTray(),
                                status_file=None, sync_service=None, sleep=None, explorer_status=None,
                                shutdowns=[], ended=[])
    app.engine = types.SimpleNamespace(shutdown=lambda done, hurry=False: (app.shutdowns.append(hurry), done()))
    app.release = lambda: app.ended.append("release")
    app.quit = lambda: app.ended.append("quit")
    for name in ("_on_terminate", "_quit"):
        setattr(app, name, types.MethodType(getattr(application.SpolaApp, name), app))
    return app


class TerminateTest(unittest.TestCase):
    def test_sigterm_quits_in_a_hurry_once(self):
        app = stand_in()
        with _quiet():
            self.assertTrue(app._on_terminate())                # the signal source stays
            self.assertTrue(app._on_terminate())                # a second SIGTERM (the bus going away)
        self.assertEqual(app.shutdowns, [True])
        self.assertEqual(app.ended, ["release", "quit"])        # quit although the tray could not be told
        self.assertTrue(app._quit_done)

    def test_quit_from_the_menu_is_not_hurried(self):
        app = stand_in()
        with _quiet():
            app._quit()
        self.assertEqual(app.shutdowns, [False])


class _quiet:
    """The errors complained about (the closed bus) out of the test's output."""

    def __enter__(self):
        self._complain = application.complain
        self.said = []
        application.complain = lambda where, error: self.said.append(where)
        return self

    def __exit__(self, *exc):
        application.complain = self._complain
        return False


if __name__ == "__main__":
    unittest.main()
