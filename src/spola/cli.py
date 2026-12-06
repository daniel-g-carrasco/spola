"""Command line: the app's own engine (app/engine.py) without its window, so
the same rules and protections as there: the same preparation of a run
(the public links it would remove, the folders moved and the renames by
case alone done on Koofr first, the space on this computer), the same
safety checks, and a confirmation bound to the preview it was given for.
Commands that change the configuration or a pair's state refuse to run
while the app is running (it owns them then).

    spola login
    spola add ~/scratch/spola-test /spola-test
    spola status
    spola preview spola-test
    spola align spola-test          # first alignment: preview, then asks
    spola sync spola-test [--dry-run] [--force]
"""

from __future__ import annotations

import argparse
import getpass
import os
import signal
import sys
import threading
import time
from pathlib import Path

from gi.repository import GLib

from spola.app import config, koofr_api, preflight
from spola.data import listings
from . import APP_ID, KOOFR_APP_PASSWORDS_URL, __version__
from spola.app.account import AccountError, Credentials, check
from .i18n import _, count, ngettext
from spola.app import services
from spola.app.engine import Engine, Preview, Status
from spola.app.storage import Paths
from spola.core.progress import progress_text
from spola.app.rclone import Mode, Outcome, Result, default_excluded, find_rclone
from spola.app.runner import PairBusy, release_pair_lock, take_pair_lock

COMMANDS = ("login", "logout", "status", "add", "remove", "preview", "align", "repair", "sync", "verify",
            "import-koofr-desktop", "forget-windows")
STATUS_FRESH_S = 3 * 60     # the running app writes its status file every minute
TICK_MS = 100               # how often the main loop wakes up to look at Ctrl+C
# what the engine says to the user (its "attention" signal) that the command
# line prints as it is: the rest it says in its own way (the plan, the status)
SAID = ("link-lost", "conflicts", "resolved", "gone", "settings", "verify")


def _app_running(paths: Paths) -> bool:
    """Whether Spola runs: its name on the session bus. Without a bus to
    ask, its status file written lately (not on Windows) answers; without
    that either, a word on stderr rather than a silent no."""
    try:
        from gi.repository import Gio, GLib
        bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
        reply = bus.call_sync("org.freedesktop.DBus", "/org/freedesktop/DBus", "org.freedesktop.DBus",
                              "NameHasOwner", GLib.Variant("(s)", (APP_ID,)), None,
                              Gio.DBusCallFlags.NONE, 2000, None)
        return bool(reply.unpack()[0])
    except Exception as e:
        try:
            if time.time() - paths.status_file.stat().st_mtime < STATUS_FRESH_S:
                return True
        except OSError:
            pass
        print(_("Cannot tell whether Spola is running ({error}): make sure it is not.").format(error=e),
              file=sys.stderr)
        return False


def _fail(message: str) -> int:
    print(message, file=sys.stderr)
    return 1


def _credentials(cfg: config.Config, rclone: str, dev_remote: str | None) -> Credentials | None:
    if dev_remote:          # the developer's local folder as Koofr (jobs.dev_remote)
        return Credentials("dev@localhost", "")
    from spola.app import secrets       # (libsecret: not needed, nor always there, without an account)
    password = secrets.lookup(cfg.user) if cfg.user else None
    return Credentials.from_password(cfg.user, password, rclone) if password else None


def _find_pair(cfg: config.Config, key: str) -> config.Pair | None:
    for pair in cfg.pairs:
        if key in (pair.id, pair.name) or Path(key).expanduser().resolve() == Path(pair.local):
            return pair
    return None


def _print_plan(outcome: Outcome, message: str = "") -> None:
    """What the run does, or did, as the window's preview lists it; then,
    for a run that did not end well, why (`message`: the engine's words for
    it, else rclone's)."""
    plan = outcome.plan
    sections = [
        (plan.upload, _("Copied to Koofr")),
        (plan.download, _("Copied to this computer")),
        (plan.replace_local, _("Replaced here by the newer Koofr version (the old one goes to the backup)")),
        (plan.delete_local, _("Deleted here (moved to Spola's backup)")),
        (plan.delete_remote, _("Deleted on Koofr")),
        (plan.conflicts, _("Changed on both sides: both versions are kept")),
        (plan.refused, _("Left out: Koofr does not accept these names (rename them to sync them)")),
        ([f"{old} \u2192 {new}" for old, new in plan.moved_remote],
         _("Moved or renamed here: moved the same way on Koofr")),
        ([f"{old} \u2192 {new}" for old, new in plan.moved_local],
         _("Moved or renamed on Koofr: moved the same way here")),
    ]
    if plan.empty and outcome.result is Result.OK:
        print(_("Nothing to do: the two folders already match."))
    for paths, title in sections:
        if paths:
            print(f"\n{title}: " + ngettext("{n} file", "{n} files", len(paths)).format(n=len(paths)))
            for p in paths[:50]:
                print(f"  {p}")
            if len(paths) > 50:
                print("  " + _("…and {n} more").format(n=len(paths) - 50))
    message = message or outcome.message
    if outcome.result is not Result.OK and message:
        print("\n" + message)


