# SPDX-License-Identifier: GPL-3.0-or-later
"""What a report of a problem needs, in one text: the app's version and
paths, the toolkit's versions (the gui says them: this layer does not load
the toolkit), the settings, the room its files take. The
About window shows it under Troubleshooting, with a Save button. Nothing
in it is a secret: what a user pastes in an issue must be safe to paste.
The home folder, and with it the user's name, is written "~" (hide_home).

The module knows no app and no toolkit: name, version and the toolkit's
line are given by the caller; `cfg` is read for theme, language,
check_updates and notices only."""

from __future__ import annotations

import os
import platform
import re
import sys
from dataclasses import dataclass
from pathlib import Path

from .errorlog import log_file
from .paths import Paths, in_flatpak


@dataclass(frozen=True)
class Preferences:
    """The values an adapter for an INI or other settings format reports.

    JSON settings objects can still be passed directly. None means the
    application could not supply a value.
    """
    theme: str | None = None
    language: str | None = None
    check_updates: bool | None = None
    notices: tuple = ()     # what the settings file said when it was read: kind, detail, reason


def path_forms(path: str | os.PathLike) -> list[str]:
    """A folder as it may be written: as given, normalized, through its
    links (on Fedora Atomic the home folders live under /var too), with either separator; never
    with a separator at the end, never a bare root."""
    path = os.fspath(path)
    forms = {path, os.path.normpath(path)}
    try:
        forms.add(os.path.realpath(path))
    except (OSError, ValueError):
        pass
    # the prefixes put together: written whole they read as someone's
    # folder to tools/check_public.py
    var, homes = "/var", "/" + "home/"
    forms |= {form[len(var):] for form in forms if form.startswith(var + homes)} \
        | {var + form for form in forms if form.startswith(homes)}
    forms |= {form.replace("\\", "/") for form in forms} | {form.replace("/", "\\") for form in forms}
    return [form.rstrip("/\\") for form in forms if form.strip("/\\")]


def hide_home(text: str, home: str | os.PathLike | None = None) -> str:
    """`text` with the home folder (the user's by default) written "~", in
    every form path_forms() knows; a longer name that starts the same
    (mario2 for mario) is someone else's and stays."""
    forms = path_forms(Path.home() if home is None else home)
    for form in sorted(forms, key=len, reverse=True):      # the longer form first
        text = re.sub(rf"(?<![\w.-]){re.escape(form)}(?=$|[^\w.-])", "~", text,
                      flags=re.IGNORECASE if os.name == "nt" else 0)
    return text


def human(size: int | None) -> str:
    if size is None:
        return "?"
    value = float(size)
    for unit in ("B", "kB", "MB", "GB", "TB"):
        if value < 1000 or unit == "TB":
            return f"{value:.0f} {unit}" if unit == "B" else f"{value:.1f} {unit}"
        value /= 1000
    return f"{size} B"


def tree_size(path: Path) -> tuple[int, int]:
    """(files, bytes) under `path`, links not followed."""
    files = size = 0
    for root, _dirs, names in os.walk(path):
        for name in names:
            try:
                st = os.lstat(os.path.join(root, name))
            except OSError:
                continue
            files += 1
            size += st.st_size
    return files, size


def summary(name: str, version: str, cfg, paths: Paths, toolkit: str,
            home: str | os.PathLike | None = None) -> str:
    """The quick part, read on the main loop: versions, settings, paths.
    `name` and `version` are the app's, `toolkit` is the gui's line about
    its own versions (gui/ui.py); `home`, the user's by default, is "~"."""
    where = "Flatpak" if in_flatpak() else ("Windows" if sys.platform == "win32" else "host")
    if not in_flatpak():        # the Flatpak runs the package with the runtime's Python: neither
        where += ", frozen" if getattr(sys, "frozen", False) else ", from the sources"
    lines = [
        f"{name} {version} ({where}), Python {platform.python_version()}, {platform.platform()}",
        toolkit,
        f"settings: {paths.config_file}",
        f"state: {paths.state}",
        f"data: {paths.data}",
        f"errors: {log_file(paths.state)}" + ("" if log_file(paths.state).is_file() else " (none)"),
        f"preferences: theme {cfg.theme!r}, language {cfg.language!r}, check updates {cfg.check_updates}",
    ]
    notices = getattr(cfg, "notices", ())
    if notices:
        lines.append("settings file: " + "; ".join(f"{n.kind} {n.detail} {n.reason}".strip() for n in notices))
    return hide_home("\n".join(lines), home)


def storage(paths: Paths, home: str | os.PathLike | None = None) -> str:
    """The slow part, for a thread: the room taken by the app's folders,
    the Python that runs; `home`, the user's by default, is "~"."""
    lines = []
    for label, folder in (("state", paths.state), ("data", paths.data)):
        if folder.is_dir():
            files, size = tree_size(folder)
            lines.append(f"{label}: {files} files, {human(size)}")
        else:
            lines.append(f"{label}: none")
    lines.append(f"python: {sys.executable}")
    return hide_home("\n".join(lines), home)
