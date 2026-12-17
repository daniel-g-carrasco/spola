"""Turn "run this pair in this mode" into a checked BisyncRequest.

This is the single place where the GUI and the CLI decide what rclone will
be asked to do, so every rule about when a run may start lives here:
  * a pair that was never aligned only accepts a RESYNC (first alignment);
  * the local root must still be the folder that was paired;
  * --max-delete is always derived from the pair's limit and the size of the
    last agreed listing.
"""

from __future__ import annotations

import hashlib
import os
import re
import shutil
import stat
import subprocess
import time
from dataclasses import dataclass, field
from pathlib import Path

from spola.core.filters import Filters
from spola.data import atomic, listings
from . import versions
from .config import Config, Pair
from .storage import Paths
from .preflight import (CaseRename, News, Problem, Refused, case_renames as find_case_renames, check_koofr_desktop,
                        check_root_identity, folder_moves, koofr_desktop_config, news as preflight_news,
                        refused_paths, successor)
from spola.i18n import _, translation_for
from .koofr_api import user_agent
from .log import complain, note
from .rclone import (DEFAULT_FILTERS, BisyncRequest, Mode, allowed_changes, conflict_suffix, default_excluded,
                     effective_max_delete, exclude_lines, no_window, remote_spec, reserved_exclude_lines,
                     windows_reserved_names_matter)


def conflict_words(language: str = "") -> tuple[str, str]:
    """The words in the names of conflict copies, in the desktop language or
    in the one chosen in the preferences."""
    if language:
        tr = translation_for(language).gettext
        return tr("conflict-local"), tr("conflict-koofr")
    # TRANSLATORS: goes into file names, e.g. report.conflict-local-2026-10-10-1.odt;
    # use letters and "-" only
    return _("conflict-local"), _("conflict-koofr")


class NotReady(Exception):
    def __init__(self, problems: list[Problem]):
        super().__init__("; ".join(p.message for p in problems))
        self.problems = problems


# A file written less than this long ago may still be being written (a
# transcription, a download, a log): copied now, the other side gets half of
# it, and the next run takes it for changed on both sides.
SETTLE_S = 30


class TooManyChanges(Exception):
    """More files changed here since the last run than may go up over
    Koofr's copies unasked: the run waits for a confirmation, with a preview."""

    def __init__(self, changed: int, total: int, examples: list[str]):
        super().__init__(f"{changed} of {total}")
        self.changed, self.total, self.examples = changed, total, examples


def changed_here(root: str, previous: list[listings.Entry]) -> list[str]:
    """The files of the last listing whose size or date differ here now:
    what the next run uploads over Koofr's copy of them."""
    changed = []
    for entry in previous:
        if entry.is_dir:
            continue
        try:
            st = os.stat(os.path.join(root, entry.path))
        except OSError:
            continue            # gone: a deletion, bisync's own check
        known = listings.modtime_ns(entry.modtime)
        if st.st_size != entry.size or (known is not None and abs(st.st_mtime_ns - known) > 1_000_000):
            changed.append(entry.path)
    return changed


class DamagedListings(Exception):
    """A listing of the last synced state cannot be read: a repair (the kept
    copy put back, or a new alignment), not an error to retry."""


def _load(workdir: Path, side: int):
    """listings.load, a damaged file said as such."""
    try:
        return listings.load(workdir, side)
    except ValueError as e:
        raise DamagedListings(str(e)) from e


class Busy(Exception):
    """Files already in sync are being written right now: the run waits for
    them. They are never left out of a run: bisync would then forget them,
    and at the next run take them for new on both sides, a conflict."""

    def __init__(self, paths: list[str]):
        super().__init__(", ".join(paths[:5]))
        self.paths = paths


@dataclass
class Job:
    pair: Pair
    request: BisyncRequest
    path1: str
    path2: str
    refused: list[Refused]
    busy: list[str] = field(default_factory=list)     # new files left out: still being written
    changed_count: int = 0         # preliminary size/date count, including for a preview


