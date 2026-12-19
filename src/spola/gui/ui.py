"""What the window, its pages and dialogs share: status names and icons,
the one-line status of a pair, paths shown the GNOME way, threads, a file
shown in the file manager, a text copied."""

from __future__ import annotations

import os
import threading
from pathlib import Path

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gdk, Gio, GLib, Gtk  # noqa: E402

from spola import APP_ID, WINDOWS  # noqa: E402
from spola.app import conflicts, koofr_api  # noqa: E402
from spola.core import places  # noqa: E402
from spola.app.pair_status import status_text  # noqa: E402
from spola.app.engine import Engine, Status  # noqa: E402
from spola.i18n import _, count, ngettext  # noqa: E402
from spola.app.log import complain  # noqa: E402
from spola.app.paths import nearest_folder  # noqa: E402
from spola.core.progress import progress_fraction, progress_text, time_left  # noqa: E402,F401 (used by the window and the tray)
from spola.app.rclone import Result, describe  # noqa: E402

PREVIEW_LIMIT = 300


def header_bar(close: bool = True, page: bool = False) -> Adw.HeaderBar:
    """Every header bar of Spola is made here. A dialog's has its close
    button, or none (`close` False) when Cancel and a button that confirms
    are the only ways out. A page of the main window (`page`) has the
    window's buttons; on Windows it is a toolbar under the system title
    bar, which has them (tests/test_header_bars.py keeps every header bar
    coming from here)."""
    if not close or (page and WINDOWS):
        return Adw.HeaderBar(show_start_title_buttons=False, show_end_title_buttons=False)
    return Adw.HeaderBar()


STATUS_ICONS = {
    Status.OK: "-synced-symbolic",
    Status.SYNCING: "-syncing-symbolic",
    Status.PENDING: "-syncing-symbolic",
    Status.PAUSED: "-paused-symbolic",
    Status.NEEDS_SETUP: "-paused-symbolic",
    Status.ERROR: "-error-symbolic",
    Status.NEEDS_REPAIR: "-error-symbolic",
    Status.NEEDS_CONFIRMATION: "-attention-symbolic",
    Status.CONFLICTS: "-attention-symbolic",
    Status.SKIPPED: "-attention-symbolic",
}

def status_icon(status: Status) -> str:
    return APP_ID + STATUS_ICONS[status]


BADGES = {
    Status.OK: "synced", Status.SYNCING: "syncing", Status.PENDING: "syncing", Status.PAUSED: "paused",
    Status.NEEDS_SETUP: "attention", Status.NEEDS_CONFIRMATION: "attention", Status.CONFLICTS: "attention",
    Status.SKIPPED: "attention", Status.ERROR: "error", Status.NEEDS_REPAIR: "error",
}


def status_badge(status: Status) -> str:
    """The full-colour version: blue while syncing, orange to look at, red
    for errors, green and grey for up to date and paused."""
    return f"{APP_ID}-status-{BADGES[status]}"


def tray_icon(status: Status) -> str:
    """Always in the panel's own colour, like the panel's other icons (the
    symbolic ones): the state shows in the shape, the arrows while syncing,
    the mark when something needs you, the cross on errors. The coloured
    badges stay for the window, the notifications and Windows, whose
    taskbar does not recolour icons."""
    return status_icon(status)


def status_css(status: Status) -> list[str]:
    """Colour only where something is wrong: a list of green ticks says less
    than a quiet list with one orange icon."""
    if status in (Status.ERROR, Status.NEEDS_REPAIR):
        return ["error"]
    if status in (Status.NEEDS_CONFIRMATION, Status.CONFLICTS, Status.SKIPPED, Status.NEEDS_SETUP):
        return ["warning"]
    return ["dim-label"]


def visible_preview(rt):
    """Keep a review visible until seen. A background verification has its own UI."""
    preview = rt.preview
    if (preview and preview.reason in ("preview", "ahead") and rt.status is not Status.SYNCING
            and (preview.running or (preview.fresh() and not preview.seen))):
        return preview
    return None


def preview_progress(rt) -> str:
    preview = rt.preview
    if rt.task is not preview.task:
        return (_("Waiting for this folder's sync to finish…") if rt.task is not None
                else _("Waiting for another preview to finish…"))
    if rt.run is None:
        return _("Looking at the files on this computer…")
    listed = int((preview.stats or {}).get("listed") or 0)
    if not listed:
        return _("Listing the files on both sides…")
    return ngettext("{n} file or folder compared so far", "{n} files and folders compared so far",
                    listed).format(n=count(listed))


