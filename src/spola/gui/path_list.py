"""A list of folders or files of this computer in a dialog: one row a path,
which shows it in the file manager, and the whole list to copy. Nothing of
Spola's own in it: what it lists and why is the caller's."""

from __future__ import annotations

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gtk  # noqa: E402

from spola.i18n import _  # noqa: E402
from .ui import PREVIEW_LIMIT, copy_text, display_path, escape, header_bar, reveal  # noqa: E402


class PathListDialog(Adw.Dialog):
    """`paths` as rows of one list, the only thing that scrolls (the page's
    own scrolling: a list in a box of its own would scroll inside it). A
    row's button opens the folder its path is in, with the path selected,
    and says so if the desktop refuses. The list is copied whole, one path a
    line, and the dialog stays open: the answer is a toast here, over the
    list. The rows themselves do nothing, and the first one has the focus
    when the dialog opens: Return or Space on a list just opened neither
    starts the file manager nor replaces what is in the clipboard."""

    def __init__(self, window, title: str, description: str, paths: list[str]):
        super().__init__(title=title, content_width=480, content_height=480)
        self.window, self.paths = window, list(paths)
        view = Adw.ToolbarView()
        view.add_top_bar(header_bar())
        page = Adw.PreferencesPage()
        # a row under the description, not a button in the header bar: there
        # it leaves no room for the title in a narrow window
        intro = Adw.PreferencesGroup(description=escape(description))
        self.copy_row = Adw.ButtonRow(title=_("Copy Paths"), start_icon_name="edit-copy-symbolic")
        self.copy_row.connect("activated", lambda *_args: copy_text("\n".join(self.paths), self.toasts))
        intro.add(self.copy_row)
        page.add(intro)
        self.group = Adw.PreferencesGroup()
        self.rows: list[Adw.ActionRow] = []
        for path in self.paths[:PREVIEW_LIMIT]:
            # the whole path, on as many lines as it needs: its end tells two folders apart
            row = Adw.ActionRow(title=escape(display_path(path)), title_lines=0)
            row.add_prefix(Gtk.Image(icon_name="folder-symbolic", accessible_role=Gtk.AccessibleRole.PRESENTATION))
            show = Gtk.Button(icon_name="folder-open-symbolic", valign=Gtk.Align.CENTER, css_classes=["flat"],
                              tooltip_text=_("Open Parent Folder"))
            show.update_property([Gtk.AccessibleProperty.LABEL], [_("Open Parent Folder")])
            show.connect("clicked", lambda _button, p=path: reveal(self.window, p, tell=self.toast))
            row.add_suffix(show)
            self.group.add(row)
            self.rows.append(row)
        if len(self.paths) > PREVIEW_LIMIT:
            self.group.add(Adw.ActionRow(title=_("…and {n} more").format(n=len(self.paths) - PREVIEW_LIMIT)))
        page.add(self.group)
        self.toasts = Adw.ToastOverlay(child=page)
        view.set_content(self.toasts)
        self.set_child(view)
        if self.rows:
            self.set_focus(self.rows[0])

    def toast(self, text: str) -> None:
        self.toasts.add_toast(Adw.Toast(title=escape(text), timeout=6))
