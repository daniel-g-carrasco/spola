"""Terminal front end. The profile owner executes every command on its engine."""

from __future__ import annotations

import argparse
import getpass
import json
from types import SimpleNamespace
import os
import signal
import sys
import threading
import time

from gi.repository import GLib

from spola.app import commands, config, control, plan_text, preferences
from . import APP_ID, KOOFR_APP_PASSWORDS_URL, __version__
from spola.app.account import Credentials
from .i18n import _, ngettext
from spola.app import services
from spola.app.engine import Engine, Preview
from spola.app.pair_status import Status, status_text
from spola.app.storage import Paths
from spola.core.progress import progress_text
from spola.app.rclone import Outcome, Plan
from spola.app.runner import PairBusy

ACTIONS = {
    "status": _("Show live status and pending actions"),
    "activity": _("Recently Synced Files"),
    "pause-all": _("Pause All"),
    "resume-all": _("Resume"),
    "sync-all": _("Sync All Now"),
    "settings": _("Read or change preferences"),
    "login": _("sign in with your Koofr e-mail and an app password"),
    "logout": _("remove the app password from the keyring"),
    "folders": _("Browse or create folders on Koofr"),
    "koofr-desktop": _("Check Koofr Desktop startup"),
    "quota": _("Available space on Koofr"),
    "add": _("add a folder pair"),
    "import-koofr-desktop": _("take over the folder pairs of Koofr Desktop (stopped first)"),
    "diagnostics": _("Diagnostic report"),
    "show": _("Open Spola"),
    "quit": _("Quit"),
    "check-updates": _("Check for Updates…"),
    "forget-windows": _("Remove Spola from File Explorer"),
}
PAIR_ACTIONS = {
    "pause": _("Pause"), "resume": _("Resume"), "stop": _("Stop"),
    "sync": _("sync a pair now"), "preview": _("show what the next sync would do"),
    "align": _("first alignment of a new pair (preview, then asks)"),
    "repair": _("new alignment after a critical error (preview, then asks)"),
    "verify": _("compare both sides by size and checksum, changing nothing"),
    "cancel-preview": _("Cancel the preview"), "exclusions": _("Exclusions"),
    "conflicts": _("Conflicts"), "resolve": _("Resolve conflicts"),
    "unsynced": _("Files Not Synced"), "rename": _("Rename refused files"),
    "versions": _("Kept Copies"), "restore": _("Restore a kept copy"),
    "trash": _("Restore from Koofr's Trash"), "restore-trash": _("Restore selected files"),
    "cancel-restore": _("Cancel the restore"),
    "listings": _("List saved sync states"), "recover": _("Resume the Sync"),
    "mkdir": _("Create the missing folder on Koofr"),
    "open": _("Open Folder"), "log": _("Last Sync Log"),
    "sharing": _("Manage links and members"),
    "share": _("Share…"), "copy-link": _("Copy Koofr Share Link"),
    "remove": _("forget a folder pair (no file is deleted)"),
}
COMMANDS = tuple(ACTIONS) + tuple(PAIR_ACTIONS) + ("--json",)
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


def _print_plan(outcome: Outcome, message: str = "") -> None:
    """What the run does, or did, as the window's preview lists it; then,
    for a run that did not end well, why (`message`: the engine's words for
    it, else rclone's)."""
    plan = outcome.plan
    if plan.empty and outcome.complete:
        print(plan_text.nothing_to_do())
    for section in plan_text.sections(plan):
        paths = [f"{old} \u2192 {new}" for old, new in section.items] if section.moves else section.items
        if paths:
            print(f"\n{section.title}: " + ngettext("{n} file", "{n} files", len(paths)).format(n=len(paths)))
            for p in paths:
                print(f"  {p}")
    if not outcome.complete:
        print("\n" + (message or outcome.message or next(iter(plan.errors), "") or _("The preview failed")))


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
        self.progress = False
        self._shown = 0                 # the width of the progress line written, 0 when none
        self._before = set(threading.enumerate())
        self.engine.connect("attention", lambda _e, _pid, kind, message: self.said.append((kind, message)))
        self.engine.connect("pair-changed", self._pair_changed)

    def sign_in(self, creds: Credentials) -> None:
        # not Engine.set_credentials: that starts a run of every folder, as
        # when the app signs in
        self.engine.creds = creds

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


def _print_links(preview: Preview | None) -> None:
    """The public links the previewed run would remove on Koofr, as the
    window's preview names them."""
    risks = preview.links_at_risk if preview is not None else ()
    if not risks:
        return
    print("\n" + plan_text.links_title() + ": " + plan_text.links_explanation())
    for risk in risks:
        print(f"  {risk.path}  ({plan_text.opened(risk.opened)})")
        successor = plan_text.link_successor(risk)
        if successor:
            print("    " + successor)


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


class CommandParser(argparse.ArgumentParser):
    def error(self, message):
        raise ValueError(f"{self.prog}: {message}")