def pair_status_text(engine: Engine, pair_id: str) -> str:
    """The status of one pair: a run the user confirmed, waiting its turn,
    says so (not just "changes waiting")."""
    rt = engine.runtime.get(pair_id)
    if rt is None:
        return ""
    if preview := visible_preview(rt):
        if preview.running:
            return _("Preparing preview…")
        return _("Preview ready") if preview.outcome.complete else _("The preview stopped")
    if rt.status is Status.PENDING and engine.confirmed_waiting(pair_id):
        return _("Confirmed")
    if rt.status is Status.NEEDS_REPAIR and rt.gone:
        return {"koofr-gone": _("No longer on Koofr"), "koofr-empty": _("Empty on Koofr"),
                "here-empty": _("Empty on this computer")}[rt.gone]
    if rt.status is Status.SYNCING and rt.run is not None and rt.run.stopping:
        return _("Stopping…")
    return status_text(rt.status)


def when(timestamp: float) -> str:
    """10:42 today, 9 Oct otherwise."""
    moment = GLib.DateTime.new_from_unix_local(int(timestamp))
    today = GLib.DateTime.new_now_local()
    same_day = (moment.get_year(), moment.get_day_of_year()) == (today.get_year(), today.get_day_of_year())
    return moment.format("%H:%M" if same_day else "%-d %b")


def syncing_for_real(engine: Engine, pair_id: str) -> bool:
    rt = engine.runtime.get(pair_id)
    return bool(rt and rt.status is Status.SYNCING and not (rt.task and rt.task.dry_run))


def status_detail(engine: Engine, pair_id: str, short: bool) -> str:
    """What goes after the status: the progress, how many conflicts, when
    the last sync was. `short` is for the list (one line), else the pair page."""
    rt = engine.runtime.get(pair_id)
    if rt is None:
        return ""
    if preview := visible_preview(rt):
        if preview.running:
            progress = preview_progress(rt)
            return progress if short else progress + "\n" + _("Nothing is changed while the preview runs.")
        if not preview.outcome.complete:
            return preview.outcome.message or _("The preview failed")
        return preview_summary(preview)
    if rt.status is Status.SYNCING:
        if syncing_for_real(engine, pair_id):
            return progress_text(rt.stats, rt.activity.deletes_queued)[0]
        return rt.message
    if rt.status is Status.PENDING and (other := engine.waits_behind(pair_id)):
        # one folder syncs at a time: "changes waiting" alone would not say for what
        return (_("after “{name}”") if short else _("It starts as soon as “{name}” is done.")).format(name=other)
    if rt.status is Status.PENDING and engine.confirmed_waiting(pair_id):
        return _("starts after the sync in progress") if short else \
            _("It starts as soon as the sync in progress is done.")
    if rt.status is Status.CONFLICTS:
        n = len(engine.conflicts(pair_id))           # conflicts, not copies
        return ngettext("{n} file", "{n} files", n).format(n=n)
    if rt.status is Status.SKIPPED:
        n = len(rt.refused)
        return ngettext("{n} file left out", "{n} files left out", n).format(n=n)
    if rt.status in (Status.NEEDS_SETUP, Status.NEEDS_REPAIR, Status.NEEDS_CONFIRMATION):
        # what the review will show, once its preview is ready (prepared ahead);
        # a side with nothing left: its short status says it in the list
        base = rt.message if rt.message != status_text(rt.status) and not (rt.gone and short) else ""
        return " · ".join(part for part in (base, preview_summary(rt.preview)) if part)
    if rt.status is Status.OK and rt.last_sync:
        if rt.watcher is not None and rt.watcher.overflow:
            # too many folders to watch them all: changes in the rest wait for the periodic check
            note = _("large folder: some changes are picked up at the periodic check")
            return (when(rt.last_sync) + " · " + note) if short else _("Last sync: {time}").format(
                time=when(rt.last_sync)) + " · " + note
        if short:
            return when(rt.last_sync)
        line = _("Last sync: {time}").format(time=when(rt.last_sync))
        summary = describe(rt.last_outcome.plan) if rt.last_outcome and rt.last_outcome.result is Result.OK else ""
        return f"{line}: {summary}" if summary else line
    if rt.message and rt.message != status_text(rt.status):
        return rt.message
    return ""


