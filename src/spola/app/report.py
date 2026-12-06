"""What a report of a problem needs, in one text: the shared part of every
app of the template (diagnostics.summary and diagnostics.storage: versions,
whether Spola runs from the sources or built, its folders, the room they
take) with Spola's own lines on top: rclone, the account, the conditions it
runs in, every synced folder with its state and last outcome, the room its
logs, listings and backups take. The About window shows it under
Troubleshooting, with a Save button.

It is made to be pasted in a public issue (SECURITY.md), so it names no
one and nothing of the user's (Redactor): no password, no e-mail, the home
folder as "~", the synced folders as folder-1, folder-2... in the order of
the rows of Spola's window (where the user sees which is which), and the
messages of a sync without the names and paths of files."""

from __future__ import annotations

import getpass
import os
import re
import subprocess
import time
from pathlib import Path
from types import SimpleNamespace

from spola import APP_NAME, __version__
from spola.core import places
from spola.core.grouping import group_pairs
from spola.data import listings
from . import diagnostics
from .diagnostics import human, tree_size
from .storage import Paths
from .rclone import no_window

# what a path looks like in a message, once the known folders are replaced,
# from the start of a word: an address; a path from a root (/x, ~/x, C:\x,
# \\server\x, folder-1/x), up to ": " or the end of the line, since a name may
# have spaces; a relative one with three names or more, or two with an
# extension (a file)
_SEP = r"[/\\]"
_NAME = r"[^\s'\"“”/\\]+"
_START = r"(?<![^\s'\"“”(\[=])"
_ROOTED = rf"(?:[A-Za-z]:{_SEP}|\\\\|~{_SEP}|/|folder-\d+(?: on Koofr)?{_SEP})"
_PATH = re.compile(
    rf"{_START}[a-z][a-z0-9+.-]*://\S+"
    rf"|{_START}{_ROOTED}[^\n'\"“”]*?(?=:\s|[,;]\s|['\"“”)\]]|\s*$)"
    rf"|{_START}{_NAME}(?:{_SEP}{_NAME}){{2,}}{_SEP}?"
    rf"|{_START}{_NAME}{_SEP}[^\s'\"“”/\\]*\.[A-Za-z0-9]{{1,8}}\b",
    re.I | re.M)
# rclone's own form: "ERROR : <path>: <what happened>", a name may have spaces
_RCLONE = re.compile(r"\b(ERROR|NOTICE|INFO|DEBUG|CRITICAL)(\s*:\s*)[^\n]+?(:\s)")
# a name Spola quotes in its messages: “name”, or a path quoted by rclone or the system
_QUOTED = re.compile(r"“[^”\n]*”|\"[^\"\n]*[/\\][^\"\n]*\"|'[^'\n]*[/\\][^'\n]*'")