def parse(argv):
    parser = (CommandParser if "--json" in argv else argparse.ArgumentParser)(
        prog="spola", description=_("Keep folders in sync with Koofr."),
        epilog=_("With no command, open the window. Use --background to start in the tray."))
    parser.add_argument("--version", action="version", version=f"Spola {__version__}")
    parser.add_argument("--json", action="store_true", help=_("Print one JSON response without prompting"))
    sub = parser.add_subparsers(dest="command", required=True, metavar="COMMAND")
    parser.set_defaults(force=False, dry_run=False, realign=False, confirm=None)
    for name, description in {**ACTIONS, **PAIR_ACTIONS}.items():
        p = sub.add_parser(name, help=description, description=description)
        p.add_argument("--json", action="store_true", default=argparse.SUPPRESS,
                       help=_("Print one JSON response without prompting"))
        if name in PAIR_ACTIONS:
            p.add_argument("pair", help=_("Pair id, name or local folder"))
        if name in ("sync", "align", "repair", "settings"):
            p.add_argument("--confirm", metavar="CODE", help=_("Use the code from a fresh preview"))
        if name in ("preview", "sync"):
            p.add_argument("--force", action="store_true", help=_("Review a sync stopped by safety checks"))
        if name == "preview":
            p.add_argument("--realign", action="store_true", help=_("Preview a new alignment"))
        elif name == "sync":
            p.add_argument("--dry-run", action="store_true")
        elif name == "status":
            p.add_argument("pair", nargs="?")
        elif name == "settings":
            p.add_argument("--pair")
            p.add_argument("name", nargs="?", help=", ".join(dict.fromkeys([*preferences.GENERAL, *preferences.PAIR])))
            p.add_argument("value", nargs="?")
        elif name == "exclusions":
            p.add_argument("action", choices=("list", "add", "remove", "replace"), nargs="?", default="list")
            p.add_argument("rule", nargs="?", help=_("Filter rule or complete text. Use - to read from stdin."))
        elif name == "folders":
            p.add_argument("remote", nargs="?", default="/")
            p.add_argument("--create", action="store_true")
        elif name == "koofr-desktop":
            p.add_argument("--disable-login", action="store_true")
        elif name == "sharing":
            p.add_argument("action", choices=["list", "create", "edit", "revoke", "invite", "update", "remove"])
            p.add_argument("--path", default="")
            p.add_argument("--member")
            p.add_argument("--email")
            p.add_argument("--role", choices=["viewer", "editor", "custom"])
            p.add_argument("--permissions", type=json.loads)
            p.add_argument("--password-mode", choices=["keep", "set", "remove", "reset"], default="keep")
            p.add_argument("--expires", type=int)
            p.add_argument("--download", choices=["on", "off"])
        elif name == "add":
            p.add_argument("--create", action="store_true")
            p.add_argument("local")
            p.add_argument("remote")
            p.add_argument("--paused", action="store_true")
        elif name == "import-koofr-desktop":
            p.add_argument("--config")
            p.add_argument("--only", action="append")
        elif name in ("resolve", "rename"):
            group = p.add_mutually_exclusive_group(required=True)
            group.add_argument("--path")
            group.add_argument("--all", action="store_true")
            if name == "resolve":
                p.add_argument("choice", choices=preferences.PAIR["conflict_rule"].choices[2:])
                p.add_argument("--date")
        elif name in ("open", "share", "copy-link", "versions"):
            p.add_argument("path", nargs="?", default="")
            if name == "versions":
                p.add_argument("--deleted", action="store_true")
                p.add_argument("--open", metavar="ID")
            if name == "open":
                p.add_argument("--koofr", action="store_true")
        elif name == "restore":
            p.add_argument("version")
            p.add_argument("--mode", choices=["copy", "replace"], default="copy")
        elif name == "restore-trash":
            p.add_argument("deleted", type=int)
            p.add_argument("paths", nargs="+")
        elif name == "recover":
            p.add_argument("name")
        elif name == "show":
            p.add_argument("page", choices=["window", "preferences", "about", "add", "import", "review"],
                           nargs="?", default="window")
            p.add_argument("--pair")
        elif name == "check-updates":
            p.add_argument("--install", metavar="VERSION")
        elif name == "login":
            p.add_argument("--user")
            p.add_argument("--password-stdin", action="store_true")
    args = parser.parse_args(argv)
    if args.command == "settings" and args.confirm is not None and (
            args.name != "backup_days" or args.pair or args.value is None):
        raise ValueError(_("This confirmation is invalid or the plan changed. Request a new preview."))
    if args.dry_run and args.confirm is not None:
        raise ValueError(_("A dry run cannot be confirmed."))
    if args.command == "resolve" and args.date is not None and args.all:
        raise ValueError(_("Choose an existing, unambiguous conflict."))
    if args.command == "exclusions":
        if (args.rule is None) != (args.action == "list"):
            raise ValueError(_("Provide one filter rule per line."))
        if args.rule == "-":
            args.rule = sys.stdin.read()
            if args.action != "replace":
                args.rule = args.rule.rstrip("\r\n")
    if args.command == "sharing" and args.password_mode == "set":
        args.password = sys.stdin.readline().rstrip("\r\n")
    if args.command == "login":
        if args.json and (not args.user or not args.password_stdin):
            raise ValueError(_("Use --user and --password-stdin for non-interactive login."))
        if not args.json:
            print(_("Create an app password at {url}").format(url=KOOFR_APP_PASSWORDS_URL))
        args.user = args.user or input(_("Koofr e-mail: ")).strip()
        args.password = sys.stdin.readline().rstrip("\r\n") if args.password_stdin else getpass.getpass(_("App password: "))
    for field in ("local", "config", "pair"):
        value = getattr(args, field, None)
        if value and (field != "pair" or any(sep in value for sep in ("/", os.sep)) or value in (".", "..", "~")):
            setattr(args, field, os.path.abspath(os.path.expanduser(value)))
    return args


