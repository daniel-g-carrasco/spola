"""The conflicts of a folder (a file changed on both sides, kept twice):
one by one, or all at once with one rule."""

from __future__ import annotations

import os
from typing import TYPE_CHECKING

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gio, GLib, Gtk  # noqa: E402

from spola.app import conflicts  # noqa: E402
from spola.i18n import _, ngettext  # noqa: E402
from .ui import PREVIEW_LIMIT, escape, file_details, header_bar, reveal, tell  # noqa: E402

if TYPE_CHECKING:
    from .window import MainWindow


class ConflictsDialog(Adw.Dialog):
    """One row per conflict: the original name, the two copies with size and
    date; the row shows the files in the file manager, the menu decides."""

    def __init__(self, window: MainWindow, pair_id: str):
        super().__init__(title=_("Conflicts"), content_width=560, content_height=520)
        self.window, self.engine, self.pair_id = window, window.engine, pair_id
        view = Adw.ToolbarView()
        header = header_bar()
        self.resolve_all = Gtk.Button(label=_("Resolve All…"))
        self.resolve_all.connect("clicked", lambda *_: ResolveAllDialog(self.window, self.pair_id,
                                                                        self._resolved).present(self))
        header.pack_start(self.resolve_all)
        view.add_top_bar(header)
        self.page = Adw.PreferencesPage()
        view.set_content(self.page)
        self.toasts = Adw.ToastOverlay(child=view)
        self.set_child(self.toasts)
        self.group: Adw.PreferencesGroup | None = None
        self._shown: list[conflicts.Conflict] | None = None
        self._handler = self.engine.connect("pair-changed", lambda _e, pid: self._fill() if pid == pair_id else None)
        self.connect("closed", lambda *_: self.engine.disconnect(self._handler))
        self._fill()

    def _fill(self) -> None:
        items = self.engine.conflicts(self.pair_id)
        if items == self._shown:
            # the pair changed in another way (a run's progress, say): the
            # rows stay, and so does a menu the user has open
            return
        self._shown = items
        if self.group is not None:
            self.page.remove(self.group)
        pair = self.engine.cfg.pair(self.pair_id)
        self.group = Adw.PreferencesGroup(description=_(
            "These files were changed both here and on Koofr before the two versions met: both are kept. "
            "Choose which one goes on under the original name; the other one is kept here among the "
            "folder's kept copies, and goes to Koofr's trash there."))
        if not items:
            self.group.add(Adw.ActionRow(title=_("No conflicts left.")))
        self.resolve_all.set_visible(bool(items))
        for conflict in items:
            row = Adw.ActionRow(title=GLib.markup_escape_text(conflict.original), title_lines=2,
                                activatable=True, tooltip_text=_("Show in the file manager"))
            parts = []
            if conflict.local:
                parts.append(_("This computer: {details}").format(details=file_details(conflict.local)))
            if conflict.koofr:
                parts.append(_("Koofr: {details}").format(details=file_details(conflict.koofr)))
            row.set_subtitle(GLib.markup_escape_text("\n".join(parts)))
            row.add_prefix(Gtk.Image(icon_name="dialog-warning-symbolic", css_classes=["warning"]))
            first = conflict.copies[0]
            row.connect("activated", lambda _r, c=first: reveal(self.window, os.path.join(pair.local, c.path)))
            group = Gio.SimpleActionGroup()
            menu = Gio.Menu()
            for choice, text in (("local", _("Keep This Computer's")), ("koofr", _("Keep Koofr's")),
                                 ("both", _("Keep Both, Renamed"))):
                action = Gio.SimpleAction.new(choice, None)
                action.connect("activate", lambda _a, _p, c=conflict, ch=choice: self._resolve(c, ch))
                action.set_enabled((choice != "local" or conflict.local is not None)
                                   and (choice != "koofr" or conflict.koofr is not None))
                group.add_action(action)
                menu.append(text, f"conflict.{choice}")
            row.insert_action_group("conflict", group)
            button = Gtk.MenuButton(label=_("Resolve"), menu_model=menu, valign=Gtk.Align.CENTER)
            row.add_suffix(button)
            self.group.add(row)
        self.page.add(self.group)

    def _resolve(self, conflict: conflicts.Conflict, choice: str) -> None:
        try:
            self.engine.resolve_conflict(self.pair_id, conflict, choice)
        except (conflicts.ResolveError, OSError) as e:
            self.toasts.add_toast(Adw.Toast(title=escape(str(e)), timeout=6))

    def _resolved(self, done: int, errors: list[str]) -> None:
        self._fill()
        tell(self.toasts, ngettext("{n} conflict resolved", "{n} conflicts resolved", done).format(n=done) if done else "",
             errors)