class Redactor:
    """S-06: what a pasted report must not show. Every text of the report
    goes through text(); the messages of a sync also through message()."""

    def __init__(self, pairs=(), home: str | os.PathLike | None = None, user: str | None = None):
        self.folders: dict[str, str] = {}
        replace: list[tuple[str, str]] = []
        rows = [pair_id for _parent, members in group_pairs(pairs) for pair_id, _title in members]
        by_id = {pair.id: pair for pair in pairs}
        for n, pair_id in enumerate(rows, 1):
            label = self.folders[pair_id] = f"folder-{n}"
            pair = by_id[pair_id]
            replace += [(form, label) for form in _forms(pair.local)]
            remote = pair.remote.strip("/")
            if remote:
                replace += [("/" + remote, label + " on Koofr"), (remote, label + " on Koofr")]
        if home is None:
            home = Path.home()
        self._homes = [form for form in _forms(os.fspath(home)) if form.strip("/\\")]
        replace += [(form, "~") for form in self._homes]
        # the longest first: a folder inside the home is named before the home is
        self._replace = sorted(set(replace), key=lambda r: len(r[0]), reverse=True)
        self._names = {by_id[pair_id].name: label for pair_id, label in self.folders.items()
                       if len(by_id[pair_id].name) > 2}
        if user is None:
            try:
                user = getpass.getuser()
            except (OSError, KeyError, ImportError):
                user = ""
        self._user = user if len(user) > 1 else ""

    def in_home(self, path: str) -> bool:
        """A folder under the home: said in the report instead of where it is."""
        return any(places.within(form, home) for form in _forms(path) for home in self._homes)

    def text(self, text: str) -> str:
        """The home as "~", the synced folders by their label, the user's
        name nowhere."""
        for old, new in self._replace:
            text = re.sub(rf"(?<![\w.-]){re.escape(old)}(?=$|[^\w.-])", lambda _m, new=new: new, text,
                          flags=re.I if os.name == "nt" else 0)
        if self._user:
            text = re.sub(rf"(?<![\w.-]){re.escape(self._user)}(?![\w-])", "<user>", text)
        return text

    def message(self, text: str) -> str:
        """A message of a sync or of rclone, as text() leaves it, with no
        file or folder named: what happened stays, not to what."""
        text = self.text(str(text))
        text = _RCLONE.sub(lambda m: f"{m.group(1)}{m.group(2)}<path>{m.group(3)}", text)
        text = _QUOTED.sub(lambda m: m.group(0)[0] + "…" + m.group(0)[-1], text)
        text = _PATH.sub(_path, text)
        for name, label in self._names.items():
            text = re.sub(rf"(?<![\w.-]){re.escape(name)}(?![\w-])", label, text)
        return text


def _forms(path: str) -> list[str]:
    """A folder as it may be written: as given, normalized, through its
    links (Fedora Atomic's /home is /var/home), with either separator."""
    forms = {path, os.path.normpath(path)}
    try:
        forms.add(os.path.realpath(path))
    except (OSError, ValueError):
        pass
    for form in list(forms):
        if form.startswith("/var/home/"):
            forms.add(form[len("/var"):])
        elif form.startswith("/home/"):
            forms.add("/var" + form)
        forms.add(form.replace("\\", "/"))
        forms.add(form.replace("/", "\\"))
    return [form.rstrip("/\\") for form in forms if form.rstrip("/\\")]


def _path(match: re.Match) -> str:
    """A path in a message as <path>, the punctuation after it kept;
    "~" and a folder's label, already safe, stay as they are."""
    found = match.group(0)
    tail = len(found) - len(found.rstrip(".,:;)]"))
    body = found[:len(found) - tail] if tail else found
    return "<path>" + found[len(body):]


def rclone_version(rclone: str | None) -> str:
    if not rclone:
        return "not found"
    try:
        out = subprocess.run([rclone, "version"], capture_output=True, text=True, timeout=10, **no_window())
        return (out.stdout.splitlines() or ["?"])[0].strip()
    except (OSError, subprocess.SubprocessError) as e:
        return f"{type(e).__name__}: {e}"


