"""Both sides compared by size and checksum (app/verify.py): the dialog,
and the few words a folder's page says about the last verification."""

from __future__ import annotations

from typing import TYPE_CHECKING

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gtk  # noqa: E402

from spola.app.rclone import Mode, Outcome  # noqa: E402
from spola.core import filetree  # noqa: E402
from spola.i18n import _, count, ngettext  # noqa: E402
from . import plan_tree  # noqa: E402
from .ui import escape, header_bar, show_in_pair, when  # noqa: E402

if TYPE_CHECKING:
    from .window import MainWindow


def verification_differences(preview) -> int:
    """How many files a kept verification found different, 0 for none or
    for no verification."""
    if preview is None or preview.mode is not Mode.CHECK or preview.outcome is None:
        return 0
    plan = preview.outcome.plan
    return len(plan.upload) + len(plan.download) + len(plan.conflicts) + len(plan.error_paths)


def verification_summary(preview) -> str:
    """"14:20 · the same on both sides", or how many differences; "" when
    there is no verification to tell about."""
    if preview is None or preview.mode is not Mode.CHECK or preview.outcome is None:
        return ""
    n = verification_differences(preview)
    what = ngettext("{n} difference", "{n} differences", n).format(n=count(n)) if n else _("the same on both sides")
    return f"{when(preview.finished)} · {what}"


class VerifyDialog(Adw.Dialog):
    """Both sides compared by size and checksum (verify.py): the same, or
    what differs, each kind on a tree page of its own. Nothing is changed;
    the preview of the next sync says what it would do about them."""

    def __init__(self, window: MainWindow, pair_id: str):
        super().__init__(title=_("Verify Both Sides"), content_width=560, content_height=560)
        self.window, self.engine, self.pair_id = window, window.engine, pair_id
        self.waiting = False
        view = Adw.ToolbarView()
        header = header_bar()
        self.again = Gtk.Button(label=_("Verify Again"), sensitive=False)
        self.again.connect("clicked", lambda *_: self._start(refresh=True))
        header.pack_start(self.again)
        view.add_top_bar(header)
        self.page = Adw.PreferencesPage()
        self.spinner_group = Adw.PreferencesGroup()
        self.progress_row = Adw.ActionRow(title=_("Comparing…"), subtitle_lines=0)
        self.progress_row.add_prefix(Adw.Spinner())
        self.spinner_group.add(self.progress_row)
        self.result_group: Adw.PreferencesGroup | None = None
        self.toasts = Adw.ToastOverlay(child=self.page)
        view.set_content(self.toasts)
        self.nav = Adw.NavigationView()
        self.nav.add(Adw.NavigationPage(title=_("Verify Both Sides"), child=view))
        self.set_child(self.nav)
        self._handler = self.engine.connect("pair-changed",
                                            lambda _e, pid: self._changed() if pid == pair_id else None)
        self.connect("closed", lambda *_: self._closed())
        self._start()

    def _closed(self) -> None:
        self.engine.disconnect(self._handler)
        if self.waiting:
            # closed while it runs: it goes on, and its result is a notification
            self.engine.forget_listener(self.pair_id, self._done)

    def _start(self, refresh: bool = False) -> None:
        if self.result_group is not None:
            self.page.remove(self.result_group)
            self.result_group = None
        if self.spinner_group.get_parent() is None:
            self.page.add(self.spinner_group)
        self.again.set_sensitive(False)
        self.waiting = True
        self.engine.preview(self.pair_id, Mode.CHECK, False, self._done, reason="verify", refresh=refresh)
        self._changed()

    def _changed(self) -> None:
        rt = self.engine.runtime.get(self.pair_id)
        preview = rt.preview if rt else None
        if not self.waiting or preview is None or preview.mode is not Mode.CHECK or not preview.running:
            return
        if rt.task is not preview.task:
            text = (_("Waiting for this folder's sync to finish…") if rt.task is not None
                    else _("Waiting for another preview to finish…"))
        elif rt.run is None:
            text = _("Looking at the files on this computer…")
        else:
            checks = (preview.stats or {}).get("checks") or 0
            text = ngettext("{n} file compared", "{n} files compared", checks).format(n=count(checks))
        self.progress_row.set_subtitle(escape(text))

    def _done(self, outcome: Outcome | None, error: str) -> None:
        self.waiting = False
        self.again.set_sensitive(True)
        if self.spinner_group.get_parent() is not None:
            self.page.remove(self.spinner_group)
        group = Adw.PreferencesGroup()
        if outcome is None:
            row = Adw.ActionRow(title=escape(error or _("The verification failed")), title_lines=3)
            row.add_prefix(Gtk.Image(icon_name="dialog-error-symbolic"))
            group.add(row)
        else:
            plan = outcome.plan
            kinds = ((_("Only on this computer"), plan.upload, False), (_("Only on Koofr"), plan.download, True),
                     (_("Different"), plan.conflicts, False), (_("Could not be compared"), plan.error_paths, False))
            if not any(items for _t, items, _k in kinds):
                row = Adw.ActionRow(title=escape(ngettext("{n} file, the same on both sides",
                                                          "{n} files, the same on both sides", outcome.identical)
                                                 .format(n=count(outcome.identical))),
                                    subtitle=escape(_("Sizes and checksums match. Nothing was changed.")))
                row.add_prefix(Gtk.Image(icon_name="emblem-ok-symbolic"))
                group.add(row)
            else:
                group.set_description(escape(ngettext(
                    "{n} file is the same on both sides; these differ. Nothing was changed: the preview of "
                    "the next sync says what it would do about them.",
                    "{n} files are the same on both sides; these differ. Nothing was changed: the preview of "
                    "the next sync says what it would do about them.", outcome.identical)
                    .format(n=count(outcome.identical))))
                for title, items, on_koofr in kinds:
                    if not items:
                        continue
                    nodes = filetree.build([(path, "", path) for path in items])
                    files, _size = filetree.totals(nodes)
                    row = Adw.ActionRow(title=title, subtitle=escape(plan_tree.amount(files, 0)), activatable=True)
                    row.add_suffix(Gtk.Image(icon_name="go-next-symbolic",
                                             accessible_role=Gtk.AccessibleRole.PRESENTATION))
                    row.connect("activated", lambda _r, t=title, n=nodes, k=on_koofr: self.nav.push(
                        plan_tree.PlanTreePage(t, n, lambda node, k=k: self._show(node.show, k),
                                               _("Open on Koofr") if k else _("Show in the file manager"))))
                    group.add(row)
            rt = self.engine.runtime.get(self.pair_id)
            if rt is not None and rt.preview is not None and rt.preview.stale:
                group.add(Adw.ActionRow(title=escape(_("Files changed since: verify again for the current picture.")),
                                        title_lines=2))
        self.result_group = group
        self.page.add(group)

    def _show(self, path: str, on_koofr: bool) -> None:
        show_in_pair(self.window, self.engine, self.pair_id, path, on_koofr)