class ResolveAllDialog(Adw.Dialog):
    """Every conflict of a folder with one rule. What happens to each file is
    listed before anything is done; what the rule cannot decide is left to
    the user."""

    ICONS = {conflicts.LOCAL: "computer-symbolic", conflicts.KOOFR: "folder-remote-symbolic",
             conflicts.BOTH: "edit-copy-symbolic", None: "dialog-question-symbolic"}

    def __init__(self, window: MainWindow, pair_id: str, on_done):
        super().__init__(title=_("Resolve All Conflicts"), content_width=560, content_height=620)
        self.engine, self.pair_id, self.on_done = window.engine, pair_id, on_done
        self.decisions: list[conflicts.Decision] = []
        view = Adw.ToolbarView()
        header = header_bar(close=False)
        cancel = Gtk.Button(label=_("Cancel"))
        cancel.connect("clicked", lambda *_: self.close())
        header.pack_start(cancel)
        self.confirm = Gtk.Button(label=_("Resolve"))
        self.confirm.connect("clicked", lambda *_: self._resolve())
        header.pack_end(self.confirm)
        view.add_top_bar(header)

        self.page = Adw.PreferencesPage()
        group = Adw.PreferencesGroup(title=_("Which Version to Keep"), description=_(
            "A version that is not kept stays among the folder's kept copies here and goes to Koofr's trash, "
            "where you can get it back."))
        first = None
        for rule, title, subtitle in ((conflicts.NEWER, _("The Newer One"), _("By modification date")),
                                      (conflicts.LOCAL, _("This Computer's"), ""),
                                      (conflicts.KOOFR, _("Koofr's"), ""),
                                      (conflicts.BOTH, _("Both, Renamed"), _("Nothing is set aside"))):
            check = Gtk.CheckButton(valign=Gtk.Align.CENTER, group=first)
            first = first or check
            row = Adw.ActionRow(title=title, subtitle=subtitle, activatable_widget=check)
            row.add_prefix(check)
            check.connect("toggled", lambda c, r=rule: self._show(r) if c.get_active() else None)
            group.add(row)
        self.page.add(group)
        self.list_group: Adw.PreferencesGroup | None = None
        self.toasts = Adw.ToastOverlay(child=self.page)
        view.set_content(self.toasts)
        self.set_child(view)
        first.set_active(True)

    def _show(self, rule: str) -> None:
        self.decisions = [conflicts.decide(c, rule) for c in self.engine.conflicts(self.pair_id)]
        if self.list_group is not None:
            self.page.remove(self.list_group)
        decided = sum(1 for d in self.decisions if d.choice)
        left = len(self.decisions) - decided
        self.list_group = Adw.PreferencesGroup(title=_("What Happens"))
        if left:
            self.list_group.set_description(ngettext(
                "{n} file is left to you: the rule cannot decide it.",
                "{n} files are left to you: the rule cannot decide them.", left).format(n=left))
        for decision in self.decisions[:PREVIEW_LIMIT]:
            row = Adw.ActionRow(title=escape(decision.conflict.original), title_lines=2,
                                subtitle=escape(decision.reason), subtitle_lines=2)
            row.add_prefix(Gtk.Image(icon_name=self.ICONS[decision.choice]))
            self.list_group.add(row)
        if len(self.decisions) > PREVIEW_LIMIT:
            self.list_group.add(Adw.ActionRow(title=_("…and {n} more").format(n=len(self.decisions) - PREVIEW_LIMIT)))
        self.page.add(self.list_group)
        self.confirm.set_sensitive(decided > 0)
        drops = any(d.choice in (conflicts.LOCAL, conflicts.KOOFR) for d in self.decisions)
        self.confirm.set_css_classes(["destructive-action" if drops else "suggested-action"])

    def _resolve(self) -> None:
        try:
            done, errors = self.engine.resolve_conflicts(self.pair_id, self.decisions)
        except conflicts.ResolveError as e:
            self.toasts.add_toast(Adw.Toast(title=escape(str(e)), timeout=6))
            return
        self.close()
        self.on_done(done, errors)
