"""The preview of a run before it is confirmed (or only to see what the next
sync would do): what each kind of change touches, as a tree of folders."""

from __future__ import annotations

import time
from typing import TYPE_CHECKING

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, GLib, Gtk  # noqa: E402

from spola.app import plan_text, preflight  # noqa: E402
from spola.app.rclone import Mode, Outcome, Result  # noqa: E402
from spola.core import filetree  # noqa: E402
from spola.i18n import _, count, ngettext  # noqa: E402
from . import plan_tree  # noqa: E402
from .ui import escape, header_bar, show_in_pair, tell, when  # noqa: E402
from .rename_dialog import RenameDialog  # noqa: E402

if TYPE_CHECKING:
    from .window import MainWindow


class PreviewDialog(Adw.Dialog):
    """What a run would do, from a dry run the engine keeps: the dialog can be
    closed while it runs (it goes on, and Spola says when it is ready),
    opened again at once, or stopped for good with Cancel. `confirm_label`
    None means information only."""

    # the theme's own transfer icons (Adwaita's go-up and go-down are
    # chevrons, which next to a row's chevron read as "expand")
    ICONS = {"upload": "send-to-symbolic", "download": "folder-download-symbolic",
             "moved_remote": "go-jump-symbolic", "moved_local": "go-jump-symbolic",
             "replace_local": "document-revert-symbolic", "delete_local": "user-trash-symbolic",
             "delete_remote": "user-trash-symbolic", "conflicts": "dialog-warning-symbolic",
             "refused": "action-unavailable-symbolic"}

    def __init__(self, window: MainWindow, pair_id: str, mode: Mode, force: bool,
                 title: str, explanation: str, confirm_label: str | None):
        super().__init__(title=title, content_width=560, content_height=600)
        self.window, self.engine = window, window.engine
        self.pair_id, self.mode, self.force = pair_id, mode, force
        self.waiting = self.closing = self.short_of_space = False
        view = Adw.ToolbarView()
        header = header_bar(close=confirm_label is None)
        if confirm_label:
            cancel = Gtk.Button(label=_("Cancel"))
            cancel.connect("clicked", lambda *_: self._cancel())
            header.pack_start(cancel)
            self.confirm = Gtk.Button(label=confirm_label, css_classes=["suggested-action"], sensitive=False)
            self.confirm.connect("clicked", lambda *_: self._confirm())
            header.pack_end(self.confirm)
        else:
            self.confirm = None
        view.add_top_bar(header)

        self.page = Adw.PreferencesPage()
        intro = Adw.PreferencesGroup(description=explanation)
        self.page.add(intro)
        # while it runs: how far it is, and the way out that lets it go on
        self.spinner_group = Adw.PreferencesGroup()
        self.spinner_row = Adw.ActionRow(title=_("Comparing the two folders…"),
                                         subtitle=_("Nothing is changed while the preview runs."), subtitle_lines=2)
        self.spinner_row.add_prefix(Adw.Spinner())
        self.spinner_group.add(self.spinner_row)
        background = Adw.ButtonRow(title=_("Continue in Background"))
        background.connect("activated", lambda *_: self.close())
        self.spinner_group.add(background)
        self.info_group: Adw.PreferencesGroup | None = None
        self.result_group: Adw.PreferencesGroup | None = None
        self.toasts = Adw.ToastOverlay(child=self.page)
        view.set_content(self.toasts)
        # each kind of change opens on a page of its own, as a tree of folders
        self.nav = Adw.NavigationView()
        self.nav.add(Adw.NavigationPage(title=title, child=view))
        self.set_child(self.nav)
        self.shown: Outcome | None = None          # the outcome on screen
        self.outdated_group: Adw.PreferencesGroup | None = None
        self.links_group: Adw.PreferencesGroup | None = None
        self._handler = self.engine.connect("pair-changed",
                                            lambda _e, pid: self._changed() if pid == pair_id else None)
        # the preview ages too: after its time, Confirm would act on an old picture
        self._tick = GLib.timeout_add_seconds(30, lambda: self._check_current() or True)
        self.connect("closed", lambda *_: self._closed())
        self._start()

    def _start(self, refresh: bool = False) -> None:
        for group in (self.info_group, self.result_group, self.outdated_group, self.links_group):
            if group is not None:
                self.page.remove(group)
        self.info_group = self.result_group = self.outdated_group = self.links_group = None
        self.shown = None
        if self.spinner_group.get_parent() is None:
            self.page.add(self.spinner_group)
        if self.confirm is not None:
            self.confirm.set_sensitive(False)
            self.confirm.set_css_classes(["suggested-action"])
        self.waiting = True
        self.engine.preview(self.pair_id, self.mode, self.force, self._done, refresh=refresh)
        self._progress()

    def _progress(self) -> None:
        """While it runs: waiting its turn, looking at this computer, then how
        many files and folders it has listed on both sides."""
        rt = self.engine.runtime.get(self.pair_id)
        preview = rt.preview if rt else None
        if not self.waiting or preview is None or not preview.running:
            return
        if rt.task is not preview.task:
            text = (_("Waiting for this folder's sync to finish…") if rt.task is not None
                    else _("Waiting for another preview to finish…"))
        elif rt.run is None:
            text = _("Looking at the files on this computer…")
        else:
            listed = int((preview.stats or {}).get("listed") or 0)
            text = (ngettext("{n} file or folder compared so far", "{n} files and folders compared so far",
                             listed).format(n=count(listed)) if listed else _("Listing the files on both sides…"))
        self.spinner_row.set_subtitle(escape(text + "\n" + _("Nothing is changed while the preview runs.")))

    def _changed(self) -> None:
        if self.waiting:
            self._progress()
        else:
            self._check_current()

    def _check_current(self) -> None:
        """Shown and finished: is the preview on screen still the one the
        engine keeps, fresh and not overtaken by a change? Otherwise Confirm
        goes off, and the way to go on is to prepare it again."""
        if self.confirm is None or self.waiting or self.closing or self.shown is None or self.outdated_group:
            return
        rt = self.engine.runtime.get(self.pair_id)
        preview = rt.preview if rt else None
        if preview is not None and preview.outcome is self.shown and preview.fresh() and not preview.stale:
            return
        self.confirm.set_sensitive(False)
        group = self.outdated_group = Adw.PreferencesGroup()
        row = Adw.ActionRow(title=escape(_("Something Changed Since This Preview")),
                            subtitle=escape(_("What the sync would do may differ now: look at it again before confirming.")),
                            subtitle_lines=3)
        row.add_prefix(Gtk.Image(icon_name="dialog-warning-symbolic", css_classes=["warning"]))
        refresh = Gtk.Button(label=_("Refresh"), valign=Gtk.Align.CENTER, css_classes=["suggested-action"])
        refresh.connect("clicked", lambda *_: self._start(refresh=True))
        row.add_suffix(refresh)
        group.add(row)
        self.page.add(group)

    def _links(self, outcome: Outcome) -> None:
        """The public links this run would remove on Koofr, before the list
        of what it does: Koofr removes a link with what it points to."""
        rt = self.engine.runtime.get(self.pair_id)
        preview = rt.preview if rt else None
        risks = preview.links_at_risk if preview is not None and preview.outcome is outcome else ()
        if not risks:
            return
        group = self.links_group = Adw.PreferencesGroup(title=escape(plan_text.links_title()),
                                                        description=escape(plan_text.links_explanation()))
        for risk in risks:
            parts = [plan_text.opened(risk.opened), plan_text.link_successor(risk)]
            row = Adw.ActionRow(title=escape(risk.path), subtitle=escape("\n".join(filter(None, parts))), title_lines=0,
                                subtitle_lines=0)
            row.add_prefix(Gtk.Image(icon_name="dialog-warning-symbolic", css_classes=["warning"]))
            group.add(row)
        self.page.add(group)

    def _closed(self) -> None:
        GLib.source_remove(self._tick)
        self.engine.disconnect(self._handler)
        if self.waiting and not self.closing:
            # closed while it runs: it goes on, and tells the user when it is ready
            self.engine.forget_listener(self.pair_id, self._done)

    def _cancel(self) -> None:
        self.closing = True
        if self.waiting:
            self.engine.cancel_preview(self.pair_id)
        self.close()

    def _done(self, outcome: Outcome | None, error: str) -> None:
        if self.closing:
            return
        self.waiting = False
        if self.spinner_group.get_parent() is not None:
            self.page.remove(self.spinner_group)
        group = self.result_group = Adw.PreferencesGroup()
        if outcome is None:
            self.page.add(group)
            group.add(Adw.ActionRow(title=_("The preview failed"), subtitle=GLib.markup_escape_text(error)))
            return
        plan = outcome.plan
        self.shown = outcome
        self._info(outcome)
        self._links(outcome)
        self.page.add(group)
        if outcome.result is not Result.OK and not plan.empty:
            group.set_description(_("Note: {message}").format(message=outcome.message))
        elif outcome.result is not Result.OK:
            group.add(Adw.ActionRow(title=_("The preview stopped"),
                                    subtitle=GLib.markup_escape_text(outcome.message or ""), subtitle_lines=4))
            return
        if plan.empty:
            group.add(Adw.ActionRow(title=plan_text.nothing_to_do()))
        elif self.force and (plan.moved_remote or plan.moved_local) and not group.get_description():
            group.set_description(_("Moved and renamed files count as deletions for the safety check, "
                                    "but they are moved the same way on the other side, not deleted."))
        rt = self.engine.runtime.get(self.pair_id)
        why = {r.path: preflight.refused_reason(r.code, r.other) for r in (rt.pending_refused if rt else [])}
        # the files of the last run, here and on Koofr: how much of each folder a change touches
        preview = rt.preview if rt else None
        bases = preview.bases if preview is not None and preview.outcome is outcome else None
        base_counts = preview.base_counts if bases is not None else None     # counted in the preparing thread
        for section in plan_text.sections(plan):
            paths, title, on_koofr, icon = section.items, section.title, section.on_koofr, self.ICONS[section.kind]
            if not paths:
                continue
            entries = []
            for entry in paths:
                if section.moves:
                    # a move: shown where it goes, with where it was; here the
                    # file is still where it was if Koofr moved it, already
                    # moved if this computer did
                    old, path = entry
                    here = path if section.kind == "moved_remote" else old
                    entries.append((path, _("From “{path}”").format(path=old), here))
                else:
                    # a left-out name says why: most of them look perfectly normal
                    entries.append((entry, why.get(entry, "") if section.kind == "refused" else "", entry))
            base = bases[section.side] if bases is not None else None
            counted = base_counts[section.side] if base_counts is not None else None
            nodes = filetree.build(entries, plan.sizes, plan.folders, base, counted)
            files, size = filetree.totals(nodes)
            if section.kind in ("upload", "download"):
                size = size or (plan.upload_bytes if section.kind == "upload" else plan.download_bytes)
            subtitle = plan_tree.amount(files, size)
            if base is not None:
                part = filetree.share(files, filetree.whole([e[0] for e in entries], base))
                subtitle += f" · {part}" if part else ""
            row = Adw.ActionRow(title=title, subtitle=escape(subtitle), title_lines=2, activatable=True)
            row.add_prefix(Gtk.Image(icon_name=icon))
            row.add_suffix(Gtk.Image(icon_name="go-next-symbolic", accessible_role=Gtk.AccessibleRole.PRESENTATION))
            row.connect("activated", lambda _r, t=title, n=nodes, k=on_koofr: self.nav.push(plan_tree.PlanTreePage(
                t, n, lambda node, k=k: self._show(node.show, k),
                _("Open on Koofr") if k else _("Show in the file manager"))))
            group.add(row)
        pair = self.engine.cfg.pair(self.pair_id)
        if plan.refused and rt is not None and pair is not None and any(
                new for _item, new in preflight.rename_plan(pair.local, rt.pending_refused, pair.remote)):
            rename = Adw.ButtonRow(title=_("Rename Them…"))
            refused = list(rt.pending_refused)
            rename.connect("activated", lambda *_: RenameDialog(self.window, self.pair_id, refused,
                                                                self._renamed).present(self))
            group.add(rename)
        if self.confirm is not None:
            self.confirm.set_sensitive(True)
            if plan.delete_remote or plan.delete_local:
                self.confirm.set_css_classes(["destructive-action"])
            elif self.short_of_space:
                self.confirm.set_css_classes([])       # possible, no longer the obvious choice

    def _info(self, outcome: Outcome) -> None:
        """Above the lists: whether Koofr has room for what goes up, and how
        old the preview is when it was kept from earlier."""
        self.short_of_space = False
        rt = self.engine.runtime.get(self.pair_id)
        preview = rt.preview if rt else None
        group, rows = Adw.PreferencesGroup(), 0
        plan = outcome.plan
        free = preview.free_bytes if preview is not None and preview.outcome is outcome else None
        if plan.upload_bytes and free is not None:
            needed, room = GLib.format_size(plan.upload_bytes), GLib.format_size(free)
            row = Adw.ActionRow(subtitle_lines=4)
            if plan.upload_bytes > free:
                self.short_of_space = True
                row.set_title(escape(_("Not Enough Space on Koofr")))
                row.set_subtitle(escape(_(
                    "{needed} to upload, {free} free. Leave some folders out (Exclusions) or make room on Koofr "
                    "first: otherwise the sync stops when Koofr is full.").format(needed=needed, free=room)))
                row.add_prefix(Gtk.Image(icon_name="dialog-warning-symbolic", css_classes=["error"]))
            else:
                row.set_title(escape(_("Space on Koofr")))
                row.set_subtitle(escape(_("{needed} to upload, {free} free").format(needed=needed, free=room)))
                row.add_prefix(Gtk.Image(icon_name="drive-harddisk-symbolic"))
            group.add(row)
            rows += 1
        if preview is not None and preview.outcome is outcome and time.time() - preview.finished > 60:
            row = Adw.ActionRow(title=escape(_("Prepared at {time}").format(time=when(preview.finished))),
                                subtitle=escape(_("Changes made since then are not in this list.")))
            refresh = Gtk.Button(label=_("Refresh"), valign=Gtk.Align.CENTER)
            refresh.connect("clicked", lambda *_: self._start(refresh=True))
            row.add_suffix(refresh)
            group.add(row)
            rows += 1
        if rows:
            self.info_group = group
            self.page.add(group)

    def _renamed(self, done: int, errors: list[str]) -> None:
        """The names changed: what the run would do changed too."""
        tell(self.toasts, ngettext("{n} file renamed", "{n} files renamed", done).format(n=count(done)) if done else "",
             errors)
        self._start(refresh=True)

    def _show(self, path: str, on_koofr: bool) -> None:
        show_in_pair(self.window, self.engine, self.pair_id, path, on_koofr)

    def _confirm(self) -> None:
        if not self.engine.confirm(self.pair_id, self.mode, self.force):
            # the preview was overtaken while the dialog was open: again, before confirming
            tell(self.toasts, _("The preview is no longer current: it is prepared again."), [])
            self._start(refresh=True)
            return
        pair = self.engine.cfg.pair(self.pair_id)
        if pair is not None and self.engine.confirmed_waiting(self.pair_id) and self.engine.active is not None:
            # another folder is syncing: the confirmation is not lost, it waits
            self.window.toast(_("“{name}” confirmed: it starts as soon as the sync in progress is done")
                              .format(name=pair.name))
        self.close()