def being_written(root: str, previous: list[listings.Entry], now: float,
                  settle_s: float | None = None, skip=default_excluded) -> tuple[list[str], list[str]]:
    """(new, known): the files written less than settle_s (SETTLE_S) ago,
    those not in the last listing and those in it. Only the files new or
    changed since the listing are looked at closely: their own last write
    (a folder's listing can show an older one for a file open for writing)."""
    settle_s = SETTLE_S if settle_s is None else settle_s
    listed = {e.path: e for e in previous if not e.is_dir}
    new, known = [], []
    stack = [(root, "")]
    while stack:
        folder, prefix = stack.pop()
        try:
            items = list(os.scandir(folder))
        except OSError:
            continue
        for item in items:
            rel = prefix + item.name
            try:
                # links and NTFS junctions: rclone (--skip-links) never goes through them
                if item.is_symlink() or item.is_junction():
                    continue
                if item.is_dir():
                    if not skip(rel + "/"):
                        stack.append((item.path, rel + "/"))
                    continue
                if skip(rel):
                    continue
                st = item.stat()
            except OSError:
                continue
            entry = listed.get(rel)
            if entry is not None and st.st_size == entry.size:
                listed_ns = listings.modtime_ns(entry.modtime)
                if listed_ns is not None and abs(st.st_mtime_ns - listed_ns) <= 1_000_000:
                    continue            # as it was synced: not being written
            try:
                written = os.stat(item.path).st_mtime       # its own, up to date
            except OSError:
                continue
            if 0 <= now - written < settle_s:
                (known if entry is not None else new).append(rel)
    return sorted(new), sorted(known)


def ensure_filters(paths: Paths, pair: Pair) -> None:
    path = paths.filters_file(pair.id)
    if not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(DEFAULT_FILTERS, encoding="utf-8")


def read_filters(paths: Paths, pair: Pair) -> str:
    path = paths.filters_file(pair.id)
    return path.read_text(encoding="utf-8") if path.exists() else DEFAULT_FILTERS


_filters_read: dict[str, tuple[tuple, Filters]] = {}        # pair id -> (the file as it was, its rules)


def filters_stamp(paths: Paths, pair: Pair) -> tuple:
    """What tells one state of the pair's filter file from another."""
    try:
        st = paths.filters_file(pair.id).stat()
        return (st.st_mtime_ns, st.st_size)
    except OSError:
        return ()


def pair_filters(paths: Paths, pair: Pair) -> Filters:
    """The pair's exclusions as rclone reads them (core/filters.py): the
    file rclone is given, the default exclusions and what was added to them,
    by hand too. Read again when the file changes; a file that cannot be
    read counts as the default exclusions (rclone would not run with it)."""
    stamp = filters_stamp(paths, pair)
    known = _filters_read.get(pair.id)
    if known is None or known[0] != stamp:
        try:
            text = read_filters(paths, pair)
        except (OSError, UnicodeError) as e:
            complain(f"reading the exclusions of {pair.name}", e)
            text = DEFAULT_FILTERS
        known = _filters_read[pair.id] = (stamp, Filters(text))
    return known[1]


def excluded_for(paths: Paths, pair: Pair):
    """The one answer to "is this path left out of this pair's sync?":
    excluded(rel), with `rel` relative to the pair's folder (a folder may
    end with "/"; the system's separator is accepted). For the names Koofr
    refuses, the folder monitor, the files being written, the states of the
    file managers: none of them looks into what rclone leaves out."""
    def excluded(rel: str) -> bool:
        if os.sep != "/":
            rel = rel.replace(os.sep, "/")
        return pair_filters(paths, pair).excluded(rel)
    return excluded


def write_filters(paths: Paths, pair: Pair, text: str) -> bool:
    """Store the pair's exclusions; True if they changed (bisync then asks
    for a new first alignment, which the app shows as a repair preview).
    Whole or not at all: half a list of exclusions would let files in that
    the user keeps out. Raises OSError when it cannot be written."""
    if not text.endswith("\n"):
        text += "\n"
    if text == read_filters(paths, pair):
        return False
    # line ends as ensure_filters writes them (a text file: "\r\n" on Windows): bisync
    # compares the file's checksum, and a mere change of line ends would ask for a new
    # first alignment
    atomic.write_bytes(paths.filters_file(pair.id), text.replace("\n", os.linesep).encode("utf-8"))
    return True


def local_files(root: str, skip=default_excluded) -> set[str]:
    """Every file below root a run would sync (what `skip` leaves out is
    not: the pair's exclusions), as relative paths with "/"."""
    found = set()
    for dirpath, dirnames, filenames in os.walk(root):
        rel_dir = os.path.relpath(dirpath, root).replace("\\", "/")
        rel_dir = "" if rel_dir == "." else rel_dir + "/"
        # os.walk goes into an NTFS junction (it is no symlink to it); rclone
        # (--skip-links) does not
        dirnames[:] = [d for d in dirnames if not skip(f"{rel_dir}{d}/")
                       and not os.path.isjunction(os.path.join(dirpath, d))]
        found.update(f"{rel_dir}{f}" for f in filenames if not skip(f"{rel_dir}{f}"))
    return found


