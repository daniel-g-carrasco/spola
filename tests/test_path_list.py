#!/usr/bin/env python3
"""The list of paths in a dialog (gui/path_list.py), which shows the
folders a sync could not read: one row a path with its whole name, one
thing that scrolls, the list copied without closing the dialog, the right
folder opened for each row, and nothing done by a Return on the dialog just
opened. Before it the paths were lines of a text view scrolling inside an
alert that scrolls, "Copy Paths" closed the alert without a word and "Open
Parent Folder" knew the first path only (review of 2026-12-18, R1-R3).

No test writes the real clipboard: ui.clipboard is replaced in every one."""

import locale
import os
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
    from gi.repository import Adw, Gdk, Gio, GLib, Gtk
except (ImportError, ValueError):
    raise unittest.SkipTest("GTK 4 and libadwaita") from None
Adw.init()
locale.setlocale(locale.LC_ALL, _before)
if Gdk.Display.get_default() is None:
    raise unittest.SkipTest("no display")

from spola.gui import path_list, ui  # noqa: E402


def spin_until(cond, timeout: float = 10.0) -> bool:
    ctx = GLib.MainContext.default()
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if cond():
            return True
        ctx.iteration(False)
        time.sleep(0.005)
    return cond()


def descendants(widget):
    yield widget
    child = widget.get_first_child()
    while child is not None:
        yield from descendants(child)
        child = child.get_next_sibling()


class Window:
    """What the dialog asks of the window that owns it."""

    def __init__(self):
        self.messages = []

    def toast(self, message):
        self.messages.append(message)


class PathListCase(unittest.TestCase):
    def setUp(self):
        # never the real clipboard: a test must not replace what the user copied
        self.clipboard = self.enterContext(mock.patch.object(ui, "clipboard")).return_value
        self.window = Window()

    def dialog(self, paths):
        dialog = path_list.PathListDialog(self.window, "Folders Without Read Access", "Why <they> are here", paths)
        self.said = []
        dialog.toasts.add_toast = lambda toast: self.said.append(toast.get_title())
        return dialog


class PathListDialogTest(PathListCase):
    def test_one_row_a_path_with_its_whole_name(self):
        long_name = os.path.join(os.sep, "data", "n" * 100)
        dialog = self.dialog([os.path.join(os.sep, "data", "a&b"), long_name])
        self.assertEqual([row.get_title() for row in dialog.rows],
                         [ui.escape(os.path.join(os.sep, "data", "a&b")), ui.escape(long_name)])
        self.assertIn("a&amp;b", dialog.rows[0].get_title())            # a title reads markup
        for row in dialog.rows:
            self.assertEqual(row.get_title_lines(), 0)                  # on as many lines as it needs, never cut
            buttons = [w for w in descendants(row) if isinstance(w, Gtk.Button)]
            self.assertEqual([b.get_tooltip_text() for b in buttons], ["Open Parent Folder"])

    def test_sixty_folders_are_sixty_rows_and_one_thing_scrolls(self):
        paths = [os.path.join(os.sep, "data", f"branch-{n % 7}", f"folder {n}") for n in range(60)]
        dialog = self.dialog(paths)
        self.assertEqual(len(dialog.rows), 60)
        content = list(descendants(dialog.get_child()))
        self.assertEqual(len([w for w in content if isinstance(w, Gtk.ScrolledWindow)]), 1)
        self.assertEqual([w for w in content if isinstance(w, Gtk.TextView)], [])
        self.assertNotIsInstance(dialog, Adw.AlertDialog)

    def test_a_very_long_list_shows_its_start_and_copies_all_of_it(self):
        paths = [os.path.join(os.sep, "data", str(n)) for n in range(5)]
        with mock.patch.object(path_list, "PREVIEW_LIMIT", 3):
            dialog = self.dialog(paths)
        self.assertEqual(len(dialog.rows), 3)
        self.assertIn("…and 2 more", [row.get_title() for row in descendants(dialog.group)
                                      if isinstance(row, Adw.ActionRow)])
        dialog.copy_row.emit("activated")
        self.clipboard.set.assert_called_once_with("\n".join(paths))

    def test_copy_says_so_and_the_dialog_stays(self):
        paths = [os.path.join(os.sep, "data", "one"), os.path.join(os.sep, "data", "two")]
        dialog = self.dialog(paths)
        closed = []
        dialog.connect("closed", lambda *_args: closed.append(True))
        dialog.copy_row.emit("activated")
        self.clipboard.set.assert_called_once_with("\n".join(paths))
        self.assertEqual(self.said, ["Copied"])
        self.assertEqual(closed, [])
        self.assertEqual(self.window.messages, [])          # said here, over the list, not behind it

    def test_return_on_the_dialog_just_opened_does_nothing(self):
        dialog = self.dialog([os.path.join(os.sep, "data", "one"), os.path.join(os.sep, "data", "two")])
        focus = dialog.get_focus()
        self.assertIs(focus, dialog.rows[0])
        self.assertFalse(focus.get_activatable())
        self.assertNotIsInstance(focus, Gtk.Button)
        with mock.patch.object(path_list, "reveal") as reveal:
            focus.activate()                                # what Return and Space do to the widget with the focus
            reveal.assert_not_called()
        self.clipboard.set.assert_not_called()
        self.assertEqual(self.said, [])

    def test_the_first_row_has_the_keyboard_focus_over_a_window_on_screen(self):
        parent = Adw.Window(default_width=480, default_height=640)
        self.addCleanup(parent.destroy)
        parent.present()
        dialog = self.dialog([os.path.join(os.sep, "data", "one"), os.path.join(os.sep, "data", "two")])
        dialog.present(parent)
        self.addCleanup(dialog.force_close)
        self.assertTrue(spin_until(lambda: dialog.get_mapped() and dialog.get_root().get_focus() is not None))
        self.assertIs(dialog.get_root().get_focus(), dialog.rows[0])