def run(paths, args):
    try:
        with control.owner(paths):
            if _app_running(paths) and args.command != "status":
                return {"error": _("Spola is running without a command channel. Restart the updated version.")}
            cfg = config.load(paths.config_file)
            for notice in cfg.notices:
                print(_("Settings: {what}").format(what=f"{notice.kind} {notice.detail} {notice.reason}".rstrip()),
                      file=sys.stderr)
            driver = Driver(paths, cfg)
            e = driver.engine
            if args.command in ("preview", "align", "repair", "sync", "verify", "recover", "sync-all",
                                "mkdir", "trash", "restore-trash", "quota", "folders", "sharing", "copy-link") or (
                    args.command == "add" and args.create):
                if not e.rclone:
                    return {"error": _("rclone was not found.")}
                creds = _credentials(cfg, e.rclone, e.dev_remote)
                if not creds:
                    return {"error": _("Not signed in: run 'spola login'.")}
                driver.sign_in(creds)
            elif args.command == "import-koofr-desktop" and cfg.user and not cfg.mount_id and e.rclone:
                driver.sign_in(_credentials(cfg, e.rclone, e.dev_remote))
            command = commands.Command(e, vars(args), live=False)
            driver.progress = not args.json
            command.guard(command.start)
            if not driver.turn(command.result.done) or not driver.turn(driver.quiet):
                return {"error": _("Stopped.")}
            result = command.result.result()
            result["notices"] = [message for kind, message in driver.said if kind in SAID]
            return result
    except PairBusy:
        return control.request(paths, vars(args))


def render(data, args):
    if args.json:
        print(json.dumps(data, ensure_ascii=True))
    else:
        for message in data.get("notices", []):
            print(message)
        if "plan" in data:
            plan = Plan(**data["plan"])
            if args.command == "verify":
                print(ngettext("{n} file the same on both sides", "{n} files the same on both sides",
                               data["identical"]).format(n=data["identical"]))
                for title, items in ((_("Only on this computer"), plan.upload), (_("Only on Koofr"), plan.download),
                                     (_("Different"), plan.conflicts), (_("Could not be compared"), plan.error_paths)):
                    if items:
                        print(title, *items, sep="\n  ")
            else:
                _print_links(SimpleNamespace(links_at_risk=[SimpleNamespace(**v) for v in data.get("links", [])]))
                _print_plan(SimpleNamespace(plan=plan, complete=data["complete"], message=data["message"]))
            if data.get("confirm"):
                print("--confirm", data["confirm"])
        elif "pairs" in data and args.command == "status":
            print(_("Account: {user}").format(user=data["account"] or "-"))
            for pair in data["pairs"]:
                state = pair["status"]
                label = _("Spola is closed") if state == "offline" else status_text(Status[state.upper()])
                print(f"[{pair['id']}] {pair['name']}  {label}")
                print(f"  {pair['local']} ⇄ Koofr {pair['remote']}")
                if pair["message"]:
                    print(" ", pair["message"])
                if pair["blocked_paths"]:
                    print(*pair["blocked_paths"], sep="\n")
        elif "text" in data:
            print(data["text"], end="")
        elif not data.get("error"):
            print(json.dumps(data, ensure_ascii=False, indent=2))
        if data.get("error"):
            _fail(data["error"])
            if data.get("status") == "needs_confirmation":
                print(_("Look at the preview (spola preview {id} --force) and confirm with: spola sync {id} --force")
                      .format(id=data["id"]))
            elif data.get("status") == "needs_repair":
                print(_("Repair with: spola repair {id}").format(id=data["id"]))
    return int(bool(data.get("error") or data.get("different") or data.get("errors")))


def main(argv: list[str]) -> int:
    try:
        args = parse(argv)
        if args.command == "forget-windows":
            return _forget_windows()
        paths = services.app_paths()
        data = run(paths, args)
        if (args.command == "sync" and args.force and not args.dry_run and args.confirm is None
                and data.get("status") == "needs_confirmation"):
            args.dry_run = True
            data = run(paths, args)
            args.dry_run = False
        if not args.json and args.command in ("align", "repair", "sync") and data.get("confirm") and not args.dry_run:
            render(data, args)
            if not _ask(_("Go ahead?")):
                return 1
            args.confirm = data["confirm"]
            data = run(paths, args)
        return render(data, args)
    except (ValueError, RuntimeError, EOFError, OSError, GLib.Error) as error:
        return render({"error": str(error) or _("Stopped.")}, SimpleNamespace(json="--json" in argv))