def dev_remote() -> str | None:
    """The developer aid, read here only: with SPOLA_DEV_REMOTE set to a
    local folder, it stands in for Koofr (remote_root), so every flow of the
    app can be tried without an account. Never set in the Flatpak."""
    return os.environ.get("SPOLA_DEV_REMOTE") or None


def remote_root(pair: Pair, dev_remote: str | None = None) -> str:
    """The pair's Koofr folder as rclone names it ('koofr:data/work'), or,
    with `dev_remote` (dev_remote()), the local folder standing in for it."""
    return os.path.join(dev_remote, pair.remote.lstrip("/")) if dev_remote else remote_spec(pair.remote)


def files_on_koofr(rclone: str, env: dict, paths: Paths, pair: Pair,
                   path2_override: str | None = None) -> set[str] | None:
    """Every file of the pair's Koofr folder (its filters applied), or None
    when Koofr could not be read."""
    root = path2_override or remote_root(pair)
    try:
        done = subprocess.run([rclone, "lsf", "-R", "--files-only", "--filter-from", str(paths.filters_file(pair.id)),
                               root, "--config", str(paths.rclone_config), "--color", "NEVER"],
                              env=env, capture_output=True, text=True, encoding="utf-8", timeout=600, **no_window())
    except (OSError, subprocess.TimeoutExpired):
        return None
    return set(done.stdout.splitlines()) if done.returncode == 0 else None


def koofr_folder_exists(rclone: str, env: dict, paths: Paths, pair: Pair,
                        path2_override: str | None = None) -> bool | None:
    """Is the pair's folder still on Koofr? None when Koofr could not be asked."""
    root = path2_override or remote_root(pair)
    try:
        done = subprocess.run([rclone, "lsjson", "--stat", root, "--config", str(paths.rclone_config),
                               "--color", "NEVER"], env=env, capture_output=True, text=True, encoding="utf-8",
                              timeout=120, **no_window())
    except (OSError, subprocess.TimeoutExpired):
        return None
    if done.returncode == 0:
        return True
    return False if "not found" in done.stderr else None


def make_koofr_folder(rclone: str, env: dict, paths: Paths, pair: Pair, path2_override: str | None = None) -> str:
    """The pair's folder made again on Koofr, empty: '' or what went wrong."""
    root = path2_override or remote_root(pair)
    try:
        done = subprocess.run([rclone, "mkdir", root, "--config", str(paths.rclone_config), "--color", "NEVER"],
                              env=env, capture_output=True, text=True, encoding="utf-8", timeout=120, **no_window())
    except (OSError, subprocess.TimeoutExpired) as e:
        return str(e)
    lines = [line for line in done.stderr.splitlines() if line.strip()]
    return "" if done.returncode == 0 else (lines[-1] if lines else str(done.returncode))


def _folded(files: set[str]) -> set[str]:
    # Windows and Koofr take names that differ in case alone for the same file
    return {f.casefold() for f in files}


def refused_names(paths, pair, known=None):
    if known is None:
        workdir = paths.workdir(pair.id)
        known = (_load(workdir, 1) or []) if listings.find(workdir, 1) else []
    return refused_paths(pair.local, pair.remote, frozenset(e.path for e in known), skip=excluded_for(paths, pair))


