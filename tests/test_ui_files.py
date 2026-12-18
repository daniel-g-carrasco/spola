#!/usr/bin/env python3
"""A file or folder shown by the desktop (gui/ui.py: reveal, open_path): the
desktop's async call is finished, a refusal is said to the user and kept in
the log by its kind, a cancellation is silent. The method and these tests
are the template's (gtk/template/tests/test_ui_files.py), with the place
where a failure is said (`tell`) for a dialog open over the window."""

import contextlib
import io
import locale
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

import _setup  # noqa: F401

_before = locale.setlocale(locale.LC_ALL)
try:
    import gi
    gi.require_version("Gtk", "4.0")
    gi.require_version("Adw", "1")
    from gi.repository import Gio, GLib, Gtk
except (ImportError, ValueError):
    raise unittest.SkipTest("GTK 4 and libadwaita") from None
locale.setlocale(locale.LC_ALL, _before)

from spola.gui import ui  # noqa: E402


def spin(cond, timeout: float = 10.0) -> bool:
    ctx = GLib.MainContext.default()
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if cond():
            return True
        ctx.iteration(False)
        time.sleep(0.005)
    return cond()


class Window:
    def __init__(self):
        self.messages = []

    def toast(self, message):
        self.messages.append(message)


class DesktopLaunchTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.folder = Path(self.temp.name) / "Spazi e caffè"
        self.folder.mkdir()
        self.file = self.folder / "document.txt"
        self.file.write_bytes(b"temporary test file")
        self.window = Window()

    def factory(self, error=None):
        launched = []

        def create(file):
            class Launcher:
                def launch(self, window, cancellable, callback, user_data):
                    launched.append(("launch", file.get_path()))
                    callback(self, object(), user_data)

                def open_containing_folder(self, window, cancellable, callback, user_data):
                    launched.append(("reveal", file.get_path()))
                    callback(self, object(), user_data)

                def launch_finish(self, result):
                    if error is not None:
                        raise error
                    return True

                open_containing_folder_finish = launch_finish
            return Launcher()
        return create, launched

    def test_missing_files_are_reported_before_asking_the_desktop_to_open_them(self):
        with contextlib.redirect_stderr(io.StringIO()) as stderr:
            ui.open_path(self.window, str(self.folder / "missing.txt"))
            self.assertTrue(spin(lambda: bool(self.window.messages)))
        self.assertIn("missing.txt", self.window.messages[0])
        self.assertIn("opening a file in the desktop: FileNotFoundError", stderr.getvalue())
        self.assertNotIn("missing.txt", stderr.getvalue())

    def test_a_desktop_error_is_completed_and_reported(self):
        failure = GLib.Error.new_literal(Gio.io_error_quark(), "Desktop refused the file", Gio.IOErrorEnum.FAILED)
        factory, launched = self.factory(failure)
        with mock.patch.object(Gtk.FileLauncher, "new", side_effect=factory), \
                contextlib.redirect_stderr(io.StringIO()) as stderr:
            ui.open_path(self.window, str(self.file))
            self.assertTrue(spin(lambda: bool(self.window.messages)))
        self.assertEqual([(action, Path(path).resolve()) for action, path in launched],
                         [("launch", self.file.resolve())])
        self.assertIn("Desktop refused", self.window.messages[0])
        self.assertIn("opening a file in the desktop: Error", stderr.getvalue())
        self.assertNotIn("Desktop refused", stderr.getvalue())

    def test_a_desktop_error_before_launching_is_also_reported(self):
        failure = GLib.Error.new_literal(Gio.io_error_quark(), "Desktop unavailable", Gio.IOErrorEnum.FAILED)
        factory, _launched = self.factory()
        launcher = factory(Gio.File.new_for_path(str(self.file)))
        launcher.launch = mock.Mock(side_effect=failure)
        with mock.patch.object(Gtk.FileLauncher, "new", return_value=launcher), \
                contextlib.redirect_stderr(io.StringIO()) as stderr:
            ui.open_path(self.window, str(self.file))
            self.assertTrue(spin(lambda: bool(self.window.messages)))
        self.assertIn("Desktop unavailable", self.window.messages[0])
        self.assertIn("opening a file in the desktop: Error", stderr.getvalue())
        self.assertNotIn("Desktop unavailable", stderr.getvalue())

    def test_a_cancelled_request_is_silent(self):
        cancelled = GLib.Error.new_literal(Gio.io_error_quark(), "cancelled", Gio.IOErrorEnum.CANCELLED)
        factory, launched = self.factory(cancelled)
        with mock.patch.object(Gtk.FileLauncher, "new", side_effect=factory), \
                contextlib.redirect_stderr(io.StringIO()) as stderr:
            ui.open_path(self.window, str(self.file))
            self.assertTrue(spin(lambda: bool(launched)))
            spin(lambda: False, 0.1)
        self.assertEqual(self.window.messages, [])
        self.assertEqual(stderr.getvalue(), "")

    def test_reveal_selects_an_existing_file_and_opens_the_nearest_folder_for_a_missing_one(self):
        factory, launched = self.factory()
        with mock.patch.object(Gtk.FileLauncher, "new", side_effect=factory):
            ui.reveal(self.window, str(self.file))
            self.assertTrue(spin(lambda: len(launched) == 1))
            ui.reveal(self.window, str(self.folder / "gone" / "missing.txt"))
            self.assertTrue(spin(lambda: len(launched) == 2))
        self.assertEqual([(action, Path(path).resolve()) for action, path in launched],
                         [("reveal", self.file.resolve()), ("launch", self.folder.resolve())])
        self.assertEqual(Path(launched[1][1]).name, "Spazi e caffè")
        self.assertEqual(self.window.messages, [])

    def test_the_tray_opens_the_requested_folder_or_its_nearest_existing_parent(self):
        factory, launched = self.factory()
        with mock.patch.object(Gtk.FileLauncher, "new", side_effect=factory):
            for path in (self.folder, self.folder / "gone" / "missing"):
                ui.open_path(None, str(path), tell=self.window.toast, nearest=True)
            self.assertTrue(spin(lambda: len(launched) == 2))
        self.assertEqual([(action, Path(path).resolve()) for action, path in launched],
                         [("launch", self.folder.resolve())] * 2)
        self.assertEqual(self.window.messages, [])

    def test_a_failure_is_said_where_the_caller_asks(self):
        failure = GLib.Error.new_literal(Gio.io_error_quark(), "Desktop refused the file", Gio.IOErrorEnum.FAILED)
        factory, _launched = self.factory(failure)
        said = []
        with mock.patch.object(Gtk.FileLauncher, "new", side_effect=factory), \
                contextlib.redirect_stderr(io.StringIO()):
            ui.reveal(self.window, str(self.file), tell=said.append)
            self.assertTrue(spin(lambda: bool(said)))
        self.assertIn("Desktop refused", said[0])
        self.assertEqual(self.window.messages, [])


class CopyTextTest(unittest.TestCase):
    """The clipboard is never the real one here: ui.clipboard is replaced."""

    def test_the_text_is_copied_and_the_click_has_its_answer(self):
        toasts = mock.Mock()
        with mock.patch.object(ui, "clipboard") as clipboard:
            ui.copy_text("one\ntwo", toasts)
            ui.copy_text("alone")
        self.assertEqual(clipboard.return_value.set.call_args_list, [mock.call("one\ntwo"), mock.call("alone")])
        toasts.add_toast.assert_called_once()
        self.assertEqual(toasts.add_toast.call_args.args[0].get_title(), "Copied")


if __name__ == "__main__":
    unittest.main()
