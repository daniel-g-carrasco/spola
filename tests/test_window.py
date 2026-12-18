#!/usr/bin/env python3
"""The main window and every dialog of a folder, built for real: a window
with one pair, the real engine with a local folder as the "Koofr" side
(SPOLA_DEV_REMOTE) and the real rclone, and one way through each (open,
an action, close). A class that cannot even be built (a mistake in its
__init__) fails here, not in the user's hands: before these tests the
preview of a confirmation, a folder's page and the attention banner could
break with the whole suite green (maintenance audit of 2026-12-06,
MN-03)."""

import faulthandler
import locale
import os
import shutil
import tempfile
import time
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
    from gi.repository import Adw, Gdk, GLib, Gtk
except (ImportError, ValueError):
    raise unittest.SkipTest("GTK 4 and libadwaita") from None
Adw.init()
locale.setlocale(locale.LC_ALL, _before)
if Gdk.Display.get_default() is None:
    raise unittest.SkipTest("no display")

from spola.app import engine as engine_mod  # noqa: E402
from spola.app import jobs, plan_text, preflight, versions  # noqa: E402
from spola.app.account import Credentials  # noqa: E402
from spola.app.config import Config, Pair  # noqa: E402
from spola.app.engine import Engine, Status  # noqa: E402
from spola.app.rclone import Mode, Plan  # noqa: E402
from spola.app.storage import Paths  # noqa: E402
from spola import WINDOWS  # noqa: E402
from spola.gui import plan_tree, ui, window as window_mod  # noqa: E402
from spola.gui.conflicts_dialog import ConflictsDialog, ResolveAllDialog  # noqa: E402
from spola.gui.path_list import PathListDialog  # noqa: E402
from spola.gui.preview_dialog import PreviewDialog  # noqa: E402
from spola.gui.rename_dialog import RenameDialog  # noqa: E402
from spola.gui.verify_dialog import VerifyDialog  # noqa: E402
from spola.gui.window import (AttentionBanner, ExclusionsDialog, KeptCopiesDialog, LeftOutDialog,  # noqa: E402
                              MainWindow, OverallStatus, PairPage, VersionsDialog)

RCLONE = _setup.rclone_binary()


def spin_until(cond, timeout: float = 60.0) -> bool:
    ctx = GLib.MainContext.default()
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if cond():
            return True
        ctx.iteration(False)
        time.sleep(0.005)
    return cond()


def spin(seconds: float) -> None:
    spin_until(lambda: False, seconds)


def descendants(widget):
    yield widget
    child = widget.get_first_child()
    while child is not None:
        yield from descendants(child)
        child = child.get_next_sibling()


def rows(widget, kind=Adw.ActionRow) -> list:
    return [w for w in descendants(widget) if isinstance(w, kind)]


def titles(widget, kind=Adw.ActionRow) -> list[str]:
    return [row.get_title() for row in rows(widget, kind)]


def row_titled(widget, text: str, kind=Adw.ActionRow):
    found = [row for row in rows(widget, kind) if text in row.get_title()]
    if not found:
        raise AssertionError(f"no row with {text!r} in {titles(widget, kind)}")
    return found[0]


def button_labelled(widget, label: str) -> Gtk.Button:
    found = [w for w in descendants(widget) if isinstance(w, Gtk.Button) and w.get_label() == label]
    if not found:
        raise AssertionError(f"no button {label!r}")
    return found[0]


_toplevels_handler = None
faulthandler.enable()          # a process that ends in GTK prints where Python was


def setUpModule():
    """Windows: every window as the app sets it up (application.native_windows:
    winquirks.watch for GTK 4.24's quirks, winquirks.watch_dialog for the
    dialogs' own windows, the focus taken off a text field before one goes).
    Without them a dialog closed at once ended the process in the CI. Only
    for this module: the quirk tests of test_winquirks need windows without
    the workarounds."""
    global _toplevels_handler
    if not WINDOWS:
        return
    from spola.gui import winquirks

    def added(model, position, _removed, count):
        for i in range(position, position + count):
            window = model.get_item(i)
            winquirks.watch(window)
            winquirks.watch_dialog(window)
    _toplevels_handler = Gtk.Window.get_toplevels().connect("items-changed", added)


def tearDownModule():
    if _toplevels_handler is not None:
        Gtk.Window.get_toplevels().disconnect(_toplevels_handler)