def prepare(cfg: Config, pair: Pair, paths: Paths, mode: Mode = Mode.SYNC,
            dry_run: bool = False, force: bool = False,
            path2_override: str | None = None, koofr_files=None, wait_for_writes: bool = False,
            now: float | None = None, max_delete: int | None = None, max_changes: int | None = None) -> Job:
    """`path2_override` replaces the Koofr side with another path (tests run
    bisync between two local folders); it is never set by the app.
    `koofr_files()` lists the Koofr folder's files, or None if it cannot:
    asked only after a first alignment of two empty folders.
    `wait_for_writes` (the automatic runs; never one the user asked for):
    new files still being written are left out of the run (Job.busy), and
    for ones already in sync the run raises Busy."""
    workdir = paths.workdir(pair.id)
    known = (_load(workdir, 1) or []) if listings.find(workdir, 1) else []
    problems = check_root_identity(pair, [e.path for e in known[:50]])
    # before every run, not only when the pair was added: Koofr Desktop may
    # have come back (an autostart entry it rewrote, a session that runs it)
    problems += check_koofr_desktop(pair.local, koofr_desktop_config())
    if problems:
        raise NotReady(problems)
    if mode is Mode.SYNC and not pair.initialized:
        raise NotReady([Problem("not-initialized", "the first alignment has not been confirmed yet", pair.local)])

    workdir.mkdir(parents=True, exist_ok=True)
    ensure_filters(paths, pair)
    # A missing subtree must be caught before a remote comparison (including
    # the special case of the first sync after aligning two empty folders).
    skip = excluded_for(paths, pair)
    refused = refused_names(paths, pair, known)
    if mode is Mode.SYNC and listings.find(workdir, 1) and listings.count(workdir) == 0:
        # bisync refuses a run from an empty listing ("Empty prior Path1
        # listing. Cannot sync to an empty directory"): two folders empty
        # but for what Spola leaves out stopped for a repair right after
        # their first alignment. With nothing known in sync there is nothing
        # to delete either: the run is a resync, which copies what each side
        # has to the other (the engine still takes it for a sync). Only if
        # no file is on both sides: a resync settles one by date, the older
        # copy lost and no preview asked; that stays a repair, with its preview.
        on_koofr = koofr_files() if koofr_files else None
        if on_koofr is not None and not (_folded(local_files(pair.local, skip))
                                         & _folded(on_koofr)):
            mode = Mode.RESYNC
    # One backup folder per run: a file replaced twice keeps both old copies.
    # rclone creates it only if something is actually backed up.
    backup = paths.backup_dir(pair.id) / time.strftime("%Y%m%d-%H%M%S")
    paths.rclone_config.parent.mkdir(parents=True, exist_ok=True)

    busy: list[str] = []
    if mode is Mode.SYNC and wait_for_writes:
        busy, known_busy = being_written(pair.local, known, time.time() if now is None else now,
                                         skip=skip)
        if known_busy:
            raise Busy(known_busy)
    changed_count = 0
    if mode is Mode.SYNC and known:
        # Keep the same count for a preview: identical files with changed
        # dates may need no transfer, but this check counts them all the same.
        changed = changed_here(pair.local, known)
        changed_count = len(changed)
        allowed = max_changes if max_changes is not None else allowed_changes(pair.max_delete_percent, len(known))
        if not dry_run and changed_count > allowed:
            raise TooManyChanges(changed_count, sum(1 for e in known if not e.is_dir), changed[:5])
    exclude_file = None
    # the files being written as the refused names: a control character (a
    # newline in a Linux name) becomes "?", or it would split the rule in two
    lines = exclude_lines(refused) + exclude_lines([Refused(path, False, "busy") for path in busy])
    if windows_reserved_names_matter():
        lines += reserved_exclude_lines()       # Windows 10's device names, on both sides
    if not lines:
        try:        # the list of an earlier run is nobody's now
            paths.exclude_file(pair.id).unlink()
        except OSError:
            pass
    if lines:
        exclude_file = paths.exclude_file(pair.id)
        exclude_file.parent.mkdir(parents=True, exist_ok=True)
        # whole or not at all: a torn file would be a wrong set of rules
        tmp = exclude_file.with_name(exclude_file.name + ".new")
        tmp.write_text(lines, encoding="utf-8", newline="\n")
        tmp.replace(exclude_file)

    path2 = path2_override or remote_root(pair)
    request = BisyncRequest(
        path1=pair.local,
        path2=path2,
        workdir=workdir,
        rclone_config=paths.rclone_config,
        filters_file=paths.filters_file(pair.id),
        backup_dir1=backup,
        max_delete=max_delete if max_delete is not None
        else effective_max_delete(pair.max_delete_percent, listings.count(workdir)),
        mode=mode,
        dry_run=dry_run,
        force=force,
        exclude_from=exclude_file,
        conflict_suffix=conflict_suffix(*conflict_words(cfg.conflict_language)),
        bwlimit=os.environ.get("SPOLA_DEV_BWLIMIT") or cfg.bwlimit,   # the env is a developer aid
        user_agent=user_agent(cfg.instance_id) if cfg.instance_id else None,
    )
    return Job(pair, request, pair.local.rstrip("/") + "/", path2, refused, busy, changed_count)


