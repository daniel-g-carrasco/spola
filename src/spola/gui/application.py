"""The GApplication: stays alive in the background (hold), owns the engine,
the tray icon and the window; closing the window only hides it."""

from __future__ import annotations

import datetime
import os
import signal
import sys
import time

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
gi.require_version("Gdk", "4.0")
from gi.repository import Adw, Gdk, Gio, GLib, Gtk  # noqa: E402

from spola import APP_ID, APP_NAME, PACKAGE_DIR, SLUG, WINDOWS, __version__, i18n
from spola.app import autostart, config, file_managers, portal, recent, secrets
from spola.app.account import Credentials  # noqa: E402
from spola.app.command_errors import CommandError, unavailable_action  # noqa: E402
from spola.app.dbus_service import SyncService  # noqa: E402
from spola.app.status import StatusFile  # noqa: E402
from spola.app.engine import Engine, Status  # noqa: E402
from spola.i18n import _  # noqa: E402
from spola.app.log import complain  # noqa: E402
from spola.app import services  # noqa: E402
from spola.app.paths import in_flatpak  # noqa: E402
from .about_widgets import open_error_log  # noqa: E402
from .secondaries import present_secondary  # noqa: E402
from .update_widgets import announce_update  # noqa: E402
from .input_style import load_input_style  # noqa: E402
from .style_values import LINE_HAIR  # noqa: E402
from .tray import MenuItem, TrayIcon  # noqa: E402
from .ui import (SyncAnswers, copy_text, open_path, preview_progress, progress_text, reveal, run_summary, run_in_thread,  # noqa: E402
                 status_badge, status_text, time_left, tray_icon, visible_preview)
from .window import MainWindow, PreferencesDialog, about_dialog  # noqa: E402

SOURCE_ICONS = PACKAGE_DIR.parent.parent / "data" / "icons"
UPDATE_CHECK_DELAY_S = 60      # after the start: the syncs come first
UPDATE_RECHECK_DELAY_S = 5     # after the window comes back (from the tray, or from the taskbar)


def settings_notice_text(notice: config.Notice) -> str:
    """What load() had to do, in the user's words."""
    if notice.kind == "recovered":
        return _("The settings file was damaged: the previous save was used. "
                 "The damaged file is kept at {path}.").format(path=notice.detail)
    if notice.kind == "fresh":
        return _("The settings file was damaged and there was no previous save: Spola starts with no folders. "
                 "Add them again (nothing is copied before you confirm an alignment). "
                 "The damaged file is kept at {path}.").format(path=notice.detail)
    if notice.kind == "missing":
        return _("The settings file was missing: the previous save was used.")
    if notice.kind == "newer":
        return _("The settings were saved by a newer Spola (format {version}): "
                 "what this version does not know is kept untouched.").format(version=notice.detail)
    return f"{notice.kind} {notice.detail}"


def larger_system_font(factor: float = 7 / 6) -> int:
    """Windows: the system font a size larger (Segoe UI 9 -> 10.5 points).
    libadwaita is drawn for an 11-point font, and at 100% the smaller text it
    derives from the system's 9 points (subtitles, captions) is hard to read.
    The factor applies to the size Windows gives, so a larger text size
    chosen in Windows' settings is followed, also when it changes. Returns
    the id of the handler that follows it (0: no settings)."""
    from gi.repository import Pango
    settings = Gtk.Settings.get_default()
    if settings is None:
        return 0
    ours = [""]

    def apply(*_args):
        name = settings.props.gtk_font_name
        if not name or name == ours[0]:
            return
        font = Pango.FontDescription.from_string(name)
        size = font.get_size()
        if size <= 0 or font.get_size_is_absolute():
            return
        half_point = Pango.SCALE // 2
        font.set_size(round(size * factor / half_point) * half_point)
        ours[0] = font.to_string()
        settings.props.gtk_font_name = ours[0]

    apply()
    return settings.connect("notify::gtk-font-name", apply)


