#!/usr/bin/env python3
"""Preferences in Windows' separate window: a bounded opening size and
room to resize, with the settings still available by scrolling."""

import contextlib
import io
import locale
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import _setup  # noqa: F401

_before = locale.setlocale(locale.LC_ALL)
try:
    import gi
    gi.require_version("Gtk", "4.0")
    gi.require_version("Adw", "1")
    from gi.repository import Adw, Gdk, Gtk
except (ImportError, ValueError):
    raise unittest.SkipTest("GTK 4 and libadwaita") from None
Adw.init()
locale.setlocale(locale.LC_ALL, _before)
if Gdk.Display.get_default() is None:
    raise unittest.SkipTest("no display")

from spola.gui import window  # noqa: E402
from spola.app.config import Config  # noqa: E402
from spola.app.storage import Paths  # noqa: E402


class PreferencesDialogTest(unittest.TestCase):
    def dialog(self, windows):
        parent = (Gtk.Window if windows else Adw.Window)(default_width=480, default_height=640)
        self.addCleanup(parent.destroy)
        parent.engine = SimpleNamespace(cfg=Config(), creds=None)
        with mock.patch.object(window, "WINDOWS", windows):
            dialog = window.PreferencesDialog(parent)
            dialog.present(parent)
        self.addCleanup(dialog.force_close)
        return dialog, parent

    def retention(self):
        """The dialog over its window, one backup old enough to be deleted
        with fewer days, the row at 1 day; what the dialog says is kept in
        self.said, what would go to the window behind it in parent.toast."""
        dialog, parent = self.dialog(windows=False)
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        engine = parent.engine
        engine.paths = Paths(root / "config", root / "state", root / "data")
        engine.save_config, engine.prune_now, parent.toast = mock.Mock(), mock.Mock(), mock.Mock()
        engine.save_error = ""
        run = engine.paths.backup_dir("p1") / "20200101-000000"
        run.mkdir(parents=True)
        (run / "first").write_bytes(b"fixture")
        row = Adw.SpinRow.new_with_range(1, 365, 1)
        row.set_value(1)
        self.said = []
        self.enterContext(mock.patch.object(dialog, "add_toast", lambda toast: self.said.append(toast.get_title())))

        def inline(work, done):         # ui.run_in_thread, at once
            try:
                result, error = work(), None
            except Exception as e:
                result, error = None, e
            done(result, error)
        self.enterContext(mock.patch.object(window, "run_in_thread", inline))
        return dialog, parent, engine, run, row

    def nothing_applied(self, parent, engine, row, previous):
        engine.save_config.assert_not_called()
        engine.prune_now.assert_not_called()
        self.assertEqual(row.get_value(), previous)
        self.assertEqual(engine.cfg.backup_days, previous)
        parent.toast.assert_not_called()        # said on the dialog, not on the window behind it

    def test_delete_rechecks_the_reviewed_copies_in_the_dialog(self):
        dialog, parent, engine, run, row = self.retention()
        previous = engine.cfg.backup_days
        dialog._backup_days(1, row)
        alert = parent.get_visible_dialog()
        self.assertIsInstance(alert, Adw.AlertDialog)
        self.assertEqual(alert.get_default_response(), "cancel")
        (run / "first").rename(run / "second")
        alert.emit("response", "delete")
        alert.force_close()
        self.nothing_applied(parent, engine, row, previous)
        # the window's own words: no confirmation code and no preview exist here
        self.assertEqual(len(self.said), 1)
        self.assertIn("changed in the meantime", self.said[0])
        self.assertIn("choose the days again", self.said[0])
        self.assertNotIn("confirmation", self.said[0])
        self.assertNotIn("preview", self.said[0])

    def test_copies_that_cannot_be_read_are_not_taken_for_a_change(self):
        dialog, parent, engine, _run, row = self.retention()
        previous = engine.cfg.backup_days
        marker = "/home/someone/Private & <secret>"
        for when in ("before the question", "after Delete"):
            with self.subTest(when=when):
                self.said.clear()
                row.set_value(1)
                said = io.StringIO()
                if when == "before the question":
                    with mock.patch.object(window.jobs, "expiry", side_effect=PermissionError(13, "denied", marker)), \
                            contextlib.redirect_stderr(said):
                        dialog._backup_days(1, row)
                    self.assertNotIsInstance(parent.get_visible_dialog(), Adw.AlertDialog)      # nothing to ask
                else:
                    dialog._backup_days(1, row)
                    alert = parent.get_visible_dialog()
                    with mock.patch.object(window.jobs, "expiry", side_effect=PermissionError(13, "denied", marker)), \
                            contextlib.redirect_stderr(said):
                        alert.emit("response", "delete")
                    alert.force_close()
                self.nothing_applied(parent, engine, row, previous)
                self.assertEqual(len(self.said), 1)
                self.assertIn("could not be read", self.said[0])
                self.assertNotIn("changed", self.said[0])
                # what failed: its kind in the log, its words and paths nowhere
                self.assertIn("reading the kept copies: PermissionError", said.getvalue())
                for text in (self.said[0], said.getvalue()):
                    self.assertNotIn("someone", text)
                    self.assertNotIn("denied", text)

    def test_delete_confirmed_and_unchanged_shortens_and_deletes(self):
        dialog, parent, engine, _run, row = self.retention()
        dialog._backup_days(1, row)
        alert = parent.get_visible_dialog()
        alert.emit("response", "delete")
        alert.force_close()
        self.assertEqual(engine.cfg.backup_days, 1)
        engine.save_config.assert_called_once()
        engine.prune_now.assert_called_once()
        self.assertEqual(self.said, [])

    def test_days_changed_elsewhere_since_the_question_are_said_not_raised(self):
        dialog, parent, engine, _run, row = self.retention()
        dialog._backup_days(1, row)
        alert = parent.get_visible_dialog()
        previous = engine.cfg.backup_days
        with mock.patch.object(window.preferences, "shorten_retention",
                               side_effect=window.preferences.CommandError("for a terminal")):
            alert.emit("response", "delete")
        alert.force_close()
        self.nothing_applied(parent, engine, row, previous)
        self.assertIn("changed in the meantime", self.said[0])
        self.assertNotIn("terminal", self.said[0])

    def test_a_setting_that_fails_is_said_on_the_dialog_as_text_not_markup(self):
        dialog, parent, _engine, _run, _row = self.retention()
        with mock.patch.object(window.preferences, "apply", side_effect=OSError("R&D <b>")):
            dialog._set("keep_awake", True)
        self.assertEqual(self.said, ["R&amp;D &lt;b&gt;"])
        parent.toast.assert_not_called()

    def test_a_failed_switch_restores_the_row_and_never_starts_its_effect(self):
        dialog, _parent, engine, _run, _row = self.retention()
        engine.conditions_changed = mock.Mock()
        engine.save_error = "Could not save."
        old = engine.cfg.pause_on_metered
        row = Adw.SwitchRow(active=old)
        dialog._bind_switch(row, "pause_on_metered")
        row.set_active(not old)
        self.assertEqual(row.get_active(), old)
        self.assertEqual(engine.cfg.pause_on_metered, old)
        engine.save_config.assert_called_once()
        engine.conditions_changed.assert_not_called()
        self.assertEqual(self.said, [engine.save_error])
        engine.save_error = ""
        row.set_active(not old)
        engine.conditions_changed.assert_called_once()
        self.assertEqual(engine.cfg.pause_on_metered, not old)

    def test_the_shared_update_group_also_restores_its_switch(self):
        dialog, _parent, engine, _run, _row = self.retention()
        engine.save_error = "Could not save."
        old = engine.cfg.keep_awake
        group = window.update_preferences("installed", old,
                                          lambda active: dialog._switch(group, "keep_awake", active))
        row = window._switch_row(group)
        row.set_active(not old)
        self.assertEqual(row.get_active(), old)
        engine.save_config.assert_called_once()
        self.assertEqual(self.said, [engine.save_error])

    def test_windows_preferences_can_be_resized(self):
        dialog, parent = self.dialog(windows=True)
        root = dialog.get_root()
        self.assertIsInstance(root, Gtk.Window)
        self.assertIsNot(root, parent)
        self.assertTrue(root.get_resizable())
        self.assertIs(root.get_transient_for(), parent)
        self.assertTrue(root.get_modal())

    def test_windows_preferences_open_below_a_full_screen_of_settings(self):
        dialog, _parent = self.dialog(windows=True)
        root = dialog.get_root()
        width, height = root.get_default_size()
        self.assertGreater(height, 300)
        self.assertLessEqual(height, 700)
        minimum, _natural, _min_baseline, _nat_baseline = root.measure(Gtk.Orientation.VERTICAL, width)
        self.assertLess(minimum, height)     # the settings can scroll when the window shrinks

    def test_linux_preferences_remain_inside_the_main_window(self):
        dialog, parent = self.dialog(windows=False)
        self.assertIs(dialog.get_root(), parent)
        self.assertEqual(parent.get_default_size(), (480, 640))


if __name__ == "__main__":
    unittest.main()