class OpenParentFolderTest(PathListCase):
    """Each row's button, down to the call made to the desktop: the folder
    the path is in, with the path selected (asking for the folder above
    would open the one above that), and the nearest folder that is there
    for a path that is gone."""

    def setUp(self):
        super().setUp()
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.launched = []
        self.error = None
        test = self

        class Launcher:
            def __init__(self, file):
                self.path = file.get_path()

            def launch(self, window, cancellable, callback, user_data):
                test.launched.append(("open", self.path))
                callback(self, object(), user_data)

            def open_containing_folder(self, window, cancellable, callback, user_data):
                test.launched.append(("select", self.path))
                callback(self, object(), user_data)

            def launch_finish(self, result):
                if test.error is not None:
                    raise test.error
                return True

            open_containing_folder_finish = launch_finish
        self.enterContext(mock.patch.object(Gtk.FileLauncher, "new", side_effect=Launcher))

    def click(self, dialog, index):
        button = next(w for w in descendants(dialog.rows[index]) if isinstance(w, Gtk.Button))
        button.emit("clicked")

    def test_each_row_opens_the_folder_its_own_path_is_in(self):
        first, second = self.tmp / "one" / "blocked", self.tmp / "two" / "deeper" / "blocked too"
        for folder in (first, second):
            folder.mkdir(parents=True)
        dialog = self.dialog([str(first), str(second)])
        self.click(dialog, 1)
        self.assertTrue(spin_until(lambda: len(self.launched) == 1))
        self.click(dialog, 0)
        self.assertTrue(spin_until(lambda: len(self.launched) == 2))
        self.assertEqual([(how, Path(path)) for how, path in self.launched],
                         [("select", second), ("select", first)])
        self.assertEqual(self.said, [])
        self.assertEqual(self.window.messages, [])

    def test_a_folder_gone_since_opens_the_nearest_one_that_is_there(self):
        (self.tmp / "one").mkdir()
        dialog = self.dialog([str(self.tmp / "one" / "gone" / "blocked")])
        self.click(dialog, 0)
        self.assertTrue(spin_until(lambda: len(self.launched) == 1))
        self.assertEqual([(how, Path(path)) for how, path in self.launched], [("open", self.tmp / "one")])

    def test_a_desktop_that_refuses_is_said_in_the_dialog(self):
        blocked = self.tmp / "blocked"
        blocked.mkdir()
        self.error = GLib.Error.new_literal(Gio.io_error_quark(), "No file manager <here>", Gio.IOErrorEnum.FAILED)
        dialog = self.dialog([str(blocked)])
        with mock.patch.object(ui, "complain") as complain:
            self.click(dialog, 0)
            self.assertTrue(spin_until(lambda: bool(self.said)))
        self.assertEqual(self.said, [ui.escape("The file or folder could not be opened: No file manager <here>")])
        self.assertEqual(self.window.messages, [])          # not behind the dialog
        self.assertEqual(complain.call_args.args[0], "opening a file in the desktop")


if __name__ == "__main__":
    unittest.main()