def _save(cfg, paths) -> None:
    try:
        config.save(cfg, paths.config_file)
    except OSError as e:
        _fail(_("The settings could not be saved: {error}").format(error=e.strerror or str(e)))
        raise SystemExit(1) from None




class Driver:
    """The engine without its window: what a command asks goes through the
    engine's queue, preparation and confirmation, and the main loop turns
    until the answer is there and the engine is quiet (its runs, the
    previews and the work after a run, such as the manifest of the copies
    kept and a conflict rule, all done). Ctrl+C stops what runs as quitting
    the app does: gracefully, and at once on a second Ctrl+C."""

    def __init__(self, paths: Paths, cfg: config.Config):
        self.engine = Engine(paths, cfg)
        self.engine.watch_folders = False
        self.said: list[tuple[str, str]] = []        # (kind, message) of the engine's "attention"
        self.asked: Outcome | None = None            # the end of the last run asked for here ("manual")
        self.progress = False
        self._shown = 0                 # the width of the progress line written, 0 when none
        self._before = set(threading.enumerate())
        self.engine.connect("attention", lambda _e, _pid, kind, message: self.said.append((kind, message)))
        self.engine.connect("run-finished", self._run_finished)
        self.engine.connect("pair-changed", self._pair_changed)

    def sign_in(self, creds: Credentials) -> None:
        # not Engine.set_credentials: that starts a run of every folder, as
        # when the app signs in
        self.engine.creds = creds

    def _run_finished(self, engine: Engine, pair_id: str, reason: str) -> None:
        if reason == "manual":
            self.asked = engine.runtime[pair_id].last_outcome

    def _pair_changed(self, engine: Engine, pair_id: str) -> None:
        rt = engine.runtime.get(pair_id)
        real = rt is not None and rt.run is not None and rt.task is not None and not rt.task.dry_run
        text = progress_text(rt.stats, rt.activity.deletes_queued)[0] if self.progress and real else ""
        if text:            # the line of the window's row, written over itself (spaces: no escape codes on Windows)
            print(f"\r  {text.ljust(self._shown)}", end="", flush=True)
            self._shown = max(self._shown, len(text))

    def quiet(self) -> bool:
        engine = self.engine
        return (not engine.queue and engine.active is None and engine.previewing is None
                and not GLib.MainContext.default().pending()
                and all(t in self._before or not t.is_alive() for t in threading.enumerate()))

    def turn(self, until) -> bool:
        """The main loop, until `until()`; False if Ctrl+C stopped it."""
        stops = []
        previous = signal.signal(signal.SIGINT, lambda *_args: stops.append(True))
        tick = GLib.timeout_add(TICK_MS, lambda: True)      # wakes the loop up to see a Ctrl+C
        context, seen, stopped = GLib.MainContext.default(), 0, []
        try:
            while not (stopped if seen else until()):
                context.iteration(True)
                if len(stops) > seen:
                    seen = len(stops)
                    if seen == 1:
                        print("\n" + _("Stopping (the current transfers finish first; "
                                       "press Ctrl+C again to stop at once)…"), file=sys.stderr)
                    self.engine.shutdown(lambda: stopped.append(True), hurry=seen > 1)
        finally:
            GLib.source_remove(tick)
            signal.signal(signal.SIGINT, previous)
            if self._shown:
                print()
                self._shown = 0
        return not seen

    def preview(self, pair: config.Pair, mode: Mode, force: bool) -> tuple[Preview | None, Outcome | None, str]:
        """The engine's preview: (what it kept of it, its outcome, or why there is none)."""
        got = []
        kept = self.engine.preview(pair.id, mode, force, lambda outcome, error: got.append((outcome, error)))
        if not self.turn(lambda: got):
            return kept, None, _("Stopped.")
        return (kept, *got[0])

    def confirm(self, pair: config.Pair, mode: Mode, force: bool) -> tuple[Outcome | None, str]:
        """The run the preview just shown was confirmed for, and what follows
        it (the run that seals an alignment, the comparison after it)."""
        got = []
        self.progress = True
        self.engine.confirm(pair.id, mode, force, lambda outcome, error: got.append((outcome, error)))
        if not (self.turn(lambda: got) and self.turn(self.quiet)):
            return None, _("Stopped.")
        return got[0]

    def sync(self, pair: config.Pair) -> str:
        """Sync Now: "" once its run is over (or could not start: the pair's
        status says why), else why no run follows."""
        self.progress = True
        why = self.engine.request_sync(pair.id, "manual")
        if why:
            return why
        return "" if self.turn(self.quiet) else _("Stopped.")

    def verify(self, pair: config.Pair) -> tuple[Outcome | None, str]:
        got = []
        self.engine.verify(pair.id, lambda outcome, error: got.append((outcome, error)))
        if not self.turn(lambda: got):
            return None, _("Stopped.")
        return got[0]

    def tell(self) -> None:
        """What the engine said along the way, as the app's notifications would."""
        for kind, message in self.said:
            if kind in SAID:
                print(message)
        self.said = []