def preview_summary(preview) -> str:
    """A kept preview in a few words: being prepared, or what it found."""
    if preview is None:
        return ""
    if preview.running:
        return _("preparing the preview…")
    if not preview.fresh():
        return ""
    if not preview.outcome.complete:
        return _("The preview stopped")
    plan = preview.outcome.plan
    if plan.empty:
        return _("nothing to do")
    parts = [describe(plan)]
    size = plan.upload_bytes + plan.download_bytes
    if size:
        parts.append(GLib.format_size(size))
    if preview.free_bytes is not None and plan.upload_bytes > preview.free_bytes:
        parts.append(_("not enough space on Koofr"))
    return " · ".join(parts)


def status_line(engine: Engine, pair_id: str) -> str:
    rt = engine.runtime.get(pair_id)
    if rt is None:
        return ""
    detail = status_detail(engine, pair_id, short=True)
    return pair_status_text(engine, pair_id) + (" · " + detail if detail else "")


def _homes() -> tuple[str, str]:
    # as written and as it really is (/home is /var/home on Fedora Atomic)
    return str(Path.home()), os.path.realpath(Path.home())


def display_path(path: str) -> str:
    """~/data/work for a path in the home folder (on Windows whatever the
    case and the separators), the path itself anywhere else."""
    for home in _homes():
        shown = places.home_relative(path, home)
        if shown != path:
            return shown
    return path


def place_name(folder: str) -> str:
    """Where a synced folder lives, for a group title: the home folder by
    its name (a lone "~" says nothing), anything else as ~/path."""
    if any(places.local_key(folder) == places.local_key(home) for home in _homes()):
        return _("Home Folder")
    return display_path(folder)


def reveal(window, path: str, tell=None) -> None:
    """Show the file in the file manager, selected (the OpenURI portal's
    OpenDirectory inside the sandbox); a file that is not there any more
    opens the nearest folder that is. What goes wrong is said with `tell`
    (a dialog's own toast), else in the window."""
    _desktop_file(window, path, reveal=True, tell=tell)


def open_path(window, path: str, tell=None, *, nearest=False) -> None:
    """The file or folder with the default app."""
    _desktop_file(window, path, reveal=False, tell=tell, nearest=nearest)


def dialog_cancelled(error: GLib.Error) -> bool:
    return (error.matches(Gtk.DialogError.quark(), Gtk.DialogError.CANCELLED) or
            error.matches(Gtk.DialogError.quark(), Gtk.DialogError.DISMISSED) or
            error.matches(Gio.io_error_quark(), Gio.IOErrorEnum.CANCELLED))


def _desktop_file(window, path: str, reveal: bool, tell=None, *, nearest=False) -> None:
    """Validate outside the UI thread, then finish the desktop's async call
    (the template's gui/ui.py, with `tell` for a dialog over the window).

    Windows' ShellExecute can keep an error dialog open for a missing file;
    checking first lets the app report the problem itself without a silent wait.
    """
    def prepare():
        native = os.path.abspath(path)
        if reveal:
            return (native, True) if os.path.lexists(native) else (nearest_folder(native), False)
        if nearest and not os.path.isdir(native):
            return nearest_folder(native), False
        os.stat(native)
        return native, False

    def failed(error):
        if isinstance(error, GLib.Error) and dialog_cancelled(error):
            return
        complain("opening a file in the desktop", error)
        detail = error.message if isinstance(error, GLib.Error) else str(error)
        (tell or window.toast)(_("The file or folder could not be opened: {error}").format(error=detail))

    def prepared(result, error):
        if error is not None:
            failed(error)
            return
        native, containing = result

        def done(_launcher, answer, *_data):
            try:
                if not finish(answer):
                    raise OSError(_("The desktop did not confirm the operation."))
            except (GLib.Error, OSError) as error:
                failed(error)

        try:
            launcher = Gtk.FileLauncher.new(Gio.File.new_for_path(native))
            finish = launcher.open_containing_folder_finish if containing else launcher.launch_finish
            if containing:
                launcher.open_containing_folder(window, None, done, None)
            else:
                launcher.launch(window, None, done, None)
        except GLib.Error as error:
            failed(error)
    run_in_thread(prepare, prepared)


def clipboard() -> Gdk.Clipboard:
    return Gdk.Display.get_default().get_clipboard()


def copy_text(text: str, toasts=None) -> None:
    """The text in the clipboard, and a word where it was asked (`toasts`:
    an overlay or a dialog that shows toasts) so that the click has an answer."""
    clipboard().set(text)
    if toasts is not None:
        toasts.add_toast(Adw.Toast(title=_("Copied")))