def listed_files(paths: Paths, pair: Pair) -> tuple[dict[str, int], dict[str, int]] | None:
    """The files of the last run's two listings, {path: size}, here and on
    Koofr (the state a preview starts from); None before a first alignment
    or when a listing cannot be read. A second or so on 40,000 files: off
    the main loop."""
    workdir = paths.workdir(pair.id)
    try:
        sides = [listings.load(workdir, side) for side in (1, 2)]
    except (OSError, ValueError):
        return None
    if any(side is None for side in sides):
        return None
    here, there = ({e.path: e.size for e in side if not e.is_dir} for side in sides)
    return here, there


def case_renames(paths: Paths, pair: Pair) -> list[CaseRename]:
    """The renames by case alone made here since the last run (see
    preflight.case_renames), from the two listings of that run."""
    workdir = paths.workdir(pair.id)
    try:
        before, koofr = listings.load(workdir, 1), listings.load(workdir, 2)
    except (OSError, ValueError):
        return []
    if not before or not koofr:
        return []
    return find_case_renames(pair.local, (e.path for e in before), (e.path for e in koofr))


def renames_here(paths: Paths, pair: Pair) -> tuple[list[CaseRename], News | None]:
    """What Spola does on Koofr itself before a run, on the server: the
    renames by case alone, then the whole folders renamed or moved here
    (preflight.folder_moves). With them, what this computer has and lacks
    since the last listing (None before a first alignment), for the public
    links the run would remove."""
    workdir = paths.workdir(pair.id)
    try:
        before, koofr = listings.load(workdir, 1), listings.load(workdir, 2)
    except (OSError, ValueError):
        return [], None
    if not before or not koofr:
        return [], None
    found = preflight_news(pair.local, before, excluded_for(paths, pair))
    found.koofr_hash = {e.path.casefold(): e.hash for e in koofr if not e.is_dir}
    on_koofr = [e.path for e in koofr]
    renames = find_case_renames(pair.local, (e.path for e in before), on_koofr)
    return renames + folder_moves(pair.local, found, on_koofr), found


@dataclass(frozen=True)
class LinkAtRisk:
    """A public link of Koofr to a file or folder that the next sync would
    remove there: Koofr removes the link with what it points to, and a new
    link has another address."""
    id: str
    path: str               # in the synced folder, as the last listing had it
    is_dir: bool
    opened: int             # how many times it was opened
    successor: str = ""     # the new folder its files seem to be in now ("" when none stands out)


class LinksAtRisk(Exception):
    """The run was not started: it would remove what public links point to."""
    def __init__(self, links: list[LinkAtRisk]):
        super().__init__(f"{len(links)} public links would stop working")
        self.links = links


def _md5(path: str) -> str:
    digest = hashlib.md5(usedforsecurity=False)
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            digest.update(block)
    return "md5:" + digest.hexdigest()