def _print_links(preview: Preview | None) -> None:
    """The public links the previewed run would remove on Koofr, as the
    window's preview names them."""
    risks = preview.links_at_risk if preview is not None else ()
    if not risks:
        return
    print("\n" + _("Public Links That Stop Working") + ": "
          + _("Koofr removes a public link together with the file or folder it points to. "
              "A new link has a different address: whoever has the old one needs the new one."))
    for risk in risks:
        print(f"  {risk.path}  ("
              + ngettext("Opened {n} time", "Opened {n} times", risk.opened).format(n=count(risk.opened)) + ")")
        if risk.successor:
            print("    " + _("Its files seem to be in “{folder}” now: after the sync, share that folder "
                             "again.").format(folder=risk.successor))


def _next_step(pair: config.Pair, status: Status) -> None:
    if status is Status.NEEDS_CONFIRMATION:
        print(_("Look at the preview (spola preview {id} --force) and confirm with: spola sync {id} --force")
              .format(id=pair.id))
    elif status is Status.NEEDS_REPAIR:
        print(_("Repair with: spola repair {id}").format(id=pair.id))


def _ask(question: str) -> bool:
    try:
        return input(f"{question} [y/N] ").strip().lower() in ("y", "yes", "s", "si", "sì")
    except (EOFError, KeyboardInterrupt):
        print()
        return False