@unittest.skipUnless(RCLONE, "rclone not installed")
class WindowCase(unittest.TestCase):
    """One pair "work" (here: <tmp>/local/work, on "Koofr": <tmp>/remote/work)
    with three files, the real engine (not started: no poll, no timer of its
    own), signed in, and the main window over it."""

    def setUp(self):
        self.enterContext(mock.patch.object(engine_mod, "PREVIEW_AHEAD_DELAY_S", 3600))
        self.enterContext(mock.patch.object(engine_mod.jobs, "SETTLE_S", 0))
        self.tmp = Path(tempfile.mkdtemp(prefix="spola-window-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.local = self.tmp / "local" / "work"
        self.remote_root = self.tmp / "remote"
        self.remote = self.remote_root / "work"
        self.local.mkdir(parents=True)
        self.remote.mkdir(parents=True)
        for name in ("a.txt", "b.txt", "c.txt"):
            (self.local / name).write_text(name)
        self.enterContext(mock.patch.dict(os.environ, {"SPOLA_DEV_REMOTE": str(self.remote_root),
                                                       "SPOLA_RCLONE": RCLONE}))
        dev, ino = preflight.root_identity(str(self.local))
        self.pair = Pair("p1", str(self.local), "/work", root_dev=dev, root_ino=ino)
        cfg = Config(user="dev", pairs=[self.pair], pause_on_metered=False, pause_on_power_saver=False)
        self.engine = Engine(Paths(self.tmp / "config", self.tmp / "state", self.tmp / "data"), cfg)
        # Koofr's trash, empty: nothing here goes to the real Koofr
        self.engine.koofr_trash = lambda creds: SimpleNamespace(page=lambda cursor: ([], None))
        self.engine.set_credentials(Credentials("dev", ""))
        # the dialogs presented, until they close: over the window on Linux,
        # windows of their own on Windows (whose window has no
        # get_visible_dialog), the same list on both
        self.opened: list = []
        real_present = Adw.Dialog.present

        def present(dialog, parent=None):
            self.opened.append(dialog)
            dialog.connect("closed", lambda d: self.opened.remove(d) if d in self.opened else None)
            real_present(dialog, parent)
        self.enterContext(mock.patch.object(Adw.Dialog, "present", present))
        # never the real clipboard: a test must not replace what the user copied
        self.clipboard = self.enterContext(mock.patch.object(ui, "clipboard")).return_value
        self.window = MainWindow(None, self.engine)
        self.addCleanup(self._close)

    def open_dialog(self):
        """The dialog presented last and still open, or None."""
        return self.opened[-1] if self.opened else None

    def _close(self) -> None:
        for dialog in reversed(list(self.opened)):
            # On Windows the dialog can already be detached before its
            # closed signal arrives. A second force_close can crash GTK.
            if dialog.get_root() is not None:
                dialog.force_close()
        self.window.destroy()
        done = []
        self.engine.shutdown(lambda: done.append(True))
        spin_until(lambda: done, 60)

    @property
    def rt(self):
        return self.engine.runtime["p1"]

    def dialog(self, kind):
        """The dialog open over the window, checked for its kind."""
        found = self.open_dialog()
        self.assertIsInstance(found, kind)
        return found

    def preview_ready(self, dialog: PreviewDialog) -> None:
        self.assertTrue(spin_until(lambda: not dialog.waiting), "the preview never finished")
        self.assertIsNotNone(dialog.result_group)

    def align(self) -> None:
        """The first alignment, as the user makes it: Review, the preview, Align."""
        self.window.review("p1")
        dialog = self.dialog(PreviewDialog)
        self.preview_ready(dialog)
        dialog.confirm.emit("clicked")
        self.assertTrue(spin_until(lambda: self.pair.initialized and self.rt.status is Status.OK),
                        (self.rt.status, self.rt.message))
        self.assertEqual(sorted(p.name for p in self.remote.iterdir()), ["a.txt", "b.txt", "c.txt"])

    def conflict(self, name: str = "doc.txt") -> None:
        """A file changed on both sides: its two copies on disk, in the
        pair's conflicts as a run leaves them."""
        stem, ext = os.path.splitext(name)
        copies = [f"{stem}.conflict-local-2026-12-06-1{ext}", f"{stem}.conflict-koofr-2026-12-06-1{ext}"]
        for copy, text in zip(copies, ("mine", "theirs, longer"), strict=True):
            (self.local / copy).write_text(text)
        self.rt.conflicts = copies
        self.engine._set_status(self.pair, self.rt, Status.CONFLICTS)


class MainWindowTest(WindowCase):
    def test_signed_in_with_a_folder_the_window_lists_it(self):
        self.assertEqual(self.window.stack.get_visible_child_name(), "list")
        self.assertIn("p1", self.window.rows)
        self.assertTrue(self.window.add_button.get_visible())
        self.assertIn("work", titles(self.window.list_page))

    def test_signed_out_it_asks_to_sign_in_and_a_new_pair_shows_at_once(self):
        self.engine.set_credentials(None)
        self.window.show_page()
        self.assertEqual(self.window.stack.get_visible_child_name(), "login")
        self.assertFalse(self.window.add_button.get_visible())
        self.engine.set_credentials(Credentials("dev", ""))
        other = self.tmp / "local" / "other"
        other.mkdir()
        self.engine.add_pair(str(other), "/other")
        self.window.show_page()
        self.assertEqual(self.window.stack.get_visible_child_name(), "list")
        self.assertEqual(len(self.window.rows), 2)

    def test_expired_password_reopens_login_for_the_same_account_without_erasing_it(self):
        with mock.patch.object(window_mod.account, "forget_password") as clear:
            self.engine.set_credentials(None, rejected=True)
            clear.assert_not_called()
        self.assertEqual(self.window.stack.get_visible_child_name(), "login")
        self.assertEqual(self.window.email.get_text(), "dev")
        self.assertFalse(self.window.email.get_editable())
        self.assertTrue(self.window.login_error.get_visible())
        # the account is fixed, so the words name it and ask for what can be
        # changed: the password, never "the e-mail or the password"
        said = self.window.login_error.get_text()
        self.assertIn("app password saved for dev", said)
        self.assertNotIn("e-mail", said)
        self.assertEqual(self.engine.cfg.pairs, [self.pair])
        # what a new attempt says is not covered by the first words again
        self.window._login_failed("Koofr did not answer in time.")
        self.window.show_page()
        self.window.review("p1")
        self.assertEqual(self.window.login_error.get_text(), "Koofr did not answer in time.")
        self.assertFalse(self.window.email.get_editable())
        self.assertEqual(self.engine.cfg.user, "dev")       # no other account by the way
        self.engine.set_credentials(Credentials("dev", "new"))
        self.window.show_page()
        self.assertEqual(self.window.stack.get_visible_child_name(), "list")

    def test_the_size_is_remembered(self):
        self.window.set_default_size(700, 500)
        self.window.save_state()
        again = MainWindow(None, self.engine)
        self.addCleanup(again.destroy)
        self.assertEqual(again.get_default_size(), (700, 500))

    def test_sign_out_asks_then_forgets_the_password_and_keeps_the_files(self):
        cleared = []
        self.enterContext(mock.patch.object(window_mod.account, "forget_password", cleared.append))
        self.window.sign_out(self.window)
        alert = self.open_dialog()
        self.assertIsInstance(alert, Adw.AlertDialog)
        alert.emit("response", "sign-out")
        self.assertEqual(cleared, ["dev"])
        self.assertIsNone(self.engine.creds)
        self.assertEqual(self.window.stack.get_visible_child_name(), "login")
        self.assertEqual(self.window.email.get_text(), "dev")
        self.assertEqual(sorted(p.name for p in self.local.iterdir()), ["a.txt", "b.txt", "c.txt"])

    def test_a_folder_gone_from_koofr_offers_the_ways_out_and_none_deletes(self):
        self.align()
        self.engine._set_gone("p1", "koofr-empty", tell=False)
        self.engine._set_status(self.pair, self.rt, Status.NEEDS_REPAIR, "empty there")
        self.window.review("p1")
        alert = self.open_dialog()
        self.assertIsInstance(alert, Adw.AlertDialog)
        self.assertEqual(alert.get_heading(), "“work” Is Empty on Koofr")
        self.assertEqual(alert.get_default_response(), "trash")
        alert.emit("response", "upload")
        # Closing leaves the preview running. Cancel it to choose another action.
        button_labelled(self.dialog(PreviewDialog), "Cancel").emit("clicked")
        self.assertTrue(spin_until(lambda: self.rt.preview is None))
        self.window.review("p1")
        self.open_dialog().emit("response", "remove")
        self.assertIsNone(self.engine.cfg.pair("p1"))
        self.assertEqual(sorted(p.name for p in self.local.iterdir() if not p.name.startswith(".")),
                         ["a.txt", "b.txt", "c.txt"])

    def test_signing_in_without_a_password_does_nothing_and_a_failure_is_said(self):
        self.engine.set_credentials(None)
        self.window.show_page()
        self.window._sign_in()
        self.assertTrue(self.window.login_button.get_sensitive())
        self.window._login_failed("wrong password")
        self.assertTrue(self.window.login_error.get_visible())
        self.assertEqual(self.window.login_error.get_label(), "wrong password")

    def test_a_toast_and_a_row_click_open_the_folder(self):
        self.window.toast("hello <b>")          # markup in a name is shown as it is
        self.window.rows["p1"].emit("activated")
        page = self.window.nav.get_visible_page()
        self.assertIsInstance(page, PairPage)
        self.assertEqual(page.pair_id, "p1")


class PreviewDialogTest(WindowCase):
    def test_an_incomplete_preview_does_not_hide_repair_options_after_review(self):
        self.pair.initialized = True
        self.engine._set_status(self.pair, self.rt, Status.NEEDS_REPAIR, "previous problem")
        self.enterContext(mock.patch.object(self.engine, "kept_listings", return_value=[("copy", time.time())]))
        with mock.patch.object(jobs, "refused_paths", side_effect=preflight.UnreadableDirectories(["held"])):
            self.window.open_preview("p1")
            dialog = self.dialog(PreviewDialog)
            self.preview_ready(dialog)
            dialog.force_close()
        self.window.review("p1")
        self.assertTrue(self.dialog(Adw.AlertDialog).has_response("restore"))

    def test_return_to_background_preview_without_another_repair_question(self):
        self.pair.initialized = True
        self.engine._set_status(self.pair, self.rt, Status.NEEDS_REPAIR, "previous problem")
        self.enterContext(mock.patch.object(self.engine, "kept_listings", return_value=[("copy", time.time())]))
        self.window.review("p1")
        question = self.dialog(Adw.AlertDialog)
        self.assertTrue(question.has_response("align"))
        self.assertNotEqual(question.get_default_response(), "restore")
        question.emit("response", "align")
        dialog = self.dialog(PreviewDialog)
        kept = self.rt.preview
        row_titled(dialog.page, "Background", Adw.ButtonRow).emit("activated")
        self.assertTrue(spin_until(lambda: not kept.listeners, 5))
        self.window.banner.update()
        self.assertEqual(self.window.banner.widget.get_button_label(), "Show")
        page = self.window.nav.get_visible_page()
        self.assertEqual(page.action_button.get_label(), "Show Preview")
        # in the background the preview stays in view: the spinner, its
        # words and how far it is; no bar pulsing beside them
        self.assertIs(page.icon.get_visible_child(), page.icon.spinner)
        self.assertEqual(page.status_row.get_title(), "Preparing preview…")
        self.assertIn("Nothing is changed while the preview runs.", page.status_row.get_subtitle())
        self.assertFalse(page.progress_row.get_visible())
        self.assertNotIn("previous problem", page.status_row.get_subtitle())
        page.action_button.emit("clicked")
        self.assertIs(self.rt.preview, kept)
        self.preview_ready(self.dialog(PreviewDialog))
        self.assertFalse(page.progress_row.get_visible())
        self.assertEqual(list(self.remote.iterdir()), [])

    def test_access_denied_preview_cannot_confirm_or_say_ready(self):
        with mock.patch.object(jobs, "refused_paths", side_effect=preflight.UnreadableDirectories(["a&b", "b"])):
            self.window.review("p1")
            dialog = self.dialog(PreviewDialog)
            self.preview_ready(dialog)
            self.assertFalse(dialog.confirm.get_sensitive())
            self.assertIn("2 folders", row_titled(dialog.page, "preview stopped").get_subtitle())
            self.assertIn("Show Folders", titles(dialog.page, Adw.ButtonRow))
            self.assertNotIn("is ready", self.window.banner.widget.get_title())
            self.assertEqual(list(self.remote.iterdir()), [])
            # one way to try again, also once the preview is old: it has
            # nothing to confirm, so nothing "changed since" to refresh
            self.assertEqual([t for t in titles(dialog.page, Adw.ButtonRow) if t in ("Refresh", "Try Again")],
                             ["Try Again"])
            self.engine.invalidate_preview("p1")
            dialog._check_current()
            self.assertIsNone(dialog.outdated_group)
            # the folders, over the preview that found them
            row_titled(dialog.page, "Show Folders", Adw.ButtonRow).emit("activated")
            listing = self.dialog(PathListDialog)
            self.assertEqual(listing.paths, [str(self.local / "a&b"), str(self.local / "b")])
            listing.force_close()

    def test_every_kind_of_change_has_its_icon(self):
        kinds = {section.kind for section in plan_text.sections(Plan())}
        self.assertEqual(set(PreviewDialog.ICONS), kinds)

    def test_the_first_alignment_lists_what_goes_up_and_confirm_runs_it(self):
        self.window.review("p1")
        dialog = self.dialog(PreviewDialog)
        self.assertEqual(dialog.mode, Mode.RESYNC)
        self.assertFalse(dialog.confirm.get_sensitive())        # not before the list is there
        self.preview_ready(dialog)
        self.assertTrue(dialog.confirm.get_sensitive())
        upload = row_titled(dialog.page, "Copied to Koofr")
        self.assertIn("3", upload.get_subtitle())
        upload.emit("activated")                                # the files, as a tree
        self.assertIsInstance(dialog.nav.get_visible_page(), plan_tree.PlanTreePage)
        self.assertEqual(list(self.remote.iterdir()), [])       # a preview changes nothing
        dialog.confirm.emit("clicked")
        self.assertTrue(spin_until(lambda: self.pair.initialized and self.rt.status is Status.OK))
        self.assertIsNone(self.open_dialog())
        self.assertEqual(sorted(p.name for p in self.remote.iterdir()), ["a.txt", "b.txt", "c.txt"])

    def test_cancel_stops_the_preview_and_changes_nothing(self):
        self.window.review("p1")
        dialog = self.dialog(PreviewDialog)
        button_labelled(dialog, "Cancel").emit("clicked")
        self.assertTrue(spin_until(lambda: self.open_dialog() is None))
        self.assertTrue(spin_until(lambda: self.engine.previewing is None))
        self.assertFalse(self.pair.initialized)
        self.assertEqual(list(self.remote.iterdir()), [])

    def test_a_preview_only_says_what_the_next_sync_would_do(self):
        self.align()
        self.engine.set_paused("p1", True)      # no sync of its own gets there first
        (self.local / "new.txt").write_text("new")
        page = self._page()
        page.preview_row.emit("activated")
        dialog = self.dialog(PreviewDialog)
        self.assertIsNone(dialog.confirm)
        self.preview_ready(dialog)
        self.assertIn("1", row_titled(dialog.page, "Copied to Koofr").get_subtitle())
        self.assertFalse((self.remote / "new.txt").exists())

    def test_a_preview_overtaken_by_a_change_cannot_be_confirmed(self):
        self.window.review("p1")
        dialog = self.dialog(PreviewDialog)
        self.preview_ready(dialog)
        self.engine.invalidate_preview("p1")
        dialog._check_current()
        self.assertFalse(dialog.confirm.get_sensitive())
        self.assertIsNotNone(dialog.outdated_group)
        button_labelled(dialog.outdated_group, "Refresh").emit("clicked")
        self.preview_ready(dialog)
        self.assertTrue(dialog.confirm.get_sensitive())

    def _page(self) -> PairPage:
        self.window.show_pair("p1")
        return self.window.nav.get_visible_page()


class PairPageTest(WindowCase):
    def test_show_blocked_folders_and_recheck(self):
        self.pair.initialized = True
        self.engine._wait_for_access(self.pair, self.rt, ("sub/a&b", "sub/file name"))
        page = self.page()
        self.assertEqual(page.action_button.get_label(), "Show Folders")
        self.assertTrue(page.sync_button.get_visible())
        self.assertEqual(page.sync_button.get_tooltip_text(), "Try Again")
        page.action_button.emit("clicked")
        listing = self.dialog(PathListDialog)
        self.assertEqual(listing.get_title(), "Folders Without Read Access")
        blocked = [str(self.local / "sub" / "a&b"), str(self.local / "sub" / "file name")]
        self.assertEqual(listing.paths, blocked)
        self.assertEqual([row.get_title() for row in listing.rows],
                         [ui.escape(ui.display_path(path)) for path in blocked])
        # copied whole, said in the dialog, which stays open
        listing.copy_row.emit("activated")
        self.clipboard.set.assert_called_once_with("\n".join(blocked))
        self.assertIs(self.open_dialog(), listing)
        listing.force_close()
        with mock.patch.object(self.window, "sync_now") as now:
            page.sync_button.emit("clicked")
            now.assert_called_once_with("p1")

    def page(self) -> PairPage:
        self.window.show_pair("p1")
        page = self.window.nav.get_visible_page()
        self.assertIsInstance(page, PairPage)
        return page

    def test_a_folder_waiting_for_its_alignment_offers_it(self):
        page = self.page()
        self.assertEqual(page.action_button.get_label(), "Align…")
        self.assertTrue(page.action_button.get_sensitive())
        self.assertFalse(page.preview_row.get_visible())        # nothing to preview before the alignment
        page.action_button.emit("clicked")
        self.dialog(PreviewDialog)

    def test_keep_in_sync_pauses_and_resumes_the_folder(self):
        self.align()
        page = self.page()
        self.assertEqual(page.action_button.get_label(), "Sync Now")
        page.keep.set_active(False)
        self.assertTrue(self.pair.paused)
        self.assertFalse(page.action_button.get_sensitive())
        page.keep.set_active(True)
        self.assertFalse(self.pair.paused)

    def open_from_row(self, row_name: str, kind) -> None:
        self.align()
        page = self.page()
        row = getattr(page, row_name)
        self.assertTrue(row.get_visible())
        row.emit("activated")
        dialog = self.dialog(kind)
        if isinstance(dialog, VerifyDialog):
            self.assertTrue(spin_until(lambda d=dialog: not d.waiting))
        dialog.force_close()

    # one test a row: a process that ends on Windows says which dialog
    def test_the_exclusions_row_opens_its_dialog(self):
        self.open_from_row("exclusions_row", ExclusionsDialog)

    def test_the_deleted_files_row_opens_the_versions(self):
        self.open_from_row("deleted_row", VersionsDialog)

    def test_the_verify_row_opens_its_dialog(self):
        self.open_from_row("verify_row", VerifyDialog)

    def test_conflicts_and_names_left_out_show_their_rows(self):
        self.align()
        page = self.page()
        self.assertFalse(page.conflicts_row.get_visible())
        self.conflict()
        self.rt.refused = [preflight.Refused("x\U0001F534.txt", False, "emoji")]
        page.update()
        self.assertTrue(page.conflicts_row.get_visible())
        self.assertIn("1 file", page.conflicts_row.get_subtitle())
        self.assertTrue(page.left_out_row.get_visible())
        self.assertEqual(page.action_button.get_label(), "Review…")
        page.conflicts_row.emit("activated")
        self.dialog(ConflictsDialog).force_close()
        page.left_out_row.emit("activated")
        self.dialog(LeftOutDialog).force_close()

    def test_leaving_the_page_stops_following_the_engine(self):
        page = self.page()
        self.assertTrue(page._handlers)
        self.window.nav.pop()
        self.assertTrue(spin_until(lambda: not page._handlers))
        self.engine.emit("pair-changed", "p1")      # no page update on a page gone

    def test_stop_syncing_asks_then_forgets_the_pair(self):
        page = self.page()
        page._remove()
        alert = self.open_dialog()
        self.assertIsInstance(alert, Adw.AlertDialog)
        alert.emit("response", "remove")
        self.assertIsNone(self.engine.cfg.pair("p1"))
        self.assertTrue(spin_until(lambda: not isinstance(self.window.nav.get_visible_page(), PairPage)))
        self.assertEqual(sorted(p.name for p in self.local.iterdir()), ["a.txt", "b.txt", "c.txt"])


class ConflictsDialogTest(WindowCase):
    def test_a_conflict_is_listed_and_resolved_keeping_both(self):
        self.align()
        self.conflict()
        dialog = ConflictsDialog(self.window, "p1")
        dialog.present(self.window)
        row = row_titled(dialog.page, "doc.txt")
        self.assertIn("This computer", row.get_subtitle())
        self.assertIn("Koofr", row.get_subtitle())
        self.assertTrue(dialog.resolve_all.get_visible())
        row.activate_action("conflict.both", None)
        self.assertEqual(self.rt.conflicts, [])
        self.assertEqual(self.engine.conflicts("p1"), [])
        self.assertIn("No conflicts left.", titles(dialog.page))
        self.assertFalse(dialog.resolve_all.get_visible())
        left = sorted(p.name for p in self.local.iterdir() if not p.name.startswith("."))
        self.assertEqual(len(left), 5, left)        # a, b, c and both versions, renamed
        self.assertFalse(any("conflict" in name for name in left), left)


class ResolveAllDialogTest(WindowCase):
    def test_every_conflict_with_one_rule_after_the_list_of_what_happens(self):
        self.align()
        self.conflict("doc.txt")
        self.rt.conflicts += ["two.conflict-local-2026-12-06-1.txt", "two.conflict-koofr-2026-12-06-1.txt"]
        for copy in self.rt.conflicts[2:]:
            (self.local / copy).write_text(copy)
        conflicts_dialog = ConflictsDialog(self.window, "p1")
        conflicts_dialog.present(self.window)
        conflicts_dialog.resolve_all.emit("clicked")
        dialog = self.dialog(ResolveAllDialog)
        self.assertEqual(len(dialog.decisions), 2)
        self.assertEqual(sorted(t for t in titles(dialog.list_group)), ["doc.txt", "two.txt"])
        both = row_titled(dialog.page, "Both, Renamed")
        both.activate()
        self.assertEqual({d.choice for d in dialog.decisions}, {"both"})
        self.assertIn("suggested-action", dialog.confirm.get_css_classes())
        dialog.confirm.emit("clicked")
        self.assertTrue(spin_until(lambda: self.open_dialog() is conflicts_dialog))
        self.assertEqual(self.engine.conflicts("p1"), [])
        self.assertIn("No conflicts left.", titles(conflicts_dialog.page))

    def test_cancel_resolves_nothing(self):
        self.conflict()
        dialog = ResolveAllDialog(self.window, "p1", lambda done, errors: self.fail("resolved"))
        dialog.present(self.window)
        button_labelled(dialog, "Cancel").emit("clicked")
        self.assertTrue(spin_until(lambda: self.open_dialog() is None))
        self.assertEqual(len(self.engine.conflicts("p1")), 1)


class VerifyDialogTest(WindowCase):
    def test_both_sides_the_same_then_a_difference_on_a_page_of_its_own(self):
        self.align()
        dialog = VerifyDialog(self.window, "p1")
        dialog.present(self.window)
        self.assertFalse(dialog.again.get_sensitive())
        self.assertTrue(spin_until(lambda: not dialog.waiting))
        self.assertTrue(any("the same on both sides" in t for t in titles(dialog.page)), titles(dialog.page))
        (self.remote / "only-there.txt").write_text("x")
        dialog.again.emit("clicked")
        self.assertTrue(spin_until(lambda: not dialog.waiting))
        only = row_titled(dialog.page, "Only on Koofr")
        only.emit("activated")
        self.assertIsInstance(dialog.nav.get_visible_page(), plan_tree.PlanTreePage)
        self.assertFalse((self.local / "only-there.txt").exists())     # nothing changed

    def test_closed_while_it_runs_it_goes_on_without_the_dialog(self):
        self.align()
        dialog = VerifyDialog(self.window, "p1")
        dialog.present(self.window)
        dialog.force_close()
        self.assertTrue(spin_until(lambda: self.rt.preview is not None and not self.rt.preview.running))
        self.assertEqual(self.rt.preview.listeners, [])


class KeptCopiesDialogTest(WindowCase):
    def test_a_kept_copy_is_listed_and_opens_its_versions(self):
        self.align()
        versions.keep_aside(self.engine.paths, self.pair, "a.txt", "replaced")
        (self.local / "a.txt").write_text("newer")
        seen = []
        self.engine.connect("versions-changed", lambda _e, pid: seen.append(pid))
        self.engine.refresh_versions("p1")
        self.assertTrue(spin_until(lambda: seen))
        dialog = KeptCopiesDialog(self.window, "p1")
        dialog.present(self.window)
        row = row_titled(dialog.page, "a.txt")
        self.assertIn("1 copy", row.get_subtitle())
        dialog._search("nothing like it")
        self.assertIn("No copy matches.", titles(dialog.page))
        dialog._search("a.t")
        row_titled(dialog.page, "a.txt").emit("activated")
        versions_dialog = self.dialog(VersionsDialog)
        self.assertEqual(versions_dialog.rel, "a.txt")
        self.assertEqual(len(rows(versions_dialog.page)), 1)


class LeftOutAndRenameTest(WindowCase):
    def test_a_name_koofr_refuses_is_renamed_after_the_list(self):
        self.align()
        bad = "x\U0001F534.txt"
        (self.local / bad).write_text("x")
        self.rt.refused = [preflight.Refused(bad, False, "emoji")]
        left_out = LeftOutDialog(self.window, "p1")
        left_out.present(self.window)
        self.assertIn(bad, titles(left_out.page))
        self.assertTrue(left_out.rename_all.get_visible())
        left_out.rename_all.emit("clicked")
        dialog = self.dialog(RenameDialog)
        self.assertIn("x.txt", row_titled(dialog, bad).get_subtitle())
        button_labelled(dialog, "Rename").emit("clicked")
        self.assertTrue(spin_until(lambda: self.open_dialog() is left_out))
        self.assertTrue((self.local / "x.txt").exists())
        self.assertFalse((self.local / bad).exists())
        self.assertIn("Every name is accepted now.", titles(left_out.page))

    def test_rename_cancelled_renames_nothing(self):
        bad = "y\U0001F534.txt"
        (self.local / bad).write_text("y")
        dialog = RenameDialog(self.window, "p1", [preflight.Refused(bad, False, "emoji")],
                              lambda done, errors: self.fail("renamed"))
        dialog.present(self.window)
        button_labelled(dialog, "Cancel").emit("clicked")
        self.assertTrue(spin_until(lambda: self.open_dialog() is None))
        self.assertTrue((self.local / bad).exists())


class ExclusionsDialogTest(WindowCase):
    def test_saved_exclusions_ask_for_a_new_alignment_with_a_preview(self):
        self.align()
        dialog = ExclusionsDialog(self.window, "p1")
        dialog.present(self.window)
        buffer = dialog.text.get_buffer()
        buffer.set_text(buffer.get_text(buffer.get_start_iter(), buffer.get_end_iter(), True) + "\n- *.tmp\n")
        button_labelled(dialog, "Save").emit("clicked")
        self.assertIn("- *.tmp", jobs.read_filters(self.engine.paths, self.pair))
        self.assertTrue(spin_until(lambda: isinstance(self.open_dialog(), PreviewDialog)))

    def test_cancel_keeps_the_exclusions(self):
        before = jobs.read_filters(self.engine.paths, self.pair)
        dialog = ExclusionsDialog(self.window, "p1")
        dialog.present(self.window)
        dialog.text.get_buffer().set_text("- everything/**\n")
        button_labelled(dialog, "Cancel").emit("clicked")
        self.assertTrue(spin_until(lambda: self.open_dialog() is None))
        self.assertEqual(jobs.read_filters(self.engine.paths, self.pair), before)


class AttentionBannerTest(WindowCase):
    def test_a_folder_waiting_for_its_alignment_is_said_and_review_opens_it(self):
        banner = self.window.banner
        self.assertIsInstance(banner, AttentionBanner)
        banner.update()
        self.assertTrue(banner.widget.get_revealed())
        self.assertEqual(banner.widget.get_title(), "“work” is waiting for its first alignment")
        self.assertEqual(banner.widget.get_button_label(), "Review")
        banner.widget.emit("button-clicked")
        self.dialog(PreviewDialog)

    def test_nothing_to_say_once_aligned_and_an_error_offers_try_again(self):
        self.align()
        # A low-space warning on the host disk would have its own banner.
        self.engine.space = None
        self.window.update_overall()
        self.assertFalse(self.window.banner.widget.get_revealed())
        self.engine._set_status(self.pair, self.rt, Status.ERROR, "it broke")
        self.window.update_overall()
        self.assertTrue(self.window.banner.widget.get_revealed())
        self.assertEqual(self.window.banner.widget.get_button_label(), "Try Again")

    def test_two_folders_waiting_are_counted(self):
        other = self.tmp / "local" / "other"
        other.mkdir()
        self.engine.add_pair(str(other), "/other")
        self.window.update_overall()
        self.assertEqual(self.window.banner.widget.get_title(), "2 folders need your attention")


class OverallStatusTest(WindowCase):
    def test_up_to_date_paused_and_resumed(self):
        overall = self.window.overall
        self.assertIsInstance(overall, OverallStatus)
        self.align()
        overall.update()
        self.assertEqual(overall.title.get_label(), "Everything Is Up to Date")
        self.assertFalse(overall.action.get_visible())
        self.engine.set_paused_all(True)
        overall.update()
        self.assertEqual(overall.title.get_label(), "Paused")
        self.assertEqual(overall.action.get_label(), "Resume")
        overall.action.emit("clicked")
        self.assertFalse(self.engine.cfg.paused_all)

    def test_every_folder_waiting_says_so(self):
        self.window.overall.update()
        self.assertEqual(self.window.overall.title.get_label(), "Waiting for You")
        self.assertEqual(self.window.overall.detail.get_label(), "work")


if __name__ == "__main__":
    unittest.main()
