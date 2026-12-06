"""Names Koofr accepts for the files it refuses, listed before anything is
renamed: opened from the preview and from the files left out."""

from __future__ import annotations

import os
from typing import TYPE_CHECKING

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gtk  # noqa: E402

from spola.app import conflicts, preflight  # noqa: E402
from spola.i18n import _  # noqa: E402
from .ui import PREVIEW_LIMIT, escape, header_bar  # noqa: E402

if TYPE_CHECKING:
    from .window import MainWindow


class RenameDialog(Adw.Dialog):
    """Names Koofr accepts for the files it refuses: listed first, renamed on
    this computer once confirmed, synced at the next run."""

    def __init__(self, window: MainWindow, pair_id: str, refused: list, on_done):
        super().__init__(title=_("Rename Files"), content_width=560, content_height=560)
        self.engine, self.pair_id, self.on_done = window.engine, pair_id, on_done
        pair = self.engine.cfg.pair(pair_id)
        self.plan = preflight.rename_plan(pair.local, refused, pair.remote)
        view = Adw.ToolbarView()
        header = header_bar(close=False)
        cancel = Gtk.Button(label=_("Cancel"))
        cancel.connect("clicked", lambda *_: self.close())
        header.pack_start(cancel)
        confirm = Gtk.Button(label=_("Rename"), css_classes=["suggested-action"],
                             sensitive=any(new for _item, new in self.plan))
        confirm.connect("clicked", lambda *_: self._rename())
        header.pack_end(confirm)
        view.add_top_bar(header)
        page = Adw.PreferencesPage()
        group = Adw.PreferencesGroup(description=_(
            "Spola renames them on this computer so that Koofr accepts them, then syncs them. Nothing is deleted."))
        for item, new in self.plan[:PREVIEW_LIMIT]:
            if new:
                subtitle, icon = _("New name: “{name}”").format(name=os.path.basename(new)), "document-edit-symbolic"
            elif item.code == "long-path":
                subtitle, icon = _("No name to suggest: the path is too long, shorten it yourself."), "dialog-question-symbolic"
            else:
                subtitle, icon = _("No name to suggest: rename it yourself."), "dialog-question-symbolic"
            row = Adw.ActionRow(title=escape(item.path), title_lines=2, subtitle=escape(subtitle), subtitle_lines=2)
            row.add_prefix(Gtk.Image(icon_name=icon))
            group.add(row)
        if len(self.plan) > PREVIEW_LIMIT:
            group.add(Adw.ActionRow(title=_("…and {n} more").format(n=len(self.plan) - PREVIEW_LIMIT)))
        page.add(group)
        self.toasts = Adw.ToastOverlay(child=page)
        view.set_content(self.toasts)
        self.set_child(view)

    def _rename(self) -> None:
        try:
            done, errors = self.engine.rename_refused(self.pair_id, [(item.path, new) for item, new in self.plan if new])
        except conflicts.ResolveError as e:
            self.toasts.add_toast(Adw.Toast(title=escape(str(e)), timeout=6))
            return
        self.close()
        self.on_done(done, errors)