def _forget_windows() -> int:
    """For the uninstaller: Spola's sync roots of this user and its entries,
    out of File Explorer (the folders and their files stay as they are)."""
    if os.name != "nt":
        return 0
    from spola.app import cloudfiles, explorer
    explorer.unregister()
    failed = []
    try:
        cloudfiles.winrt_thread()
        prefix = cloudfiles.root_id(cloudfiles.user_sid(), "")
        for identity in set(cloudfiles.registered()) | cloudfiles.left_behind(prefix):
            if identity.startswith(prefix):
                try:
                    cloudfiles.unregister(identity)
                except OSError as e:          # the others still go
                    failed.append(f"{identity}: {e}")
    except OSError as e:
        failed.append(str(e))
    return _fail("\n".join(failed)) if failed else 0


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(prog="spola", description=_("Keep folders in sync with Koofr."))
    parser.add_argument("--version", action="version", version=f"Spola {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("login", help=_("sign in with your Koofr e-mail and an app password"))
    sub.add_parser("logout", help=_("remove the app password from the keyring"))
    sub.add_parser("status", help=_("show the folder pairs"))
    p = sub.add_parser("add", help=_("add a folder pair"))
    p.add_argument("local")
    p.add_argument("remote")
    p = sub.add_parser("remove", help=_("forget a folder pair (no file is deleted)"))
    p.add_argument("pair")
    p = sub.add_parser("import-koofr-desktop", help=_("take over the folder pairs of Koofr Desktop (stopped first)"))
    p.add_argument("--config", default=None, help=_("Koofr Desktop's config.json (default: ~/.koofr/config.json; on Windows, koofr\\config.json in %%APPDATA%%)"))
    sub.add_parser("forget-windows", help=_("Windows: take Spola's status and entries out of File Explorer "
                                            "(the uninstaller does it)"))
    for name, text in (("preview", _("show what the next sync would do")),
                       ("align", _("first alignment of a new pair (preview, then asks)")),
                       ("repair", _("new alignment after a critical error (preview, then asks)")),
                       ("sync", _("sync a pair now")),
                       ("verify", _("compare both sides by size and checksum, changing nothing"))):
        p = sub.add_parser(name, help=text)
        p.add_argument("pair")
        if name in ("sync", "preview"):
            p.add_argument("--force", action="store_true",
                           help=_("go past the safety checks (only after looking at the preview)"))
        if name == "sync":
            p.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)
    if args.command == "forget-windows":
        return _forget_windows()

    paths = services.app_paths()
    cfg = config.load(paths.config_file)
    for notice in cfg.notices:
        print(_("Settings: {what}").format(what=f"{notice.kind} {notice.detail} {notice.reason}".rstrip()),
              file=sys.stderr)
    rclone = find_rclone()
    if rclone is None:
        return _fail(_("rclone was not found."))
    # a run from here next to the window's own would share the pair's state
    # (listings read, the exclude file written) with only rclone's lock
    # between them: the window does it, or Spola quits first
    touches_pair = args.command in ("login", "logout", "add", "remove", "align", "repair", "import-koofr-desktop",
                                    "sync", "preview", "verify")
    if touches_pair and _app_running(paths):
        return _fail(_("Spola is running: use its window, or quit it first."))

    if args.command == "login":
        from spola.app import secrets
        print(_("Create an app password at {url}").format(url=KOOFR_APP_PASSWORDS_URL))
        user = input(_("Koofr e-mail: ")).strip()
        password = getpass.getpass(_("App password: "))
        try:
            creds = Credentials.from_password(user, password, rclone)
            quota = check(rclone, paths, creds)
        except AccountError as e:
            return _fail(str(e))
        secrets.store(user, password)
        cfg.user = user
        try:
            cfg.mount_id = koofr_api.primary_mount_id(user, password)
        except koofr_api.ApiError:
            pass
        _save(cfg, paths)
        print(_("Signed in. Free space: {free} GB").format(free=(quota.free or 0) // 1024**3))
        return 0

    if args.command == "logout":
        from spola.app import secrets
        if cfg.user:
            secrets.clear(cfg.user)
        print(_("Signed out."))
        return 0

    if args.command == "import-koofr-desktop":
        from spola.app import migrate, secrets
        password = secrets.lookup(cfg.user) if cfg.user and not cfg.mount_id else None
        if password:
            # the account's own storage, to leave out the shared folders
            try:
                cfg.mount_id = koofr_api.primary_mount_id(cfg.user, password)
            except koofr_api.ApiError:
                pass
        try:
            report = migrate.import_koofr_desktop(cfg, Path(args.config) if args.config else None)
        except migrate.KoofrDesktopActive as e:
            return _fail(str(e))
        _save(cfg, paths)
        for item in report.added:
            state = _("paused") if item.pair.paused else _("to align")
            print(f"+ [{item.pair.id}] {item.pair.local}  \u21c4  Koofr {item.pair.remote}  ({state})")
            for w in item.warnings[:5]:
                print(f"    {w.message} {w.path}")
            if len(item.warnings) > 5:
                print("    " + _("\u2026and {n} more").format(n=len(item.warnings) - 5))
        for local, why in report.skipped:
            print(f"- {local}: {why}")
        print(_("Added {n} pairs. Next: spola align <pair> for each, preview first.").format(n=len(report.added)))
        return 0

    if args.command == "status":
        print(_("Account: {user}").format(user=cfg.user or "-"))
        for pair in cfg.pairs:
            state = (_("paused") if pair.paused else _("active")) if pair.initialized else _("first alignment to confirm")
            count = listings.count(paths.workdir(pair.id))
            print(f"\n[{pair.id}] {pair.name}: {state}")
            print(f"  {pair.local}  ⇄  Koofr {pair.remote}")
            if count is not None:
                print("  " + _("{n} entries in the last synced state").format(n=count))
        return 0

    if args.command == "add":
        local = str(Path(args.local).expanduser().resolve())
        remote = config.normalize_remote(args.remote)
        problems = (preflight.check_local_root(local) + preflight.check_overlap(local, remote, cfg)
                    + preflight.check_koofr_desktop(local, preflight.koofr_desktop_config()))
        if remote == "/":
            problems.append(preflight.Problem("remote-root", _("Choose a folder on Koofr, not the whole Koofr storage."), "/"))
        problems = problems or preflight.scan_names(local, remote, skip=default_excluded)
        if problems:
            for p in problems:
                print(f"- {p.message} {p.path}", file=sys.stderr)
            return 1
        dev, ino = preflight.root_identity(local)
        pair = config.Pair(config.Pair.new_id(), local, remote, root_dev=dev, root_ino=ino)
        preflight.claim_root(pair)
        cfg.pairs.append(pair)
        _save(cfg, paths)
        print(_("Added [{id}]. Next: spola align {id}").format(id=pair.id))
        return 0

    pair = _find_pair(cfg, args.pair)
    if pair is None:
        return _fail(_("No such pair: {key}").format(key=args.pair))

    if args.command == "remove":
        # under the pair's lock: a run of it in another process keeps its
        # state until it is over (then no run finds the pair any more)
        try:
            lock = take_pair_lock(paths.lock_file(pair.id))
        except PairBusy:
            return _fail(_("This folder is being synced by another Spola process."))
        try:
            cfg.pairs.remove(pair)
            _save(cfg, paths)
            preflight.release_root(pair)
        finally:
            release_pair_lock(lock)
        paths.forget(pair.id)
        print(_("Removed. No file was deleted."))
        return 0

    driver = Driver(paths, cfg)
    creds = _credentials(cfg, rclone, driver.engine.dev_remote)
    if creds is None:
        return _fail(_("Not signed in: run 'spola login'."))
    driver.sign_in(creds)
    rt = driver.engine.runtime[pair.id]

    if args.command == "verify":
        outcome, error = driver.verify(pair)
        if outcome is None:
            return _fail(error)
        if outcome.result is not Result.OK:
            return _fail(outcome.message)
        plan = outcome.plan
        print(ngettext("{n} file the same on both sides", "{n} files the same on both sides", outcome.identical)
              .format(n=outcome.identical))
        for title, items in ((_("Only on this computer"), plan.upload), (_("Only on Koofr"), plan.download),
                             (_("Different"), plan.conflicts), (_("Could not be compared"), plan.error_paths)):
            if items:
                print(f"{title} ({len(items)}):")
                for path in items:
                    print(f"  {path}")
        return 0 if not (plan.upload or plan.download or plan.conflicts or plan.error_paths) else 1

    if args.command == "preview" or (args.command == "sync" and args.dry_run):
        mode = Mode.SYNC if pair.initialized or args.command == "sync" else Mode.RESYNC
        kept, outcome, error = driver.preview(pair, mode, args.force)
        if outcome is None:
            return _fail(error)
        _print_links(kept)
        _print_plan(outcome)
        return 0 if outcome.result is Result.OK else 1

    if args.command in ("align", "repair"):
        if args.command == "align" and pair.initialized:
            return _fail(_("This pair is already aligned."))
        kept, outcome, error = driver.preview(pair, Mode.RESYNC, False)
        if outcome is None:
            return _fail(error)
        _print_plan(outcome)
        if outcome.result is not Result.OK or not _ask("\n" + _("Go ahead?")):
            return 1
        outcome, error = driver.confirm(pair, Mode.RESYNC, False)
        if outcome is not None and outcome.result is Result.OK and pair.initialized:
            print(_("Aligned."))
            driver.tell()
            return 0
        driver.tell()
        if outcome is None:
            return _fail(error)
        _print_plan(outcome, rt.message)
        return 1

    if args.command == "sync":
        why = driver.sync(pair)
        if why:
            return _fail(why)
        outcome = driver.asked
        if args.force and rt.status is Status.NEEDS_CONFIRMATION:
            # as the window's review: the preview past the checks, then a
            # confirmation bound to what it showed
            print(rt.message)
            kept, outcome, error = driver.preview(pair, Mode.SYNC, True)
            if outcome is None:
                return _fail(error)
            _print_links(kept)
            _print_plan(outcome)
            if outcome.result is not Result.OK or not _ask("\n" + _("Go past the safety checks and do this?")):
                return 1
            outcome, error = driver.confirm(pair, Mode.SYNC, True)
            if outcome is None:
                return _fail(error)
        if outcome is None:             # the run did not start: the pair's status says why
            _fail(rt.message)
        else:
            _print_plan(outcome, rt.message)
        driver.tell()
        _next_step(pair, rt.status)
        return 0 if outcome is not None and outcome.result is Result.OK else 1
    return 1