def file_details(copy: conflicts.Copy) -> str:
    moment = GLib.DateTime.new_from_unix_local(int(copy.mtime)).format("%d %b %H:%M")
    return f"{GLib.format_size(copy.size)} · {moment}"


def run_in_thread(work, done) -> None:
    """work() in a thread, done(result, error) back on the main loop."""
    def target():
        try:
            result, error = work(), None
        except Exception as e:  # shown to the user, never swallowed
            result, error = None, e
        GLib.idle_add(lambda: done(result, error) and False)
    threading.Thread(target=target, daemon=True).start()


def run_summary(rt) -> str:
    """What the run that just ended well did, for the answer to Sync Now:
    "3 files to Koofr", "" when the folder was already up to date. The files
    Koofr refuses are said too: "up to date" with files left out would be
    half the truth."""
    summary = describe(rt.last_outcome.plan)
    if not rt.refused:
        return summary
    left = ngettext("{n} file left out", "{n} files left out", len(rt.refused)).format(n=len(rt.refused))
    return f"{summary}, {left}" if summary else _("nothing new to sync, {left_out}").format(left_out=left)


class SyncAnswers:
    """What Sync Now found, folder by folder, as one message that grows
    while the folders asked for end one after the other: Sync All Now with
    sixteen folders is one answer, not sixteen in a row."""

    def __init__(self):
        self.done: list[str] = []       # "“name”: 3 files to Koofr"
        self.idle: list[str] = []       # the names of the folders with nothing to do

    def add(self, name: str, summary: str) -> None:
        if summary:
            self.done.append(_("“{name}”: {summary}").format(name=name, summary=summary))
        elif name not in self.idle:
            self.idle.append(name)

    def idle_text(self) -> str:
        if len(self.idle) == 1:
            return _("“{name}” was already up to date").format(name=self.idle[0])
        return ngettext("{n} folder was already up to date", "{n} folders were already up to date",
                        len(self.idle)).format(n=len(self.idle)) if self.idle else ""

    def text(self) -> str:
        return "\n".join([*self.done, *([self.idle_text()] if self.idle else [])])

    def clear(self) -> None:
        self.done.clear()
        self.idle.clear()


def escape(text: str) -> str:
    return GLib.markup_escape_text(text)


def window_colours(widget) -> tuple[tuple[int, int, int], tuple[int, int, int]] | tuple[None, None]:
    """The window's background and text colours as the style has them now,
    each (red, green, blue) 0-255, for what is drawn outside GTK in the
    same colours (Windows' title bar); (None, None) when the style does
    not name them. libadwaita's text colour is translucent: it is given as
    it looks over the background."""
    import warnings
    with warnings.catch_warnings():
        # GTK 4.10 deprecates the style context and gives no other way to
        # read a named colour of the style
        warnings.simplefilter("ignore", DeprecationWarning)
        context = widget.get_style_context()
        has_background, background = context.lookup_color("window_bg_color")
        has_text, text = context.lookup_color("window_fg_color")
    if not (has_background and has_text):
        return None, None
    back = (background.red, background.green, background.blue)
    fore = tuple(t * text.alpha + b * (1 - text.alpha)
                 for t, b in zip((text.red, text.green, text.blue), back, strict=True))
    return tuple(round(c * 255) for c in back), tuple(round(c * 255) for c in fore)


def tell(toasts: Adw.ToastOverlay, done: str, errors: list[str]) -> None:
    """The outcome of an action on many files: what was done, the first
    problem and how many more."""
    if done:
        toasts.add_toast(Adw.Toast(title=escape(done), timeout=4))
    if errors:
        more = len(errors) - 1
        text = errors[0] if not more else ngettext("{error} (and {n} more)", "{error} (and {n} more)", more).format(
            error=errors[0], n=more)
        toasts.add_toast(Adw.Toast(title=escape(text), timeout=8))


def show_in_pair(window, engine: Engine, pair_id: str, path: str, on_koofr: bool) -> None:
    """A file of a list (a preview's, a verification's): its folder on
    Koofr's site, or the file in the file manager."""
    pair = engine.cfg.pair(pair_id)
    if pair is None:
        return
    if on_koofr:
        url = koofr_api.folder_url(engine.cfg.mount_id, pair.remote, path)
        Gtk.UriLauncher.new(url).launch(window, None, None, None)
    else:
        reveal(window, os.path.join(pair.local, path))