def native_windows() -> None:
    """Windows: each window of Spola, as it shows (the main one and every
    dialog, a window of its own with the system's title bar: see
    winquirks.watch_dialog), gets the title bar the content has, dark or
    light, and Spola.exe's icon at the sizes the title bar and Alt+Tab draw
    (a run from the sources has no icon of its own to give)."""
    from spola.app import win32
    from . import winquirks
    from .ui import window_colours
    style = Adw.StyleManager.get_default()
    exe = os.path.normpath(sys.executable) if getattr(sys, "frozen", False) else ""

    def native(*_args):
        windows = Gtk.Window.list_toplevels()
        background, text = window_colours(windows[0]) if windows else (None, None)
        win32.title_bars(style.get_dark(), background, text)
        if exe:
            win32.window_icons(exe)

    def restyled(*_args):
        # the style's colours follow the scheme a moment later: now for the
        # dark or light bar, again once the new colours can be read
        native()
        GLib.idle_add(lambda: native() and False)

    def added(model, position, _removed, count):
        for i in range(position, position + count):
            window = model.get_item(i)
            window.connect("map", native)
            window.add_css_class("system-titlebar")     # the hairline under the title bar (below)
            winquirks.watch(window)     # GTK 4.24's restore and popover quirks (see winquirks.py)
            winquirks.watch_dialog(window)      # a dialog's window: Windows' frame, centred on its parent

    # a hairline between the system's title bar and the content, in the text's
    # colour, faint: on a screen where Windows stretches the window a line
    # stood there by itself, and the edge it gave was liked
    hairline = Gtk.CssProvider()
    hairline.load_from_string("window.system-titlebar headerbar { "
                              f"box-shadow: inset 0 {LINE_HAIR}px alpha(currentColor, 0.09); }}")
    Gtk.StyleContext.add_provider_for_display(Gdk.Display.get_default(), hairline,
                                              Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
    toplevels = Gtk.Window.get_toplevels()
    added(toplevels, 0, 0, toplevels.get_n_items())
    toplevels.connect("items-changed", added)
    for change in ("notify::dark", "notify::high-contrast", "notify::accent-color"):
        style.connect(change, restyled)


SYNC_ANSWER_S = 60          # folders that end closer than this answer one Sync Now together
SHARE_BURST_S = 1.5        # requests to share closer than this are one selection of several items


class SpolaApp(Adw.Application):
    def __init__(self):
        super().__init__(application_id=APP_ID, flags=Gio.ApplicationFlags.HANDLES_COMMAND_LINE)
        self.add_main_option("background", 0, GLib.OptionFlags.NONE, GLib.OptionArg.NONE,
                             _("Start without opening the window"), None)
        # File Explorer's entries (explorer.py), to the running Spola
        self.add_main_option("open-on-koofr", 0, GLib.OptionFlags.HIDDEN, GLib.OptionArg.STRING, "", None)
        self.add_main_option("share", 0, GLib.OptionFlags.HIDDEN, GLib.OptionArg.STRING, "", None)
        self.add_main_option("copy-link", 0, GLib.OptionFlags.HIDDEN, GLib.OptionArg.STRING, "", None)
        self.add_main_option("versions", 0, GLib.OptionFlags.HIDDEN, GLib.OptionArg.STRING, "", None)
        self.add_main_option("deleted", 0, GLib.OptionFlags.HIDDEN, GLib.OptionArg.STRING, "", None)
        self.engine: Engine | None = None
        self.window: MainWindow | None = None
        self.tray: TrayIcon | None = None
        self._quitting = False
        self._sync_answers, self._answered_at = SyncAnswers(), 0.0      # what Sync Now found, said in one notification
        # the last request to share: several in a row are one selection of several items
        self._share_asked, self._share_path, self._share_told, self._share_dialog = 0.0, "", False, None
        self._quit_done = False
        self._update_dialog = None
        self._update_checks = False     # the checks made by themselves: on in do_startup (Windows)
        self._update_timer = 0
        self._held_update = None        # (release, asked): found while a sync was running
        self.explorer_status = None         # Windows: the sync status in File Explorer
        self._last_summary = ""

    # -- start-up -------------------------------------------------------------------

    def do_startup(self):
        Adw.Application.do_startup(self)
        load_input_style(Gdk.Display.get_default())
        if WINDOWS:
            larger_system_font()
            native_windows()
        self.hold()     # keep running with no window: released by app.quit
        GLib.set_application_name(APP_NAME)
        if not in_flatpak() and SOURCE_ICONS.is_dir():
            Gtk.IconTheme.get_for_display(Gdk.Display.get_default()).add_search_path(str(SOURCE_ICONS))

        paths = services.app_paths()
        from spola.app import control
        if not self._take_profile(paths):
            self.quit()
            return
        cfg = config.load(paths.config_file)
        self.engine = Engine(paths, cfg)
        for notice in cfg.notices:
            print(f"spola: settings: {notice.kind} {notice.detail} {notice.reason}".rstrip(), file=sys.stderr, flush=True)
            GLib.idle_add(self._on_attention, self.engine, "", "settings", settings_notice_text(notice))
        self.engine.app = self
        self._sleep_guard()
        if not WINDOWS:
            # the session ends (logout, restart): quit in time instead of dying
            # at once, which broke rclone's pipe and left its lock behind
            GLib.unix_signal_add(GLib.PRIORITY_HIGH, signal.SIGTERM, self._on_terminate)
        self.engine.connect("pair-changed", lambda *_: self._refresh_tray())
        self.engine.connect("pairs-changed", lambda *_: self._refresh_tray())
        self.engine.connect("pairs-changed", self.register_explorer)
        self.engine.connect("status-changed", lambda *_: self._refresh_tray())
        self.engine.connect("status-changed", lambda *_: self.sync_finished())
        self.engine.connect("attention", self._on_attention)
        self.engine.connect("run-finished", self._on_run_finished)
        self._load_credentials()

        review = Gio.SimpleAction.new("review", GLib.VariantType.new("s"))
        review.connect("activate", lambda _a, param: self._review(param.get_string()))
        self.add_action(review)
        share = Gio.SimpleAction.new("share", GLib.VariantType.new("s"))    # a notification's "Share Again…"
        share.connect("activate", lambda _a, param: self._share(param.get_string()))
        self.add_action(share)
        for name, handler in (("quit", self._quit), ("show", lambda: self.activate()),
                              ("sync-all", self._sync_all),
                              ("pause-all", lambda: self.engine.set_paused_all(not self.engine.cfg.paused_all)),
                              ("about", lambda: about_dialog(self._window(), self.engine)),
                              ("error-log", self._open_error_log),
                              ("import-koofr-desktop", lambda: self._window().import_koofr_desktop()),
                              ("check-updates", lambda: self.check_updates(manual=True)),
                              ("preferences", lambda: PreferencesDialog(self._window()).present(self._window()))):
            action = Gio.SimpleAction.new(name, None)
            action.connect("activate", lambda _a, _p, h=handler: h())
            self.add_action(action)
        self.set_accels_for_action("app.quit", ["<Control>q"])
        self.set_accels_for_action("app.preferences", ["<Control>comma"])
        self.set_accels_for_action("window.close", ["<Control>w"])

        icon_path = str(SOURCE_ICONS) if not in_flatpak() and SOURCE_ICONS.is_dir() else ""
        if WINDOWS:
            # the notification area; no file manager speaks D-Bus there
            from .wintray import WinTray
            self.tray = WinTray(APP_ID, APP_NAME, on_activate=self.activate, icon_theme_path=icon_path,
                                on_quit=self._quit, has_quit=lambda: self._quit_done,
                                on_suspend=self.engine.before_sleep, on_resume=self.engine.after_sleep)
            self.tray.start()
            self.sync_service = None
        else:
            self._icon_path = icon_path
            self.tray = None
            self.apply_tray()
            self.sync_service = SyncService(self.engine, lambda what: self._review(what) if self.engine.cfg.pair(what)
                                            else self.activate(),
                                            open_url=lambda url: Gtk.UriLauncher.new(url).launch(None, None, None, None),
                                            tell=self._tell,
                                            show_versions=self._show_versions, show_share=self._share)
            self.sync_service.start(self.get_dbus_connection())
        self._refresh_tray()
        self.engine.start()
        # what Spola is doing, for the desktop's own widgets (the Noctalia plugin)
        self.status_file = StatusFile(self.engine) if not WINDOWS else None
        self.register_explorer()
        # (SPOLA_DEV_EXPLORER, a developer aid: also from the sources)
        if WINDOWS and (getattr(sys, "frozen", False) or os.environ.get("SPOLA_DEV_EXPLORER")):
            from spola.app.explorer_status import ExplorerStatus
            exe = os.path.normpath(sys.executable).replace("/", "\\")
            self.explorer_status = ExplorerStatus(self.engine, f"{exe},0", __version__)
            self.explorer_status.update()
        autostart.apply(self.engine.cfg.autostart, self.get_dbus_connection())
        if self.engine.cfg.nautilus_integration and not WINDOWS:
            try:
                file_managers.install()      # a newer Spola brings a newer extension
            except OSError as e:        # said; the extension already there keeps working
                complain("updating the file manager extension", e)
        if WINDOWS:
            # a while after start, and when the window comes back (window_came_back)
            self._update_checks = True
            self._schedule_update_check(UPDATE_CHECK_DELAY_S)
            from spola.app import updates
            project = services.project()
            run_in_thread(lambda: updates.clean_downloads(project), lambda *_: None)    # earlier updates' installers

        from spola.app import commands
        try:
            self._server = control.Server(paths, lambda data: commands.serve(self.engine, data))
        except OSError as error:
            complain("starting command service", error)

    def _take_profile(self, paths) -> bool:
        """One Spola writes in a profile at a time: the lock is taken before
        the settings are read and kept until the end. A start that finds it
        taken (a command in a terminal still at work, a Spola of another
        session) or cannot take it gives way without loading anything, and
        says which of the two it was: from the desktop or at login nothing
        else would show that Spola did not start."""
        from spola.app import control
        from spola.app.runner import PairBusy
        self._profile = control.owner(paths)
        try:
            self._profile.__enter__()
            return True
        except PairBusy as error:
            failure = error
            message = _("Spola is already working on this profile, from a terminal or in another session. "
                        "Start it again when that has finished.")
        except OSError as error:
            failure = error
            message = _("Spola could not start: its settings folder cannot be reserved. Check the folder's "
                        "permissions and the free space, then start Spola again.")
        self._profile = None
        complain("taking the profile", failure)
        print(f"spola: {message}", file=sys.stderr, flush=True)
        try:
            self._tell(message)
            if not WINDOWS and self.get_dbus_connection() is not None:
                self.get_dbus_connection().flush_sync(None)     # on its way before the process ends
        except (GLib.Error, OSError) as error:
            complain("saying why Spola did not start", error)
        return False

    def do_shutdown(self):
        try:
            if getattr(self, "_server", None):
                self._server.close()
            Adw.Application.do_shutdown(self)
        finally:
            if getattr(self, "_profile", None):
                self._profile.__exit__(None, None, None)
                self._profile = None

    def show_kept_copy(self, version):
        from .window import open_version
        open_version(self._window(), self.engine, version)

    def copy_share_url(self, url):
        copy_text(url)

    def command_action(self, args, pair):
        if args.command == "show":
            self.activate()
            if args.page in ("preferences", "about", "import"):
                name = "import-koofr-desktop" if args.page == "import" else args.page
                self.activate_action(name, None)
            elif args.page == "add":
                self._window().add_folder()
            elif pair and args.page == "review":
                self._review(pair.id)
            elif pair:
                self._window().show_pair(pair.id)
        elif args.command == "quit":
            GLib.timeout_add(100, lambda: self._quit() and False)
        elif args.command in ("open", "share"):
            path = os.path.abspath(os.path.join(pair.local, args.path))
            if os.path.commonpath([path, pair.local]) != pair.local:
                raise CommandError(_("Choose a path inside the synced folder."))
            if args.command == "share":
                self._share(path)
            elif args.koofr:
                self._open_on_koofr(path)
            elif os.path.isdir(path):
                self._open_folder(path)
            else:
                self._reveal(path)
        else:
            raise CommandError(unavailable_action())

    # -- a newer Spola (Windows: on Linux the Flatpak brings it) ----------------------

    def window_came_back(self) -> None:
        """The window seen again (shown from the tray, restored from the
        taskbar): a check, if the last one is old enough."""
        self._schedule_update_check(UPDATE_RECHECK_DELAY_S)

    def _open_error_log(self) -> None:
        window = self._window()
        window.present()
        open_error_log(self.engine.paths, lambda path: open_path(window, path), window.toast)

    def _schedule_update_check(self, delay_s: int) -> None:
        # one waiting at a time: a window hidden and shown again and again
        # makes one check at most, and only when updates.check_due says so
        if self._update_checks and not self._update_timer:
            self._update_timer = GLib.timeout_add_seconds(delay_s, self._automatic_update_check)

    def _automatic_update_check(self) -> bool:
        """A check made by itself, at most every updates.CHECK_EVERY_HOURS
        (a date alone, as the once-a-day check of Spola 0.3.47 and earlier
        wrote it, counts from that day's midnight). It opens no dialog: a
        newer version is a banner (and a notification with the window not
        in front), held back while a sync runs (_offer_update)."""
        self._update_timer = 0
        cfg = self.engine.cfg
        if not cfg.check_updates:
            return False
        from spola.app import updates
        now = datetime.datetime.now()
        if updates.check_due(cfg.last_update_check, now):
            cfg.last_update_check = updates.check_stamp(now)
            self.engine.save_config()
            self.check_updates(manual=False)
        return False

    def check_updates(self, manual: bool, reply=None, install=None) -> None:
        from spola.app import updates

        def done(release, error) -> None:
            if reply:
                if error:
                    reply(error=_("The check for updates failed: {error}").format(error=error))
                    return
                newer = updates.is_newer(release.version, __version__)
                if install is not None:
                    if not (newer and release.version == install and updates.installed_build()
                            and updates.installer_of(project, release)):
                        reply(error=unavailable_action())
                        return
                    if self._syncing():
                        reply(error=_("Wait for the current sync to finish."))
                        return
                    dialog = self._show_update(release)
                    if dialog is None or not dialog.request_install():
                        reply(error=unavailable_action())
                        return
                reply(version=release.version, newer=newer, notes=release.notes, url=release.url,
                      accepted=install is not None)
                return
            if error:
                if manual:
                    self._window().toast(_("The check for updates failed: {error}").format(error=error))
                return
            if not updates.is_newer(release.version, __version__):
                if manual:
                    self._window().toast(_("Spola {version} is up to date").format(version=__version__))
                return
            self._offer_update(release, manual)

        project = services.project()
        language = i18n.language()

        def check():
            # the notes in Italian when the release has them, else in English (updates.with_localized_notes)
            return updates.with_localized_notes(project, updates.latest_release(project), language)

        run_in_thread(check, done)

    def _syncing(self) -> bool:
        """A real sync is being prepared or running (not a preview)."""
        return self.engine is not None and self.engine.active is not None

    def _offer_update(self, release, manual: bool) -> None:
        """The banner in every case, in the window that is there or in the
        one made later (Spola may be in the tray with none). The dialog only
        when asked for; a notification when the window is not in front.
        Nothing while a sync runs (an update closes Spola, and its sync with
        it): held until the engine is idle again (sync_finished)."""
        if self._syncing():
            asked = manual or (self._held_update is not None and self._held_update[1])
            self._held_update = (release, asked)
            return
        self.update_found = release

        def banner(version, show):
            if self.window is not None:
                self.window.show_update(version, show)

        announce_update(APP_NAME, release.version, requested=manual,
                        active=self.window is not None and self.window.is_active(),
                        banner=banner, show=lambda: self._show_update(release), notify=self.tray.notify)

    def sync_finished(self) -> None:
        """The engine's state changed: what was found during a sync, offered
        now that none runs."""
        if self._held_update is not None and not self._syncing():
            release, asked = self._held_update
            self._held_update = None
            self._offer_update(release, asked)

    def _show_update(self, release):
        from .update_dialog import UpdateDialog
        if self._quitting:
            return None
        if self._syncing():
            self._offer_update(release, manual=True)
            return None
        window = self._window()
        window.present()
        dialog = self._update_dialog
        if dialog is not None:
            present_secondary(dialog, window)
            return dialog if dialog.release == release else None

        def closed(_dialog):
            self._update_dialog = None

        dialog = UpdateDialog(release, can_install=lambda: not self._syncing() and not self._quitting)
        self._update_dialog = dialog
        dialog.connect("closed", closed)
        present_secondary(dialog, window)
        return dialog

    def _sleep_guard(self) -> None:
        """No sleep while a sync runs: logind's lock where it is (every Linux
        desktop; the Inhibit portal does nothing under niri or sway), the
        desktop's inhibit otherwise; and a word before a sleep that comes
        regardless, so that bisync stops gracefully and goes on after."""
        desktop = lambda reason: self.inhibit(None, Gtk.ApplicationInhibitFlags.SUSPEND, reason)  # noqa: E731
        self.sleep = None
        if WINDOWS:
            self.engine.inhibit, self.engine.uninhibit = desktop, self.uninhibit
            return
        from spola.app.sleep import SleepWatch
        self.sleep = SleepWatch(self.engine.before_sleep, self.engine.after_sleep)
        self.sleep.start()

        def inhibit(reason):
            cookie = self.sleep.inhibit(reason)
            if cookie:
                return ("logind", cookie)
            cookie = desktop(reason)
            return ("desktop", cookie) if cookie else 0     # 0: no lock, nothing to release after

        def uninhibit(cookie):
            kind, value = cookie
            (self.sleep.release if kind == "logind" else self.uninhibit)(value)
        self.engine.inhibit, self.engine.uninhibit = inhibit, uninhibit

    def _load_credentials(self) -> None:
        if self.engine.dev_remote:
            self.engine.set_credentials(Credentials(os.environ.get("SPOLA_DEV_USER") or "dev@localhost", ""))
            return
        user = self.engine.cfg.user
        if not user or self.engine.rclone is None:
            return
        # said when it fails: the window then only shows "Not signed in"
        try:
            password = secrets.lookup(user)
        except (GLib.Error, OSError) as e:      # the keyring, the Credential Manager
            complain("reading the Koofr password", e)
            password = None
        if password:
            try:
                self.engine.set_credentials(Credentials.from_password(user, password, self.engine.rclone))
            except Exception as e:
                complain("using the Koofr password", e)

    def do_command_line(self, command_line):
        if self.engine is None:
            return 1
        options = command_line.get_options_dict()
        for name, handler in (("open-on-koofr", self._open_on_koofr), ("share", self._share),
                              ("copy-link", self._copy_link),
                              ("versions", lambda path: self._versions_of(path, "file")),
                              ("deleted", lambda path: self._versions_of(path, "deleted"))):
            value = options.lookup_value(name, GLib.VariantType.new("s"))
            if value is not None:
                handler(value.get_string())
                return 0
        if not options.contains("background"):
            self.activate()
        return 0

    # -- File Explorer's entries ---------------------------------------------------

    def register_explorer(self, *_args) -> None:
        """The entries for the pairs of now; only from the installed or the
        portable build (a run from the sources has no Spola.exe to call)."""
        if WINDOWS and getattr(sys, "frozen", False):
            from spola.app import explorer
            try:
                explorer.register(sys.executable, self.engine.cfg.pairs if self.engine.cfg.explorer_menu else [])
            except OSError as e:        # said; the entries of before stay
                complain("writing File Explorer's entries", e)

    def _in_pair(self, path: str):
        from spola.core import places
        found = places.locate(self.engine.cfg.pairs, path)
        if found is None:
            self._tell(_("“{name}” is not in a folder synced with Koofr.").format(name=os.path.basename(path) or path))
        return found

    def _open_on_koofr(self, path: str) -> None:
        from spola.app import explorer
        found = self._in_pair(path)
        if found is not None:
            pair, relative = found
            url = explorer.page_url(self.engine.cfg.mount_id, pair, relative, os.path.isdir(path))
            Gio.AppInfo.launch_default_for_uri(url, None)

    def _versions_of(self, path: str, kind: str) -> None:
        """"Previous Versions…" of a file, "Recently Deleted Files…" in a
        folder (a file given for the deleted ones: the folder it is in), as
        the file managers ask over D-Bus."""
        found = self._in_pair(path)
        if found is not None:
            pair, relative = found
            folder = not relative or os.path.isdir(path)
            if kind == "deleted" or folder:
                self._show_versions(pair.id, relative if folder else os.path.dirname(relative), "deleted")
            else:
                self._show_versions(pair.id, relative, "file")

    def _copy_link(self, path: str) -> None:
        """Compatibility for installed menu entries from earlier releases."""
        self._share(path)

    def _share(self, path: str) -> None:
        """Share on Koofr…, from a file manager's menu. With several items
        selected the file managers ask once per item, one right after the
        other (Explorer and Dolphin start the command for each, the Nautilus
        extension and Thunar's action ask for the first two): sharing takes
        one item at a time, so nothing opens (the window just opened for the
        first is closed) and Spola says so, once."""
        from spola.app import explorer
        from spola.app.rclone import default_excluded
        now = time.monotonic()
        several = now - self._share_asked < SHARE_BURST_S and path != self._share_path
        self._share_asked = now
        if several:
            if not self._share_told:
                self._share_told = True
                if self._share_dialog is not None:
                    self._share_dialog.force_close()
                    self._share_dialog = None
                self._tell(_("Share on Koofr works on one file or folder at a time. Select one, then choose it again."))
            return
        self._share_path, self._share_told, self._share_dialog = path, False, None
        found = self._in_pair(path)
        if found is None:
            return
        if self.engine.creds is None:
            self._tell(_("Not signed in to Koofr"))
            return
        pair, relative = found
        refusal = explorer.link_refusal(pair, relative, os.path.isdir(path), default_excluded, self.engine.paths)
        if refusal:
            self._tell(refusal)
            return
        from .sharing_dialog import SharingDialog
        window = self._window()
        window.present()
        self._share_dialog = SharingDialog(window, explorer.remote_path(pair, relative))
        self._share_dialog.present(window)
        self._to_front(self._share_dialog)

    def _to_front(self, widget) -> None:
        """What a file manager's menu asked for, in front of the file
        manager (Windows: see winquirks.to_front; elsewhere the desktop
        decides, and present() has asked already)."""
        if WINDOWS and isinstance(widget, Gtk.Widget):
            from . import winquirks
            winquirks.to_front(widget)

    def do_activate(self):
        self._window().present()
        if os.environ.get("SPOLA_DEV_OPEN_PREVIEW") and self.engine.cfg.pairs:
            GLib.timeout_add(500, lambda: self._window().open_preview(self.engine.cfg.pairs[0].id) and False)
        if os.environ.get("SPOLA_DEV_OPEN_PREFERENCES"):
            GLib.timeout_add(500, lambda: PreferencesDialog(self._window()).present(self._window()) and False)
        if os.environ.get("SPOLA_DEV_OPEN_EXCLUSIONS") and self.engine.cfg.pairs:
            from .window import ExclusionsDialog
            GLib.timeout_add(500, lambda: ExclusionsDialog(self._window(), self.engine.cfg.pairs[0].id)
                             .present(self._window()) and False)
        if os.environ.get("SPOLA_DEV_OPEN_REVIEW") and self.engine.cfg.pairs:
            tries = [0]

            def review_first():          # waits for a pair that needs a look, then opens it
                waiting = [p for p in self.engine.cfg.pairs
                           if self.engine.runtime[p.id].conflicts or self.engine.runtime[p.id].refused]
                tries[0] += 1
                if not waiting and tries[0] < 80:
                    return True
                self._window().review((waiting or self.engine.cfg.pairs)[0].id)
                return False
            GLib.timeout_add(500, review_first)
        dialog = os.environ.get("SPOLA_DEV_OPEN_DIALOG")      # resolve-all, rename
        if dialog in ("resolve-all", "rename"):
            waited = [0]

            def open_dialog():           # waits for a pair with something to show, then opens the dialog
                from .conflicts_dialog import ResolveAllDialog
                from .rename_dialog import RenameDialog
                for pair in self.engine.cfg.pairs:
                    rt = self.engine.runtime[pair.id]
                    if rt.run is None and dialog == "resolve-all" and rt.conflicts:
                        ResolveAllDialog(self._window(), pair.id, lambda *_: None).present(self._window())
                        return False
                    if rt.run is None and dialog == "rename" and rt.refused:
                        RenameDialog(self._window(), pair.id, list(rt.refused), lambda *_: None).present(self._window())
                        return False
                waited[0] += 1
                return waited[0] < 80
            GLib.timeout_add(500, open_dialog)
        versions_of = os.environ.get("SPOLA_DEV_OPEN_VERSIONS")      # "Projects:budget-2026.ods"
        if versions_of and ":" in versions_of:
            def open_versions():
                from .window import VersionsDialog
                name, rel = versions_of.split(":", 1)
                pair = next((p for p in self.engine.cfg.pairs if p.name == name), None)
                if pair:
                    VersionsDialog(self._window(), pair.id, rel, "file").present(self._window())
            GLib.timeout_add(500, lambda: open_versions() and False)
        pair_name = os.environ.get("SPOLA_DEV_OPEN_PAIR")
        if pair_name:
            def open_pair():
                pair = next((p for p in self.engine.cfg.pairs if p.name == pair_name), None)
                if pair:
                    self._window().show_pair(pair.id)
            GLib.timeout_add(500, lambda: open_pair() and False)
        add_local = os.environ.get("SPOLA_DEV_OPEN_ADD")
        if add_local is not None:
            def open_add():
                from .add_folder import AddFolderDialog
                dialog = AddFolderDialog(self._window())
                dialog.present(self._window())
                if add_local:
                    dialog.set_local(os.path.join(os.path.expanduser("~"), add_local))
                browse = os.environ.get("SPOLA_DEV_OPEN_ADD_BROWSE")
                if browse:
                    GLib.timeout_add(1500, lambda: dialog.browse(browse) and False)
            GLib.timeout_add(500, lambda: open_add() and False)
        shot = os.environ.get("SPOLA_SCREENSHOT")
        if shot:   # developer aid: save the window as PNG after a few seconds
            GLib.timeout_add(int(float(os.environ.get("SPOLA_SCREENSHOT_DELAY", "3")) * 1000),
                             lambda: self._screenshot(shot) and False)

    def _screenshot(self, path: str) -> None:
        window = self._window()
        width, height = window.get_width(), window.get_height()
        scale = float(os.environ.get("SPOLA_SCREENSHOT_SCALE", "1"))
        snapshot = Gtk.Snapshot()
        snapshot.scale(scale, scale)       # drawn at that scale, not stretched afterwards
        Gtk.WidgetPaintable.new(window).snapshot(snapshot, width, height)
        node = snapshot.to_node()
        if node is not None:
            gi.require_version("Graphene", "1.0")
            from gi.repository import Graphene
            area = Graphene.Rect().init(0, 0, width * scale, height * scale)
            window.get_renderer().render_texture(node, area).save_to_png(path)
        if os.environ.get("SPOLA_SCREENSHOT_QUIT", "1") == "1":
            self._quit()

    def _window(self) -> MainWindow:
        if self.window is None:
            self.window = MainWindow(self, self.engine)
            found = getattr(self, "update_found", None)
            if found is not None:       # a newer version found while there was no window
                self.window.show_update(found.version, lambda: self._show_update(found))
        return self.window

    # -- tray, status, notifications ------------------------------------------------------

    def apply_tray(self) -> None:
        """The notification area icon as the preference says: off when a
        widget of the desktop (the Noctalia plugin) shows the status instead."""
        if WINDOWS or self.engine is None:
            return
        if self.engine.cfg.tray_icon and self.tray is None:
            self.tray = TrayIcon(APP_ID, APP_NAME, on_activate=self._from_tray, icon_theme_path=self._icon_path)
            self.tray.start(self.get_dbus_connection())
            self._last_summary = ""
            self._refresh_tray()
        elif not self.engine.cfg.tray_icon and self.tray is not None:
            self.tray.stop()
            self.tray = None

    def _from_tray(self) -> None:
        """A click on the tray icon: the window in front. On Wayland it
        comes forward only with the activation token the panel gave for the
        click (tray.take_activation_token); without one the compositor may
        leave it where it is (Umbriel does, by default)."""
        token = self.tray.take_activation_token() if self.tray is not None else ""
        if token:
            self._window().set_startup_id(token)
        self.activate()

    def _refresh_tray(self) -> None:
        if self.tray is None or self.engine is None:
            return
        engine = self.engine
        overall = engine.overall() if engine.creds else Status.PAUSED
        reason = "" if engine.creds else _("Not signed in to Koofr")
        reason = reason or (engine.blocked_reason() if overall is Status.PAUSED else "")
        summary = reason or status_text(overall)
        progress = ""
        task = engine.active
        if task is not None and not task.dry_run and engine.cfg.pair(task.pair_id):
            # what other sync clients show on hover and at the top of their
            # menu: which folder, how far, how fast, how long still
            pair, rt = engine.cfg.pair(task.pair_id), engine.runtime[task.pair_id]
            summary = _("Syncing “{name}”").format(name=pair.name)
            text, fraction = progress_text(rt.stats, rt.activity.deletes_queued)
            parts = [text] if text else [_("Comparing the two sides…")]
            if fraction is not None:
                parts.insert(0, f"{int(fraction * 100)}%")
            if (left := time_left((rt.stats or {}).get("eta"))):
                parts.append(left)
            progress = " · ".join(parts)
        elif engine.previewing is not None and (pair := engine.cfg.pair(engine.previewing.pair_id)):
            rt = engine.runtime[pair.id]
            if (preview := visible_preview(rt)) and preview.running:
                summary = _("Preparing the preview of “{name}”…").format(name=pair.name)
                progress = preview_progress(rt)
        # the Windows taskbar has no symbolic recolouring: the coloured badge always
        self.tray.set_icon(status_badge(overall) if WINDOWS else tray_icon(overall))
        self.tray.set_tooltip(APP_NAME, summary + (f"\n{progress}" if progress else ""))
        if summary != self._last_summary:
            self._last_summary = summary
            if not WINDOWS:
                portal.set_status(self.get_dbus_connection(), summary)
        paused = engine.cfg.paused_all
        files = []
        transferring = self._transferring()
        if transferring:
            files.append(MenuItem(_("Transferring Now"), children=transferring, name="transferring"))
        files.append(MenuItem(_("Recently Synced Files"), name="recent", children=self._recent() or [
            MenuItem(_("No recently synced files"))]))
        # every item that does something has a name: its number stays the same
        # while the menu changes, so a click on a menu a moment old (a file just
        # finished) never lands on another item (see tray.Ids)
        self.tray.set_menu([
            MenuItem(summary),
            *([MenuItem(progress)] if progress else []),
            MenuItem(separator=True),
            *files,
            MenuItem(separator=True),
            MenuItem(_("Sync Now"), self._sync_all if engine.creds and not paused else None,
                     name="sync-now"),
            MenuItem(_("Resume") if paused else _("Pause"), lambda: engine.set_paused_all(not paused),
                     name="resume" if paused else "pause"),
            MenuItem(_("Open Spola"), self.activate, name="open"),
            MenuItem(separator=True),
            MenuItem(_("Quit"), self._quit, name="quit"),
        ])

    def _transferring(self) -> list[MenuItem]:
        """What rclone is copying right now (a few files at a time)."""
        engine = self.engine
        task = engine.active
        rt = engine.runtime.get(task.pair_id) if task and not task.dry_run else None
        pair = engine.cfg.pair(task.pair_id) if rt else None
        if pair is None:
            return []
        items = []
        for path, direction in recent.transferring(rt.transferring):
            folder = os.path.join(pair.local, os.path.dirname(path))
            items.append(MenuItem(os.path.basename(path), lambda p=folder: self._open_folder(p),
                                  icon="send-to-symbolic" if direction == "up" else "folder-download-symbolic",
                                  name=f"{pair.id}:{path}"))
        return items

    def _recent(self) -> list[MenuItem]:
        items = []
        for f in self.engine.recent.items:
            pair = self.engine.cfg.pair(f.pair_id)
            if pair is not None:
                path = os.path.join(pair.local, f.path)
                items.append(MenuItem(os.path.basename(f.path), lambda p=path: self._reveal(p),
                                      icon="send-to-symbolic" if f.direction == "up" else "folder-download-symbolic",
                                      name=f"{f.pair_id}:{f.path}"))
        return items

    def _reveal(self, path: str) -> None:
        """The file selected in the file manager, as Koofr Desktop does; its
        folder if the file is gone since."""
        reveal(None, path, tell=self._tell)

    def _open_folder(self, path: str) -> None:
        if path:
            open_path(None, path, tell=self._tell, nearest=True)

    def _sync_all(self) -> None:
        """Sync Now for every folder (the window's menu, the tray): when no
        run follows, it says why instead of doing nothing in silence."""
        why = self.engine.sync_all("manual")
        if not why:
            return
        if self.window is not None and self.window.is_active():
            self.window.toast(why)
        else:
            self._tell(why)

    def _on_run_finished(self, _engine, pair_id: str, reason: str) -> None:
        """Sync Now asked from where there is no window to answer in (the
        tray, a file manager, a shell's widget), or with the window behind
        others: what the run found is a notification, one for all the
        folders asked together, also when there was nothing to do."""
        from spola.app.rclone import Result
        if reason != "manual" or (self.window is not None and self.window.is_active()):
            return
        pair, rt = self.engine.cfg.pair(pair_id), self.engine.runtime.get(pair_id)
        if pair is None or rt is None or rt.last_outcome is None or rt.last_outcome.result is not Result.OK:
            return      # what went wrong is the folder's status, and its own notification
        now = time.monotonic()
        if now - self._answered_at > SYNC_ANSWER_S:
            self._sync_answers.clear()          # another request: another answer
        self._answered_at = now
        self._sync_answers.add(pair.name, run_summary(rt))
        self._tell(self._sync_answers.text())

    def _tell(self, message: str, title: str = APP_NAME) -> None:
        if WINDOWS and self.tray is None:
            # before the notification area's icon is there (a start that gives way)
            from spola.app import wintoast
            wintoast.register_app(APP_ID, APP_NAME)
            wintoast.Toasts(APP_ID, SLUG).show(title, message)
            return
        if WINDOWS:
            self.tray.notify(title, message)
            return
        note = Gio.Notification.new(title)
        note.set_body(message)
        self.send_notification("file-manager", note)

    def _show_versions(self, pair_id: str, rel: str, kind: str) -> None:
        """From a file manager's menu: the window on the folder, and the
        versions of the file or what was deleted in the folder."""
        from .window import VersionsDialog
        self.activate()
        window = self._window()
        if self.engine.cfg.pair(pair_id) is None:
            return
        window.show_pair(pair_id)
        dialog = VersionsDialog(window, pair_id, rel, kind)
        dialog.present(window)
        self._to_front(dialog)

    def _review(self, pair_id: str) -> None:
        """From a notification: show the window on what needs attention."""
        self.activate()
        if self.engine.cfg.pair(pair_id):
            self._window().review(pair_id)

    def _on_attention(self, _engine, pair_id: str, kind: str, message: str) -> None:
        pair = self.engine.cfg.pair(pair_id)
        name = pair.name if pair else APP_NAME
        if kind in ("preview-ready", "preview-failed", "verify", "verified") and self.window is not None and self.window.is_active():
            # the window is in front: it says so there, with the button to look
            text = _("The preview of “{name}” is ready").format(name=name) if kind == "preview-ready" \
                else _("“{name}”: {what}").format(name=name, what=message)
            self.window.toast_review(text, pair_id)
            return
        titles = {
            "login": _("Sign in to Koofr"),
            "conflicts": _("Conflicts in “{name}”"),
            "resolved": _("Conflicts resolved in “{name}”"),
            "preview-ready": _("The preview of “{name}” is ready"),
            "preview-failed": _("The preview of “{name}” is incomplete"),
            "confirm": _("“{name}” is waiting for your confirmation"),
            "repair": _("“{name}” needs a repair"),
            "gone": _("“{name}” stopped to keep your files safe"),
            "error": _("“{name}” cannot be synced"),
            "refused": _("Some files in “{name}” are not synced"),
            "settings": _("A word about Spola's settings"),
            "verify": _("“{name}”: differences between this computer and Koofr"),
            "verified": _("“{name}” verified"),
            "link-lost": _("A public link in “{name}” no longer works"),
        }
        if WINDOWS:
            # GLib has no notifications on Windows: a toast of Spola's own
            again = self._share_again(pair_id) if kind == "link-lost" else ""
            self.tray.notify(titles.get(kind, "{name}").format(name=name), message,
                             (lambda: self._share(again)) if again else (lambda: self._review(pair_id)),
                             tag=f"{kind}-{pair_id}")
            return
        note = Gio.Notification.new(titles.get(kind, "{name}").format(name=name))
        note.set_body(message)
        note.set_default_action_and_target("app.review", GLib.Variant("s", pair_id))
        again = self._share_again(pair_id) if kind == "link-lost" else ""
        if again:
            # the folder its files are in now: Share on Koofr, where a new link is made
            note.set_default_action_and_target("app.share", GLib.Variant("s", again))
            note.add_button_with_target(_("Share Again…"), "app.share", GLib.Variant("s", again))
        if kind in ("login", "confirm", "repair", "error", "gone", "settings"):
            note.set_priority(Gio.NotificationPriority.HIGH)
        self.send_notification(f"{kind}-{pair_id}", note)

    def _share_again(self, pair_id: str) -> str:
        """Where to share again after a link was lost: the one folder its
        files went to, on this computer ("" when there is not just one)."""
        pair, rt = self.engine.cfg.pair(pair_id), self.engine.runtime.get(pair_id)
        places = {risk.successor for risk in (rt.lost_links if rt else []) if risk.successor}
        return os.path.join(pair.local, places.pop()) if pair is not None and len(places) == 1 else ""

    # -- quitting -------------------------------------------------------------------

    def _on_terminate(self) -> bool:
        """SIGTERM: systemd at the end of the session (or a session bus that
        went away: GLib raises SIGTERM then). systemd SIGKILLs a Flatpak
        app 5 s later, so the runs get seconds, not minutes (engine.shutdown
        with hurry), before the compositor quits (0.2 s later on 06/12/2026):
        GTK, losing it, ends the process on the spot."""
        self._quit(hurry=True)
        return True                         # a second one changes nothing (_quitting)

    def _quit(self, hurry: bool = False) -> None:
        if self._quitting:
            return
        self._quitting = True

        def done():
            # each step on its own: at the end of the session the bus or the
            # display may be gone, and the process must end all the same
            for step in (self.status_file and self.status_file.stop, self.tray and self.tray.stop,
                         self.sync_service and self.sync_service.stop, self.sleep and self.sleep.stop,
                         self.explorer_status and self.explorer_status.stop):
                if step:
                    try:
                        step()
                    except Exception as e:
                        complain("quitting", e)
            self.release()
            self.quit()
            self._quit_done = True

        # what the window and the tray show, and the window's size, but never
        # in the way of the runs' stop (a closed bus raised here on 06/12/2026)
        try:
            if self.window:
                self.window.set_visible(False)
                self.window.save_state()
            if self.tray:
                self.tray.set_tooltip(APP_NAME, _("Stopping…"))
        except Exception as e:
            complain("quitting", e)
        self.engine.shutdown(done, hurry)


def main(argv=None) -> int:
    if WINDOWS:
        # the system title bar on the main window, before GTK starts (see
        # MainWindow): with GTK's own, Windows does not snap the window
        os.environ.setdefault("GTK_CSD", "0")
        # this process was started by a click: the Spola already running, which
        # gets the request, may put its window in front (see winquirks.py)
        from . import winquirks
        winquirks.allow_front()
    return SpolaApp().run(sys.argv if argv is None else argv)