def links_at_risk(pair: Pair, found: News, links, planned=(), remote_md5=None) -> list[LinkAtRisk]:
    """Of the mount's public links (sharing.Link), the ones to something
    that was synced in this folder and is no longer here: the run would
    remove it on Koofr, and the link with it. Not the ones that follow:
    under a folder Spola moves on the server first (`planned`, for a
    preview: a real run has moved them already, and Koofr gives the link's
    new place), nor a file moved here, which rclone moves on the server
    (the same content as Koofr's copy: the link stays, tried 2026-11-13).
    The content is compared by Koofr's checksum: the listing's, or, where
    the listing has none (a file not synced again since a first alignment),
    the one `remote_md5(path on Koofr)` asks Koofr for."""
    root = pair.remote.rstrip("/").casefold() + "/"
    known = {path.casefold(): (path, False) for path in found.files}
    known.update({folder.casefold(): (folder, True) for folder in found.dirs})
    at_risk = []
    for link in links:
        low = link.path.casefold()
        entry = known.get(low[len(root):]) if low.startswith(root) else None
        if entry is None:
            continue            # elsewhere, or never synced here (new on Koofr, left out)
        rel, is_dir = entry
        if os.path.lexists(os.path.join(pair.local, rel)):
            continue
        if any(move.target and (rel == move.old or rel.startswith(move.old + "/")) for move in planned):
            continue
        if not is_dir:
            size, ns = found.files[rel]
            moved = found.new_files.get((size, ns // 1_000_000)) if ns is not None else None
            try:
                wanted = found.koofr_hash.get(rel.casefold(), "") if moved else ""
                if moved and not wanted.startswith("md5:") and remote_md5 is not None:
                    wanted = remote_md5(link.path) or ""
                if moved and wanted.startswith("md5:") and _md5(os.path.join(pair.local, moved)) == wanted:
                    continue
            except Exception as e:      # the checksum could not be had: the link counts as at risk
                complain(f"comparing {rel} with Koofr's copy", e)
        at_risk.append(LinkAtRisk(link.id, rel, is_dir, link.counter,
                                  successor(pair.local, found, rel) if is_dir else ""))
    return sorted(at_risk, key=lambda risk: risk.path)


def _join(root: str, rel: str) -> str:
    return root + rel if root.endswith((":", "/")) else f"{root}/{rel}"


def record_moves(paths: Paths, pair: Pair, moves: list[CaseRename]) -> int:
    """The folders just moved on Koofr (and here before), written in the two
    listings of the last synced state: bisync then finds nothing to do for
    what they hold. Without it the files count as gone from both sides, and
    a folder that is a tenth of the pair stops the run on the deletion
    check. Only for a move this run made and Koofr confirmed: a listing
    that names files Koofr does not have would read as deletions there. If
    the listings cannot be rewritten they stay as they are, and bisync
    asks."""
    if not moves:
        return 0
    workdir = paths.workdir(pair.id)
    first, second = listings.find(workdir, 1), listings.find(workdir, 2)
    if first is None or second is None:
        return 0
    try:
        return listings.rename(first, second, [(m.old, m.new) for m in moves], [(m.koofr, m.target) for m in moves])
    except (OSError, ValueError) as e:
        complain(f"writing the folders moved in the listings of {pair.name}", e)
        return 0


def rename_on_koofr(rclone: str, env: dict, cfg: Config, pair: Pair, paths: Paths, renames: list[CaseRename],
                    path2_override: str | None = None, moved: list | None = None) -> str:
    """The renames by case alone and the whole folders moved here, done on
    Koofr before the run, on the server (a folder at once, with the public
    links that point to it). Koofr is asked for the name it has first: a
    run stopped by a safety check after renaming leaves it done for the
    next. '' when done, else what went wrong. A folder that cannot be moved
    (something is where it goes, Koofr refuses) is left to bisync: the
    check on the public links comes after, and sees what was not moved."""
    root = path2_override or remote_root(pair)
    common = ["--config", str(paths.rclone_config), "--color", "NEVER"]
    if cfg.instance_id:
        common += ["--user-agent", user_agent(cfg.instance_id)]     # Spola's own change, for the feed

    def rclone_run(*args: str) -> subprocess.CompletedProcess:
        return subprocess.run([rclone, *args, *common], env=env, capture_output=True, text=True, timeout=600,
                              **no_window())

    for r in renames:
        parent, _sep, name = r.koofr.rpartition("/")
        target_name = r.new.rpartition("/")[2]
        try:
            listed = rclone_run("lsf", "--max-depth", "1", _join(root, parent) if parent else root)
            if listed.returncode != 0:
                continue        # the folder is gone: bisync will see what happened
            names = [line.rstrip("/") for line in listed.stdout.splitlines()]
            current = next((n for n in names if n.casefold() == name.casefold()), None)
            if current is None or (not r.target and current == target_name):
                continue        # gone, or renamed already
            source = f"{parent}/{current}" if parent else current
            target = r.target or (f"{parent}/{target_name}" if parent else target_name)
            if r.target:
                into, _sep, last = target.rpartition("/")
                there = rclone_run("lsf", "--max-depth", "1", _join(root, into) if into else root)
                if there.returncode == 0 and any(line.rstrip("/").casefold() == last.casefold()
                                                 for line in there.stdout.splitlines()):
                    continue    # something is there already: bisync will see what happened
            done = rclone_run("moveto", _join(root, source), _join(root, target))
        except (OSError, subprocess.TimeoutExpired) as e:
            return str(e)
        if done.returncode != 0 and r.target:
            continue            # left to bisync, and to the check on the links
        if r.target and moved is not None:
            moved.append(CaseRename(r.old, r.new, source, target))      # with the name Koofr had for it
        if done.returncode != 0:
            lines = [line for line in done.stderr.splitlines() if line.strip()]
            return _("Could not rename “{old}” to “{new}” on Koofr: {error}").format(
                old=source, new=target, error=lines[-1] if lines else done.returncode)
    return ""


@dataclass(frozen=True)
class ExpiredRun:
    pair_id: str
    name: str
    size: int
    fingerprint: str


@dataclass(frozen=True)
class Expiry:
    previous: int
    days: int
    runs: tuple[ExpiredRun, ...]

    @property
    def size(self):
        return sum(run.size for run in self.runs)


def _directory(st):
    # lstat also identifies Windows junctions, without following a second path lookup.
    return stat.S_ISDIR(st.st_mode) and not getattr(st, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT


def _plain_directory(path):
    try:
        return _directory(path.lstat())
    except FileNotFoundError:
        return False


def backup_pairs(paths):
    # Removed pairs keep their backups until the same retention expires.
    root = paths.backup_dir("")
    return sorted(p.name for p in root.iterdir() if _plain_directory(p)) if _plain_directory(root) else []


def _expired(paths, pair_id, days, now):
    root = paths.backup_dir(pair_id)
    if not _plain_directory(root.parent) or not _plain_directory(root):
        return
    for run in sorted(root.iterdir()):
        stamp = versions.run_time(run.name)
        if stamp is not None and now - stamp > days * 86400 and _plain_directory(run):
            yield run


def _describe_run(pair_id, run):
    """Fingerprint names and file identities, including directories. Never follow links."""
    digest = hashlib.sha256()
    size = 0

    def visit(path):
        nonlocal size
        st = path.lstat()
        entry = (path.relative_to(run).as_posix(), st.st_mode, st.st_dev, st.st_ino,
                 st.st_size, st.st_mtime_ns, st.st_ctime_ns)
        digest.update(repr(entry).encode("utf-8", "surrogatepass"))
        if _directory(st):
            for child in sorted(path.iterdir()):
                visit(child)
        else:
            size += st.st_size

    visit(run)
    return ExpiredRun(pair_id, run.name, size, digest.hexdigest())


def expiry(paths, previous, days, now=None):
    """A complete, ordered snapshot or an error. A failed scan never means zero."""
    now = time.time() if now is None else now
    return Expiry(previous, days, tuple(_describe_run(pid, run) for pid in backup_pairs(paths)
                                        for run in _expired(paths, pid, days, now)))


# rclone's fragment of a download cut short (a crash, a kill, the power
# gone): "<name>.<8 hex>.partial" next to the file, left out of every run
# by DEFAULT_EXCLUDES' "*.partial", and never removed by rclone itself
RCLONE_PARTIAL = re.compile(r"\.[0-9a-f]{8}\.partial$")
PARTIAL_MAX_AGE_S = 86400


def remove_stale_partials(pair: Pair, skip=default_excluded, now: float | None = None) -> int:
    """rclone's fragments under the pair's folder older than a day (one of a
    download in progress is younger), removed; returns how many. Only in the
    very folder paired (check_root_identity, as before a run: another drive
    mounted in its place, a folder recreated, is left alone), only that
    exact form of name, only plain files, only in the folders rclone writes
    to: not in the excluded ones (`skip`: the pair's exclusions,
    excluded_for), links or junctions. Each one removed is noted in the log.

    Removed, not kept aside like a replaced file: a fragment is half of a
    download rclone abandoned, not a version of anything, and among the
    versions it would be a broken file taking room for the whole retention."""
    if check_root_identity(pair):
        return 0                        # the run says why; nothing deleted meanwhile
    root = pair.local
    now = time.time() if now is None else now
    removed = 0
    for dirpath, dirnames, filenames in os.walk(root):
        rel_dir = os.path.relpath(dirpath, root).replace("\\", "/")
        rel_dir = "" if rel_dir == "." else rel_dir + "/"
        dirnames[:] = [d for d in dirnames
                       if not skip(f"{rel_dir}{d}/")
                       and not os.path.islink(os.path.join(dirpath, d))
                       and not os.path.isjunction(os.path.join(dirpath, d))]
        for name in filenames:
            if not RCLONE_PARTIAL.search(name):
                continue
            path = os.path.join(dirpath, name)
            try:
                st = os.lstat(path)
                if stat.S_ISREG(st.st_mode) and now - st.st_mtime > PARTIAL_MAX_AGE_S:
                    os.remove(path)
                    removed += 1
                    note(f"removed rclone's leftover of a download cut short in {pair.name}: {rel_dir}{name}")
            except OSError:
                pass
    return removed


def prune_backups(paths: Paths, pair_id: str, days: int, now: float | None = None, *, approved=None) -> int:
    """Periodic retention or only the reviewed groups, checked again just before removal."""
    root = paths.backup_dir(pair_id)
    now = time.time() if now is None else now
    removed = 0
    if not _plain_directory(root.parent) or not _plain_directory(root):
        return 0
    for run in _expired(paths, pair_id, days, now):
        if approved is not None and _describe_run(pair_id, run) not in approved:
            continue
        shutil.rmtree(run)
        removed += 1
    if approved is not None:
        return removed       # orphan manifests and interrupted writes are periodic maintenance
    # manifests whose run is gone (the retention above, or a run removed by
    # hand), and temporary files of a manifest write cut short
    for item in root.iterdir():
        name = item.name
        orphan = (name.endswith(versions.MANIFEST) and versions.run_time(name[:-len(versions.MANIFEST)]) is not None
                  and not (root / name[:-len(versions.MANIFEST)]).is_dir())
        if orphan or (name.startswith(".manifest-") and name.endswith(".tmp")):
            item.unlink(missing_ok=True)
    return removed


RUN_NAME = versions.RUN_NAME


# -- the listings kept after a successful run ----------------------------------

KEPT_LISTINGS = 3


def _listing_files(paths: Paths, pair_id: str) -> list[Path]:
    """The current listings and the filters' fingerprint: what a run needs
    to know the last synced state."""
    workdir = paths.workdir(pair_id)
    files = sorted(workdir.glob("*.lst")) if workdir.is_dir() else []
    filters = paths.filters_file(pair_id)
    md5 = filters.with_name(filters.name + ".md5")
    return files + ([md5] if md5.is_file() else [])


def keep_listings(paths: Paths, pair_id: str, now: float | None = None) -> Path | None:
    """After a successful run: a copy of the two listings (and the filters'
    fingerprint) in workdir/kept/<time>/, the last KEPT_LISTINGS kept. A
    listing lost or damaged later is put back from here (restore_listings)
    rather than replaced by a new alignment."""
    files = _listing_files(paths, pair_id)
    if sum(1 for f in files if f.suffix == ".lst") != 2:
        return None
    kept = paths.workdir(pair_id) / "kept"
    stamp = time.strftime(RUN_NAME, time.localtime(time.time() if now is None else now))
    folder = kept / stamp
    tmp = kept / (stamp + ".new")
    shutil.rmtree(tmp, ignore_errors=True)
    tmp.mkdir(parents=True)
    for f in files:
        shutil.copy2(f, tmp / f.name)
    if folder.exists():
        shutil.rmtree(folder)
    os.replace(tmp, folder)
    for old in sorted(d for d in kept.iterdir() if d.is_dir() and versions.run_time(d.name) is not None)[:-KEPT_LISTINGS]:
        shutil.rmtree(old, ignore_errors=True)
    return folder


def kept_listings(paths: Paths, pair_id: str) -> list[tuple[str, float]]:
    """(name, time) of the kept copies that hold both listings, newest first."""
    kept = paths.workdir(pair_id) / "kept"
    found = []
    if kept.is_dir():
        for d in kept.iterdir():
            stamp = versions.run_time(d.name)
            if stamp is not None and d.is_dir() and len(list(d.glob("*.lst"))) == 2:
                found.append((d.name, stamp))
    return sorted(found, key=lambda item: item[1], reverse=True)


def restore_listings(paths: Paths, pair_id: str, name: str) -> None:
    """The kept copy `name` made the current listings: what is in the
    workdir now (listings, their -old and -err leftovers, bisync's lock)
    goes aside into kept/replaced-<time>/ first."""
    if versions.run_time(name) is None:
        raise ValueError(f"not a kept copy: {name!r}")
    workdir = paths.workdir(pair_id)
    source = workdir / "kept" / name
    if len(list(source.glob("*.lst"))) != 2:
        raise FileNotFoundError(str(source))
    aside = workdir / "kept" / time.strftime("replaced-" + RUN_NAME)
    aside.mkdir(parents=True, exist_ok=True)
    for f in list(workdir.glob("*.lst*")) + list(workdir.glob("*.lck")):
        if f.is_file():
            os.replace(f, aside / f.name)
    for f in source.iterdir():
        if f.suffix == ".lst":
            shutil.copy2(f, workdir / f.name)
        elif f.name.endswith(".md5"):
            filters = paths.filters_file(pair_id)
            shutil.copy2(f, filters.with_name(filters.name + ".md5"))