def summary(engine, toolkit: str = "GTK not loaded") -> str:
    """The quick part, read on the main loop: versions, settings, folders.
    `toolkit` is the gui's line about its own versions (gui/ui.py)."""
    cfg, paths = engine.cfg, engine.paths
    redact = Redactor(cfg.pairs)
    # Spola has no theme or language of its own (it follows the desktop):
    # the shared lines get what it has, the settings file's notices included
    preferences = SimpleNamespace(theme=None, language=None, check_updates=cfg.check_updates,
                                  notices=cfg.notices)
    lines = [
        diagnostics.summary(APP_NAME, __version__, preferences, paths, toolkit),
        f"rclone: {engine.rclone or 'not found'}",
        f"backups: {paths.data / 'backup'}",
        f"account: {'yes' if cfg.user else 'none'}, signed in: {'yes' if engine.creds is not None else 'no'}, "
        f"mount: {'known' if cfg.mount_id else 'unknown'}",
    ]
    space = engine.space
    if space is not None:
        lines.append(f"space on Koofr: {human(space.used)} of {human(space.total)}, {human(space.free)} free")
    network = getattr(engine, "network", None)
    if network is not None:
        available = engine.network_available() if hasattr(engine, "network_available") \
            else network.get_network_available()
        metered = engine.network_metered() if hasattr(engine, "network_metered") else network.get_network_metered()
        lines.append(f"network: available {available} (GLib {network.get_network_available()}), metered {metered}")
    power = getattr(engine, "power", None)
    if power is not None:
        lines.append(f"power saver: {power.get_power_saver_enabled()}")
    blocked = engine.blocked_reason() if hasattr(engine, "blocked_reason") else ""
    lines.append(f"all paused: {cfg.paused_all}, blocked: {redact.message(blocked) if blocked else 'no'}")
    lines.append(f"preferences: poll {cfg.poll_minutes} min, full check {cfg.full_check_minutes} min, "
                 f"backups {cfg.backup_days} days, limits {cfg.bwlimit or 'none'}, keep awake {cfg.keep_awake}, "
                 f"pause on metered {cfg.pause_on_metered}, on power saver {cfg.pause_on_power_saver}, "
                 f"conflicts {cfg.conflict_rule!r}, autostart {cfg.autostart}, "
                 f"instance id {'yes' if cfg.instance_id else 'none'}")
    lines.append(f"folders: {len(cfg.pairs)}")
    for pair_id, label in redact.folders.items():          # in the order of the window's rows
        pair = cfg.pair(pair_id)
        rt = engine.runtime.get(pair_id)
        where = "in ~" if redact.in_home(pair.local) else "outside ~"
        lines.append(f"  [{pair.id}] {label} ({where}) <-> {label} on Koofr")
        lines.append(f"    initialized {pair.initialized}, paused {pair.paused}, max delete {pair.max_delete_percent}%, "
                     f"conflicts {pair.conflict_rule or 'default'!s}, root {pair.root_dev}:{pair.root_ino}")
        if rt is None:
            continue
        status = getattr(rt.status, "name", str(rt.status))
        lines.append(f"    status: {status} {redact.message(rt.message)!r}"
                     + (f", safety {rt.safety}" if rt.safety else "")
                     + (f", gone {rt.gone}" if rt.gone else "")
                     + (f", retries {rt.retries}" if rt.retries else "")
                     + (f", could not start: {redact.message(rt.last_failure)!r}" if rt.last_failure else ""))
        out = rt.last_outcome
        if out is not None:
            result = getattr(out.result, "name", str(out.result))
            at = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(rt.last_sync)) if getattr(rt, "last_sync", 0) \
                else "?"
            lines.append(f"    last run: {result}, exit {out.exit_code}, {redact.message(out.message)!r}, "
                         f"last success {at}")
        if rt.conflicts:
            lines.append(f"    conflicts: {len(rt.conflicts)}")
        if rt.refused:
            lines.append(f"    files left out: {len(rt.refused)}")
    return redact.text("\n".join(lines))


def storage(paths: Paths, rclone: str | None, pair_ids=()) -> str:
    """The slow part, for a thread: rclone's version, the entries of each
    folder's listings (a read of both, tens of MB for a big folder), the
    room taken by the logs, listings and backups, then the shared part (the
    room of the state and data folders, the Python that runs)."""
    redact = Redactor()
    lines = [f"rclone version: {rclone_version(rclone)}"]
    for pair_id in pair_ids:
        try:
            counts = listings.counts(paths.workdir(pair_id))
        except OSError as e:
            lines.append(f"[{pair_id}] listings: {redact.message(e)}")
            continue
        lines.append(f"[{pair_id}] listings: {counts[0]} entries here, {counts[1]} on Koofr" if counts
                     else f"[{pair_id}] listings: none")
    for label, folder in (("logs", paths.state / "logs"), ("listings", paths.state / "bisync"),
                          ("backups", paths.data / "backup")):
        if folder.is_dir():
            files, size = tree_size(folder)
            lines.append(f"{label}: {files} files, {human(size)}")
        else:
            lines.append(f"{label}: none")
    lines.append(diagnostics.storage(paths))
    return redact.text("\n".join(lines))
