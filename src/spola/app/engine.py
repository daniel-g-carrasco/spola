"""The scheduler: decides when each pair runs, one run at a time, and keeps
the status that the window, the tray and (later) Nautilus show.

Rules, from docs/progetto.md (5.3, 5.4, appendix P):
  * runs are queued and executed one at a time for the whole account, and
    next to them one preview (a dry run, which only reads), never two runs
    on the same pair;
  * a preview is kept: its dialog can be closed and opened again at once,
    and a pair that waits for the user gets its preview prepared ahead;
  * a pair that was never aligned never runs on its own: the first alignment
    (and any repair) starts only after the user confirmed a dry-run preview;
  * local changes start a run 10 s after the last change, or at most 2 min
    after the first one; Koofr is checked every `poll_minutes`;
  * no new runs on a metered network or in power-saver mode (if enabled),
    nor while offline;
  * "too many deletes", "all files changed" and critical errors stop the
    pair until the user decides; transient errors retry with growing delays.
"""

from __future__ import annotations

import os
import re
import shutil
import threading
import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from gi.repository import Gio, GLib, GObject

from . import config as config_mod
from . import conflicts as conflicts_mod
from spola import WINDOWS
from spola.core import filetree
from spola.data import listings
from . import bisync_lock, jobs, koofr_api, plan_text, preflight, sharing
from . import trash as trash_mod
from . import verify
from . import versions as versions_mod
from .recent import Recent
from spola.core import activity as activity_mod
from . import account as account_mod
from .account import Credentials
from .config import Config, Pair
from spola.i18n import _, count, ngettext
from .log import complain
from .storage import Paths
from .rclone import (Event, Kind, Mode, Outcome, Result, bisync_args, confirmed_max_changes,
                     denial_message, plain_reason,
                     confirmed_max_delete, summarize as rclone_summarize, describe,
                     find_rclone, fold_case_renames, koofr_env, relative_path)
from spola.core.states import PathStates
from .runner import BisyncRun, PairBusy
from .watcher import TreeWatcher
from .pair_status import Status
from .trash_service import TrashRead, TrashService
from .conflict_service import ConflictService

DEBOUNCE_S = 10
MAX_WAIT_S = 120
# Automatic runs wait for files already in sync that are being written, at
# most this long: a file written without end (a log) is synced all the same
BUSY_WAIT_MAX_S = 300
RETRY_DELAYS_MIN = (1, 5, 15, 30, 60)
# after a refusal of Koofr's ("too many requests"): a minute later is the
# same refusal, and one more request counted against the limit
BUSY_DELAYS_MIN = (5, 15, 30, 60)
GENTLE_HOURS = 2        # how long the runs stay slow after a refusal; each new refusal starts the count again
RESUME_GAP_S = 90       # wall clock ahead of the monotonic clock: the machine slept
ACTIVITY_INTERVAL_S = 60
PREVIEW_TTL_S = 30 * 60         # a ready preview opens at once for this long (with its age shown)
PREVIEW_AHEAD_DELAY_S = 60      # quiet time before preparing the preview of a pair that waits for the user
EVENT_SLICE_S = 0.008           # the main loop handles rclone's lines in slices this long, then draws
LOW_SPACE_FRACTION = 0.10       # below this share free on Koofr, the window says so
SPACE_REFRESH_S = 3600          # the space on Koofr is read again at most this often on its own


def conflict_name_pattern() -> re.Pattern:
    """Conflict copies, as named in any of Spola's languages (the desktop
    language may have changed since they were made) and as named by the first
    versions (name.conflict1.ext)."""
    words = conflicts_mod.every_translation("conflict-local") | conflicts_mod.every_translation("conflict-koofr")
    alternatives = "|".join(re.escape(w) for w in sorted(words))
    return re.compile(rf"\.(?:conflict\d+|(?:{alternatives})-\d{{4}}-\d{{2}}-\d{{2}}-\d+)(?:\.[^/.]*)?$")


def slept(wall_elapsed: float, monotonic_elapsed: float) -> bool:
    """The monotonic clock stops while the machine is suspended, the wall
    clock does not: a gap between the two means we just woke up. Works in the
    sandbox and under any desktop, unlike logind's PrepareForSleep."""
    return wall_elapsed - monotonic_elapsed > RESUME_GAP_S


def space_of(rclone: str, paths: Paths, creds: Credentials | None,
             dev_remote: str | None) -> account_mod.Quota | None:
    """The space on Koofr (the disk of the developer's local "Koofr"); None
    if it cannot be known now. One `rclone about`: cheap, read-only."""
    try:
        if dev_remote:
            usage = shutil.disk_usage(dev_remote)
            return account_mod.Quota(usage.total, usage.used, usage.free)
        if creds is None:
            return None
        quota = account_mod.check(rclone, paths, creds)
        return quota if quota.total else None
    except Exception:  # only a summary or a warning: nothing waits for it
        return None


def free_space(rclone: str, paths: Paths, creds: Credentials | None, dev_remote: str | None) -> int | None:
    """Free space on Koofr, for a preview's summary."""
    space = space_of(rclone, paths, creds, dev_remote)
    return space.free if space is not None else None


MIN_FREE_LOCAL = 200 * 2**20    # on the folder's disk, beyond what comes down: below it, no run
MIN_FREE_STATE = 50 * 2**20     # on the disk of the listings, which bisync writes at the end of every run


def local_space_problem(local: str, state: Path, downloads: int = 0) -> str:
    """Why a run must not start, in the user's words, or "": the folder's
    disk would not hold what the preview says comes down from Koofr (with a
    margin), or is nearly full anyway, or the disk of Spola's own listings
    is (a run that cannot write them ends in a repair). rclone would stop
    halfway with "no space left on device"; better not to start."""
    try:
        here = shutil.disk_usage(local).free
        where = state if state.is_dir() else state.parent
        own = shutil.disk_usage(where).free if where.is_dir() else None
    except OSError:
        return ""
    if downloads and here < downloads + MIN_FREE_LOCAL:
        return _("Not enough space on this computer: the sync would download {need}, and {free} is free").format(
            need=GLib.format_size(downloads), free=GLib.format_size(here))
    if here < MIN_FREE_LOCAL:
        return _("The disk of this folder is nearly full ({free} free): free some space, and the sync goes on").format(
            free=GLib.format_size(here))
    if own is not None and own < MIN_FREE_STATE:
        return _("The disk holding Spola's own files is nearly full ({free} free): free some space, "
                 "and the sync goes on").format(free=GLib.format_size(own))
    return ""


@dataclass
class Preview:
    """A dry run of a pair, kept: the dialog that asked for it can be closed
    while it runs and opened again at once when it is done. `reason` is
    "preview" when the user asked for it, "ahead" when Spola prepared it for
    a pair waiting for the user."""
    mode: Mode
    force: bool
    reason: str
    task: Task | None = None
    outcome: Outcome | None = None
    error: str = ""
    stats: dict | None = None
    free_bytes: int | None = None       # free space on Koofr, when known
    # the files of the last listings, {path: size}, here and on Koofr: what
    # share of a folder a change touches (None before a first alignment)
    bases: tuple[dict[str, int], dict[str, int]] | None = None
    # the files each folder holds in them, at any depth (filetree.folder_counts):
    # counted once, in the preparing thread, for every list of the preview
    base_counts: tuple | None = None
    counts: tuple[int, int] | None = None       # entries of those listings, each side
    changed_count: int = 0         # preliminary size/date check when this preview was prepared
    links_at_risk: tuple = ()      # jobs.LinkAtRisk: the public links this run would remove on Koofr
    finished: float = 0.0               # time.time()
    stale: bool = False                 # something changed since it started
    seen: bool = False                  # its answer reached a dialog
    listeners: list = field(default_factory=list)   # callback(outcome, error), called once

    @property
    def running(self) -> bool:
        return self.outcome is None and not self.error

    def fresh(self, now: float | None = None) -> bool:
        return (self.outcome is not None and not self.stale
                and (time.time() if now is None else now) - self.finished < PREVIEW_TTL_S)


@dataclass
class Task:
    pair_id: str
    mode: Mode = Mode.SYNC
    dry_run: bool = False
    force: bool = False
    reason: str = ""
    callback: Callable[[Outcome | None, str], None] | None = None   # (outcome, error)
    cancelled: bool = False         # Stop while the run was still being prepared
    case_renames: list = field(default_factory=list)    # preflight.CaseRename, done on Koofr first
    bases: tuple | None = None          # a preview's Preview.bases, read in the preparing thread
    base_counts: tuple | None = None    # a preview's Preview.base_counts, likewise
    counts: tuple | None = None         # a preview's Preview.counts, likewise
    max_delete: int | None = None       # a confirmed run: what its preview showed, not the pair's limit
    max_changes: int | None = None      # likewise for the files changed here at once
    links_at_risk: list = field(default_factory=list)   # jobs.LinkAtRisk: public links the run would remove
    links_ok: frozenset = frozenset()   # a confirmed run: the links its preview said would stop working
    asked: bool = False                 # Sync Now was pressed for it, also once it was on its way: its end is said
    login_serial: int = 0               # a late 401 cannot reject a replacement password


def access_message(paths: tuple[str, ...]) -> str:
    return ngettext("Access denied to {n} folder", "Access denied to {n} folders", len(paths)).format(n=count(len(paths)))


def lost_link_message(risk) -> str:
    """After a confirmed run removed what a public link pointed to."""
    if risk.successor:
        return _("The public link to “{old}” no longer works. Share “{new}” again to make a new one: "
                 "its address will be different.").format(old=risk.path, new=risk.successor)
    return _("The public link to “{old}” no longer works: Koofr removed it with what it pointed to.").format(
        old=risk.path)


def safety_message(outcome: Outcome) -> str:
    """Why a run stopped for a confirmation, in the user's words: bisync's
    own line names Path1, Path2 and --force, and is not translated."""
    if outcome.safety == "deletes" and outcome.excess:
        side, (n, total) = next(iter(outcome.excess.items()))
        if side == "Path1":
            return _("{n} of {total} files are gone from this computer at once").format(n=count(n), total=count(total))
        return _("{n} of {total} files are gone from Koofr at once").format(n=count(n), total=count(total))
    if outcome.safety == "all-changed":
        return _("Every file of one side changed at once")
    return outcome.message


@dataclass
class PairRuntime:
    status: Status = Status.NEEDS_SETUP
    message: str = ""
    last_sync: float | None = None
    stats: dict | None = None
    transferring: list[dict] = field(default_factory=list)
    run: BisyncRun | None = None
    task: Task | None = None
    last_outcome: Outcome | None = None
    conflicts: list[str] = field(default_factory=list)
    refused: list = field(default_factory=list)     # preflight.Refused of the last run
    retries: int = 0
    retry_source: int = 0
    unreadable_dirs: tuple[str, ...] = ()
    debounce_source: int = 0
    first_change: float = 0.0
    changed_during_run: set[str] = field(default_factory=set)
    pending_refused: list = field(default_factory=list)
    before_run: tuple = (None, "")          # (status, message) before a run that may not start
    preview: Preview | None = None
    ahead_source: int = 0                   # timer before preparing the preview ahead
    restoring: bool = False                 # files coming back from Koofr's trash: no run meanwhile
    restore_cancel: threading.Event | None = None
    copying_back: bool = False              # a kept copy being put back (restore_version): no run meanwhile
    # a side with nothing left, which bisync will not sync from: "koofr-gone"
    # (the folder is not on Koofr any more), "koofr-empty", "here-empty"
    gone: str = ""
    safety: str = ""        # which check stopped the run waiting for a confirmation (Outcome.safety)
    safety_changed: int = 0     # "changes": how many files the check counted (jobs.TooManyChanges)
    lost_links: list = field(default_factory=list)      # jobs.LinkAtRisk of the last confirmed run: to share again
    rerun_requested: bool = False   # a run asked for while one ran: again afterwards
    last_failure: str = ""          # a run that could not start, until one does
    filters_changed: bool = False   # the exclusions changed during a run: a repair afterwards
    tried_listings: set = field(default_factory=set)    # kept copies a repair went back to, this session
    detail: str = ""                # the whole error behind `message`, when that is a plain line of it
    gentle_until: float = 0.0       # monotonic: Koofr refused requests, runs go slowly until then
    listing_serial: int = 0         # readings of the last listing asked for: only the latest applies
    backup_run: str = ""            # the run folder of the real run in progress (versions.py)
    ran_resync: bool = False        # the run in progress is a resync (also one a sync turned into)
    states: PathStates = field(default_factory=PathStates)     # .excluded: the pair's own filters (Engine._runtime)
    run_roots: tuple = ("", "")             # (path1, path2) of the run in progress
    busy_since: float = 0.0                 # monotonic: since when runs wait for files being written
    busy_source: int = 0                    # the run again once they may have settled
    pending_busy: list = field(default_factory=list)    # new files the run in progress leaves out
    activity: activity_mod.RunActivity = field(default_factory=activity_mod.RunActivity)
    watcher: TreeWatcher | None = None
    watcher_filters: tuple = ()             # the filter file as it was when the monitor chose its folders

    @property
    def waiting_for_access(self) -> bool:
        return bool(self.retry_source and (self.unreadable_dirs or (self.last_outcome and self.last_outcome.remote_denial)))


class Engine(TrashService, ConflictService, GObject.Object):
    __gsignals__ = {
        "pair-changed": (GObject.SignalFlags.RUN_FIRST, None, (str,)),
        "pairs-changed": (GObject.SignalFlags.RUN_FIRST, None, ()),
        # account, global pause or network conditions changed: the overall
        # status may change even when there is no pair to report it
        "status-changed": (GObject.SignalFlags.RUN_FIRST, None, ()),
        # (pair id, reason of the run): a real run (not a preview) ended;
        # its outcome is in the pair's runtime
        "run-finished": (GObject.SignalFlags.RUN_FIRST, None, (str, str)),
        # (pair id, list of relative paths) whose file manager state changed
        "paths-changed": (GObject.SignalFlags.RUN_FIRST, None, (str, object)),
        # (pair id): a run ended, every state below the root may have changed
        "root-changed": (GObject.SignalFlags.RUN_FIRST, None, (str,)),
        # (pair id): the copies kept for that pair (versions.py) were read again
        "versions-changed": (GObject.SignalFlags.RUN_FIRST, None, (str,)),
        # (pair id, relative path): a real run copied a file, which is now the
        # same on both sides
        "path-copied": (GObject.SignalFlags.RUN_FIRST, None, (str, str)),
        # (pair id, kind, message): something the user should know about
        "attention": (GObject.SignalFlags.RUN_FIRST, None, (str, str, str)),
    }

    def __init__(self, paths: Paths, cfg: Config):
        super().__init__()
        self.paths = paths
        self.cfg = cfg
        self.creds: Credentials | None = None
        self.login_serial = 0
        self.login_required = False
        self._checking_login = False
        self.rclone = find_rclone()
        # Developer aid: the "Koofr" side becomes a local folder, so every flow
        # of the app can be tried without an account. Never set in the Flatpak.
        self.dev_remote = jobs.dev_remote()
        # the folder monitors (TreeWatcher): off for the command line, which
        # runs what it was asked for and ends
        self.watch_folders = True
        self._conflict_name = conflict_name_pattern()
        # where the version not kept goes when a conflict is resolved: None
        # keeps it among the copies of the folder (versions.py), with its
        # reason, until the retention; tests put a function of their own
        self.trash: Callable[[str], None] | None = None
        self.versions: dict[str, versions_mod.Index] = {}     # the kept copies, read in a thread
        # Koofr's trash, for restore_from_trash (tests give their own)
        self.koofr_trash = lambda creds: trash_mod.KoofrTrash(creds.user, creds.password)
        # every public link of the account's mount (sharing.Link); None with the
        # developer's local folder as Koofr, which has no links
        self.koofr_links = None if self.dev_remote else (
            lambda creds, mount_id: sharing.Client(creds.user, creds.password, mount_id).all_links())
        # Koofr's checksum of one file ("md5:..."), for a file with a link that seems moved here
        self.koofr_md5 = None if self.dev_remote else (
            lambda creds, mount_id, path: sharing.Client(creds.user, creds.password, mount_id).file_md5(path))
        self.trash_read = TrashRead()
        # Koofr's activity feed as a doorbell: None = not tried yet
        self.feed_ok: bool | None = None
        self.feed_enabled = self.dev_remote is None
        self._activity_since = int(time.time() * 1000)
        self._activity_seen: set[str] = set()
        self._activity_busy = False
        self.save_error = ""
        self.runtime: dict[str, PairRuntime] = {}
        for pair in cfg.pairs:
            self._runtime(pair)
        self.recent = Recent(paths.state / "recent.json")
        self.queue: list[Task] = []
        self.active: Task | None = None         # the real run, being prepared or running
        self.previewing: Task | None = None     # the preview next to it
        # rclone's lines, from the reader threads to the main loop: handed
        # over in slices, so that a run with 150,000 files never freezes the window
        self._events: deque = deque()
        self._events_lock = threading.Lock()
        self._events_scheduled = False
        # the space on Koofr, read now and then (see refresh_space)
        self.space: account_mod.Quota | None = None
        self._space_read = 0.0
        self._space_busy = False
        self._poll_source = 0
        self._periodic_sources: list[int] = []
        self._shutdown_cb: Callable[[], None] | None = None
        self._closing = False
        self._removed_preparing: dict[str, Pair] = {}     # removed while a run of theirs was prepared
        self.inhibit: Callable[[str], int] = lambda reason: 0
        self.uninhibit: Callable[[int], None] = lambda cookie: None
        self._inhibit_cookie = 0
        self._rerun_after_wake = ""            # the pair whose run a sleep interrupted
        self.network = Gio.NetworkMonitor.get_default()
        self.power = Gio.PowerProfileMonitor.dup_default()
        self.network.connect("notify::network-available", self._on_conditions)
        self.network.connect("notify::network-metered", self._on_conditions)
        if self.power is not None:
            self.power.connect("notify::power-saver-enabled", self._on_conditions)
        # Windows: GLib knows whether there is a network, not what it costs,
        # and has no power profile; Windows itself tells
        self.windows_conditions = None
        if WINDOWS:
            from .winconditions import Conditions
            self.windows_conditions = Conditions(self._on_conditions)

    # -- lifecycle -------------------------------------------------------------

    def start(self) -> None:
        for pair in self.cfg.pairs:
            self._setup_pair(pair)
        self._reschedule_poll()
        GLib.timeout_add_seconds(3, self._initial_runs)
        self._clock = (time.time(), time.monotonic())
        self._periodic_sources.extend((
            GLib.timeout_add_seconds(60, self._check_clock),
            GLib.timeout_add_seconds(ACTIVITY_INTERVAL_S, self._poll_activity),
            GLib.timeout_add_seconds(24 * 3600, lambda: self.prune_now() or True),
        ))
        # in a thread: an rmtree of gigabytes would freeze the window
        GLib.timeout_add_seconds(60, lambda: (not self._closing and self.prune_now()) or False)

    def before_sleep(self) -> None:
        """The machine is about to sleep regardless of the lock (a privileged
        or a critical-battery suspend): the real run stops gracefully, so
        that bisync saves its state, and goes again after the wake."""
        task = self.active
        if task is not None and not task.dry_run:
            self._rerun_after_wake = task.pair_id
            self.stop(task.pair_id)
        self._cancel_previews_ahead()

    def after_sleep(self) -> None:
        pair_id, self._rerun_after_wake = self._rerun_after_wake, ""
        if pair_id:
            self.request_sync(pair_id, "resume")
        self.sync_all("resume")
        self._on_conditions()

    def _check_clock(self) -> bool:
        wall, mono = time.time(), time.monotonic()
        if slept(wall - self._clock[0], mono - self._clock[1]):
            self.sync_all("resume")
            self._on_conditions()
        self._clock = (wall, mono)
        return True

    def _initial_runs(self) -> bool:
        for pair in self.cfg.pairs:
            rt = self.runtime.get(pair.id)
            # signing in has already started (or queued) a run for it
            if rt and (rt.run or rt.last_sync or any(t.pair_id == pair.id for t in self.queue)):
                continue
            self.request_sync(pair.id, "startup")
        return False

    def network_available(self) -> bool:
        """Windows: as the system says (winconditions.py: GLib's monitor
        there can stay at "no network" after a change of network)."""
        if self.windows_conditions is not None and self.windows_conditions.connected is not None:
            return self.windows_conditions.connected
        return self.network.get_network_available()

    def network_metered(self) -> bool:
        if self.windows_conditions is not None:
            return self.windows_conditions.metered
        return self.network.get_network_metered()

    def power_saver(self) -> bool:
        if self.windows_conditions is not None:
            return self.windows_conditions.power_saver
        return self.power is not None and self.power.get_power_saver_enabled()

    def shutdown(self, done: Callable[[], None], hurry: bool = False) -> None:
        """Stop gracefully: no new runs, SIGINT to the running one, then done().
        `hurry`: the session ends (SIGTERM). Then rclone is ended at once, and
        the lock it leaves is removed (runner), so that the next start goes
        on without waiting; bisync's --recover is made for a run cut short.
        Its graceful stop does not fit: some 30 s with a transfer under way,
        where systemd SIGKILLs a Flatpak app 5 s after the SIGTERM (gnome-
        session's app-flatpak-.scope) and the compositor quits 0.2 s after it,
        GTK ending the process with it (06/12/2026); and it removes the
        partial files of the transfers still writing them, which may end the
        run in a critical error that wants a repair (rclone 1.75.2)."""
        self._closing = True            # a run still being prepared will not start
        for source in self._periodic_sources:
            GLib.source_remove(source)
        self._periodic_sources.clear()
        if self._poll_source:
            GLib.source_remove(self._poll_source)
            self._poll_source = 0
        self._stop_trash_read(self.trash_read)
        self.trash_read.listeners.clear()
        if self.windows_conditions is not None:
            self.windows_conditions.stop()
        self.queue.clear()
        for rt in self.runtime.values():
            self._cancel_pair_timers(rt)
            if rt.watcher:
                rt.watcher.stop()
        runs = self._current_runs()
        if not runs and self.active is None and self.previewing is None:
            done()
            return
        self._shutdown_cb = done        # called when both lanes are free (a prepare ends too)
        if hurry:
            self._kill_stuck()
            return
        for run in runs:
            run.stop()
        # bisync needs up to 30 s for transfers plus 60 s to save its state;
        # after that a second SIGINT stops it at once (--recover handles it),
        # and one stuck in a system call is killed half a minute later.
        GLib.timeout_add_seconds(95, self._force_stop)
        GLib.timeout_add_seconds(125, self._kill_stuck)

    def _force_stop(self) -> bool:
        for run in self._current_runs():
            run.cancel()
        return False

    def _kill_stuck(self) -> bool:
        for run in self._current_runs():
            run.kill()
        return False

    def _current_runs(self) -> list[BisyncRun]:
        """The rclone processes running: the real run, the preview."""
        runs = []
        for task in (self.active, self.previewing):
            rt = self.runtime.get(task.pair_id) if task else None
            if rt and rt.run and rt.run.running:
                runs.append(rt.run)
        return runs

    def save_config(self) -> None:
        """A save that fails is said (the window, a notification), never
        swallowed: the pairs and settings would be lost at the next start."""
        try:
            config_mod.save(self.cfg, self.paths.config_file)
            self.save_error = ""
        except OSError as e:
            self.save_error = _("The settings could not be saved.")
            complain("saving the settings", OSError(e.errno, type(e).__name__))
            self.emit("attention", "", "settings", self.save_error)

    # -- pairs -----------------------------------------------------------------

    def _runtime(self, pair: Pair) -> PairRuntime:
        """The pair's runtime, made if it is not there: its states for the
        file managers leave out what the pair's own filters leave out."""
        rt = self.runtime.get(pair.id)
        if rt is None:
            rt = self.runtime[pair.id] = PairRuntime()
            if pair.needs_realign:
                rt.status, rt.message = Status.NEEDS_REPAIR, _("The exclusions changed")
            rt.states.excluded = jobs.excluded_for(self.paths, pair)
        return rt

    def _setup_pair(self, pair: Pair) -> None:
        rt = self._runtime(pair)
        rt.status = self._idle_status(pair, rt)
        self._refresh_listing(pair, rt)
        self.refresh_versions(pair.id)
        self._start_watcher(pair, rt)
        self._want_preview_ahead(pair, rt)

    def add_pair(self, local: str, remote: str, paused: bool = False) -> Pair:
        from .preflight import claim_root, root_identity
        dev, ino = root_identity(local)
        pair = Pair(Pair.new_id(), os.path.realpath(local), config_mod.normalize_remote(remote),
                    paused=paused, root_dev=dev, root_ino=ino)
        claim_root(pair)
        self.cfg.pairs.append(pair)
        self.save_config()
        self._setup_pair(pair)
        self.emit("pairs-changed")
        return pair

    def remove_pair(self, pair_id: str) -> None:
        """Forget the pair, and its state (not its backups). Files on both
        sides stay as they are."""
        pair = self.cfg.pair(pair_id)
        if pair is None:
            return
        self.cancel_preview(pair_id)
        rt = self.runtime.pop(pair_id, None)
        self.queue = [t for t in self.queue if t.pair_id != pair_id]
        run = None
        if rt:
            if rt.watcher:
                rt.watcher.stop()
            if rt.run and rt.run.running:
                run = rt.run
                run.stop()
            self._cancel_pair_timers(rt)
        self.cfg.pairs.remove(pair)
        self.save_config()
        from .preflight import release_root
        release_root(pair)
        self.recent.forget_pair(pair_id)
        if rt and rt.task is not None and run is None:
            # still being prepared: it will not start nor rename on Koofr, and
            # what the preparation writes (state, marker) goes once it is over
            rt.task.cancelled = True
            self._removed_preparing[pair_id] = pair
        elif run is None:
            self.paths.forget(pair_id)
        else:       # once rclone is done with it: what it still writes would come back
            threading.Thread(target=lambda: (run.wait(300), self.paths.forget(pair_id)),
                             name="forget-state", daemon=True).start()
        self.emit("pairs-changed")

    def set_paused(self, pair_id: str, paused: bool) -> None:
        pair = self.cfg.pair(pair_id)
        if pair is None or pair.paused == paused:
            return
        pair.paused = paused
        self.save_config()
        rt = self.runtime[pair_id]
        if paused:
            self._drop_queued(pair_id)
            if rt.watcher:
                rt.watcher.stop()
                rt.watcher = None
            if rt.run and rt.run.running and not (rt.task and rt.task.dry_run):
                rt.run.stop()
            elif rt.task is not None and rt.run is None and not rt.task.dry_run:
                rt.task.cancelled = True        # still being prepared: it will not start
            if rt.preview is not None and rt.preview.running and rt.preview.reason == "ahead":
                self.cancel_preview(pair_id)
            if rt.ahead_source:
                GLib.source_remove(rt.ahead_source)
                rt.ahead_source = 0
        else:
            self._start_watcher(pair, rt)
            self.request_sync(pair_id, "resume")
        self._set_status(pair, rt, self._idle_status(pair, rt) if not rt.run else rt.status)

    def _drop_queued(self, pair_id: str) -> None:
        """The pair's real runs out of the queue; a confirmation dropped
        leaves the pair waiting for it again, not "up to date"."""
        rt = self.runtime.get(pair_id)
        dropped = [t for t in self.queue if t.pair_id == pair_id and not t.dry_run]
        self.queue = [t for t in self.queue if t.pair_id != pair_id or t.dry_run]
        if rt is not None and any(t.reason == "confirmed" for t in dropped) \
                and rt.before_run[0] in (Status.NEEDS_REPAIR, Status.NEEDS_CONFIRMATION):
            rt.status, rt.message = rt.before_run

    def set_conflict_rule(self, pair_id: str, rule: str) -> None:
        """The folder's own rule for new conflicts ("" = the general one)."""
        pair = self.cfg.pair(pair_id)
        if pair is not None and pair.conflict_rule != rule:
            pair.conflict_rule = rule
            self.save_config()

    def set_paused_all(self, paused: bool) -> None:
        self.cfg.paused_all = paused
        self.save_config()
        if paused:
            for pair_id in list(self.runtime):
                self._drop_queued(pair_id)
            rt = self.runtime.get(self.active.pair_id) if self.active else None
            if rt and rt.run and rt.run.running:
                rt.run.stop()
            elif rt and rt.task is not None and rt.run is None and not rt.task.dry_run:
                rt.task.cancelled = True
            self._cancel_previews_ahead()
        else:
            self.sync_all("resume")
        for pair in self.cfg.pairs:
            rt = self.runtime[pair.id]
            if not rt.run:
                self._set_status(pair, rt, self._idle_status(pair, rt))
        self.emit("status-changed")

    def sign_out(self):
        self.set_paused_all(True)
        self.set_credentials(None)
        self.set_paused_all(False)

    def signed_in(self, creds, mount_id):
        if self.cfg.user != creds.user or mount_id:
            self.cfg.mount_id = mount_id
        self.cfg.user = creds.user
        self.save_config()
        if self.watch_folders:
            self.set_credentials(creds)
        else:
            self.creds = creds

    def set_credentials(self, creds: Credentials | None, *, rejected: bool = False) -> None:
        self.login_serial += 1
        self.login_required = rejected
        self._checking_login = False
        self.creds = creds
        for pair_id, rt in self.runtime.items():
            if rejected:
                # The keyring and saved listings stay intact. A queued
                # confirmation must not run under a different login.
                self._drop_queued(pair_id)
                self.cancel_preview(pair_id)
                rt.preview = None
            if rt.last_outcome and rt.last_outcome.remote_denial:
                self._cancel_retry(rt)
                rt.retries = 0
                rt.last_failure = ""
        # another account, or none: a reading still going is superseded (its
        # pages and its end unheard, its loop stopped), its listeners told once
        old = self.trash_read
        listeners, old.listeners = old.listeners, []
        old.cancelled.set()
        old.generation += 1
        self.trash_read = TrashRead(generation=old.generation)
        for listener in listeners:
            GLib.idle_add(lambda f=listener: f([], True, _("Sign in to Koofr first.")) and False)
        if creds:
            self.sync_all("login")
            self.refresh_space(min_age=0)
        else:
            self.space = None
        for pair in self.cfg.pairs:
            rt = self.runtime[pair.id]
            if not rt.run:
                self._set_status(pair, rt, self._idle_status(pair, rt))
        self.emit("status-changed")

    def _check_login(self, serial: int) -> None:
        """A single request can get a 401. Confirm it independently with
        a read-only account query before asking for a new app password."""
        if (self._checking_login or self._closing or self.creds is None or self.dev_remote
                or serial != self.login_serial or not self.watch_folders):
            return
        self._checking_login = True
        creds = self.creds

        def work():
            rejected = False
            try:
                account_mod.check(self.rclone, self.paths, creds)
            except account_mod.CredentialsRejected:
                rejected = True
            except Exception:
                pass  # no answer or a different error is not proof of revocation
            GLib.idle_add(self._login_checked, serial, rejected)

        threading.Thread(target=work, name="koofr-login-check", daemon=True).start()

    def _login_checked(self, serial: int, rejected: bool) -> bool:
        if self._closing or serial != self.login_serial:
            return False
        self._checking_login = False
        if rejected:
            self.set_credentials(None, rejected=True)
            self.emit("attention", "", "login", account_mod.rejected_message())
        else:
            GLib.idle_add(self._next)
        return False

    # -- space on Koofr ------------------------------------------------------------

    def refresh_space(self, min_age: float = SPACE_REFRESH_S) -> None:
        """Read the space on Koofr again, in a thread, unless it was read less
        than `min_age` seconds ago: at sign-in, after a run that uploaded or
        deleted something, and once an hour."""
        if (self._space_busy or self.creds is None or self.rclone is None
                or (self._space_read and time.monotonic() - self._space_read < min_age)):
            return
        self._space_busy = True
        rclone, paths, creds, dev = self.rclone, self.paths, self.creds, self.dev_remote

        def work():
            space = space_of(rclone, paths, creds, dev)
            GLib.idle_add(lambda: self._space_read_done(space) and False)

        threading.Thread(target=work, name="koofr-space", daemon=True).start()

    def _space_read_done(self, space: account_mod.Quota | None) -> None:
        self._space_busy = False
        self._space_read = time.monotonic()
        if space is not None and space != self.space:
            self.space = space
            self.emit("status-changed")

    @property
    def low_space(self) -> bool:
        """Under LOW_SPACE_FRACTION of Koofr free: the window says so."""
        space = self.space
        return bool(space and space.total and space.free is not None
                    and space.free < space.total * LOW_SPACE_FRACTION)

    # -- status ----------------------------------------------------------------

    def blocked_reason(self) -> str:
        """Why no automatic run may start now, or ''."""
        if self.creds is None:
            return _("Not signed in to Koofr")
        if self.rclone is None:
            return _("rclone is missing")
        if self.cfg.paused_all:
            return _("Paused")
        if not self.network_available():
            return _("Offline")
        if self.cfg.pause_on_metered and self.network_metered():
            return _("Paused on a metered connection")
        if self.cfg.pause_on_power_saver and self.power_saver():
            return _("Paused in power saver mode")
        return ""

    def _idle_status(self, pair: Pair, rt: PairRuntime) -> Status:
        if rt.restoring:
            return Status.SYNCING           # its message says how the restore is going
        if pair.needs_realign and rt.run is None:
            return Status.NEEDS_REPAIR
        if rt.status in (Status.NEEDS_REPAIR, Status.NEEDS_CONFIRMATION) and rt.run is None:
            return rt.status
        if pair.paused or self.cfg.paused_all:
            # the user's own pause comes first: a pair put on hold before its
            # first alignment waits quietly, and asks for it once resumed
            return Status.PAUSED
        if self.confirmed_waiting(pair.id):
            return Status.PENDING           # what the user confirmed waits its turn
        if not pair.initialized:
            return Status.NEEDS_SETUP
        if self.blocked_reason():
            return Status.PAUSED
        if rt.waiting_for_access:
            return Status.ERROR
        if rt.status is Status.ERROR and (rt.retry_source or rt.last_failure):
            # tried again already, waiting for another folder's sync: not an error any more
            return Status.PENDING if self.waits_behind(pair.id) else Status.ERROR
        if rt.debounce_source:
            return Status.PENDING
        if rt.conflicts:
            return Status.CONFLICTS
        if rt.refused:
            return Status.SKIPPED
        return Status.OK

    def _set_status(self, pair: Pair, rt: PairRuntime, status: Status, message: str | None = None) -> None:
        rt.status = status
        if message is not None:
            rt.message = message
        elif status is Status.ERROR and rt.last_failure:
            rt.message = rt.last_failure
        elif status is Status.PAUSED:
            rt.message = _("Paused") if pair.paused else self.blocked_reason()
        elif status is Status.NEEDS_SETUP:
            rt.message = _("First alignment to confirm")
        elif status in (Status.OK, Status.CONFLICTS, Status.SKIPPED, Status.PENDING):
            rt.message = ""
        if (status in (Status.NEEDS_SETUP, Status.NEEDS_REPAIR, Status.NEEDS_CONFIRMATION)
                and not rt.ahead_source and not (rt.preview and (rt.preview.running or rt.preview.fresh()))):
            self._want_preview_ahead(pair, rt)
        self.emit("pair-changed", pair.id)

    def overall(self) -> Status:
        """The most serious status. A pair the user put on hold does not make
        the tray say "Paused" while the others sync: it counts only when
        every pair is paused."""
        pairs = [p for p in self.cfg.pairs if p.id in self.runtime]
        statuses = [self.runtime[p.id].status for p in pairs if not p.paused] \
            or [self.runtime[p.id].status for p in pairs]
        return min(statuses) if statuses else Status.OK

    # -- requests ----------------------------------------------------------------

    def sync_all(self, reason: str) -> str:
        """Every folder that may run. For Sync Now ("manual"): "" when at
        least one run follows, else why none does (with one folder its own
        reason, with several that none can)."""
        whys = [self.request_sync(pair.id, reason) for pair in self.cfg.pairs]
        if reason != "manual" or not all(whys):
            return ""
        if not whys:
            return _("There is no folder to sync yet.")
        return whys[0] if len(whys) == 1 else _("No folder can sync now: each one says why on its page.")

    def _queued(self, pair_id: str) -> bool:
        """A real run of the pair waits in the queue."""
        return any(t.pair_id == pair_id and not t.dry_run for t in self.queue)

    def waits_behind(self, pair_id: str) -> str:
        """The name of the folder whose sync is in progress while this pair's
        own run waits its turn behind it (one folder syncs at a time); ""
        when the pair is not waiting for another."""
        if self.active is None or self.active.pair_id == pair_id or not self._queued(pair_id):
            return ""
        other = self.cfg.pair(self.active.pair_id)
        return other.name if other is not None else ""

    def sync_now(self, pair_id: str) -> str:
        """Sync Now for one folder, with what there is to tell the user at
        once: why no run follows, or that the run waits for another folder's
        sync to end; "" when it starts now. What the run did is said when it
        ends ("run-finished" with the reason "manual")."""
        why = self.request_sync(pair_id, "manual")
        other = "" if why else self.waits_behind(pair_id)
        if other:
            pair = self.cfg.pair(pair_id)
            return _("“{name}” syncs as soon as “{other}” is done.").format(name=pair.name, other=other)
        return why

    def request_sync(self, pair_id: str, reason: str) -> str:
        """An automatic or "sync now" run, if the pair may run. Sync Now
        ("manual") is never left without an answer: "" when a run follows
        (its end is said with "run-finished" and the reason "manual", also
        when the run was on its way already), else why none does, in words
        for the user. An automatic request gets "" either way."""
        if self._closing:
            return ""
        asked = reason == "manual"
        if self.login_required:
            return _("Sign in to Koofr first.") if asked else ""
        pair = self.cfg.pair(pair_id)
        if pair is None:
            return ""
        if not pair.initialized:
            return _("“{name}” waits for its first alignment: confirm that first.").format(name=pair.name) if asked else ""
        if pair.paused:
            return _("“{name}” is paused: turn on Keep in Sync first.").format(name=pair.name) if asked else ""
        rt = self.runtime[pair_id]
        if pair.needs_realign or rt.status is Status.NEEDS_REPAIR:        # waiting for the user
            return _("“{name}” needs a repair first: see Review.").format(name=pair.name) if asked else ""
        if rt.status is Status.NEEDS_CONFIRMATION:
            return _("“{name}” waits for your confirmation first: see Review.").format(name=pair.name) if asked else ""
        if not asked and (rt.waiting_for_access or (rt.retry_source and time.monotonic() < rt.gentle_until)):
            return ""  # local changes and polls must not defeat the backoff
        if self.confirmed_waiting(pair_id):
            # the run the user confirmed does it, and goes even on a metered network
            return _("“{name}” syncs as soon as the sync in progress ends.").format(name=pair.name) if asked else ""
        if self.blocked_reason() and not asked:
            if rt.run is None:
                self._set_status(pair, rt, Status.PAUSED)
            return ""
        if rt.debounce_source:
            GLib.source_remove(rt.debounce_source)
            rt.debounce_source = 0
        self._enqueue(Task(pair_id, Mode.SYNC, reason=reason, asked=asked))
        return ""

    def preview(self, pair_id: str, mode: Mode, force: bool,
                callback: Callable[[Outcome | None, str], None] | None = None,
                reason: str = "preview", refresh: bool = False) -> Preview | None:
        """A dry run for a confirmation dialog, next to the real runs: the one
        running or ready for the same question is reused (unless `refresh`).
        `callback(outcome, error)` is called once, when it is done."""
        pair, rt = self.cfg.pair(pair_id), self.runtime.get(pair_id)
        if pair is None or rt is None:
            if callback:
                GLib.idle_add(lambda: callback(None, _("This folder is no longer synced.")) and False)
            return None
        kept = rt.preview
        if kept is not None and (kept.mode, kept.force) == (mode, force) and not refresh:
            if kept.running:
                if callback:
                    kept.listeners.append(callback)
                if reason == "preview":
                    kept.reason = "preview"         # the user is waiting for it now
                return kept
            if kept.fresh():
                if callback:
                    kept.seen = True
                    GLib.idle_add(lambda: callback(kept.outcome, kept.error) and False)
                return kept
        if kept is not None and kept.running:
            self.cancel_preview(pair_id)            # another question: that answer is not wanted now
        preview = rt.preview = Preview(mode, force, reason, listeners=[callback] if callback else [])
        task = preview.task = Task(pair_id, mode, dry_run=True, force=force, reason=reason)
        task.callback = lambda outcome, error: self._preview_finished(pair_id, task, outcome, error)
        if rt.ahead_source:
            GLib.source_remove(rt.ahead_source)
            rt.ahead_source = 0
        self._enqueue(task, front=True)
        self.emit("pair-changed", pair_id)
        return preview

    def kept_listings(self, pair_id: str) -> list[tuple[str, float]]:
        """The copies of the last synced state a repair could go back to
        (jobs.kept_listings), those not tried yet since the start."""
        pair, rt = self.cfg.pair(pair_id), self.runtime.get(pair_id)
        if not pair or not rt or pair.needs_realign or rt.unreadable_dirs:
            return []
        return [item for item in jobs.kept_listings(self.paths, pair_id) if item[0] not in rt.tried_listings]

    def restore_listings(self, pair_id: str, name: str) -> bool:
        """A repair the other way: the last synced state put back from its
        kept copy, and a normal sync from there (the changes since are
        synced as usual, with the same safety checks). False if it could
        not be put back."""
        pair, rt = self.cfg.pair(pair_id), self.runtime.get(pair_id)
        if pair is None or rt is None or rt.run is not None or rt.task is not None:
            return False
        if name not in dict(self.kept_listings(pair_id)):
            return False
        try:
            jobs.restore_listings(self.paths, pair_id, name)
        except (OSError, ValueError) as e:
            complain("putting the kept listings back", e)
            return False
        rt.tried_listings.add(name)
        rt.gone, rt.preview = "", None
        self._set_status(pair, rt, Status.PENDING, _("Syncing from the state known at {time}").format(
            time=time.strftime("%H:%M", time.localtime(versions_mod.run_time(name) or 0))))
        self.request_sync(pair_id, "manual")
        return True

    def verify(self, pair_id: str, callback: Callable[[Outcome | None, str], None] | None = None,
               reason: str = "verify") -> Preview | None:
        """Both sides compared by size and checksum (verify.py), as a
        preview of its own kind: `callback(outcome, error)` once it is done,
        the outcome's plan holding what differs, `identical` the rest."""
        return self.preview(pair_id, Mode.CHECK, False, callback, reason=reason)

    def cancel_preview(self, pair_id: str) -> None:
        """Stop the pair's preview, queued, being prepared or running."""
        rt = self.runtime.get(pair_id)
        preview = rt.preview if rt else None
        if preview is None or not preview.running:
            return
        task, rt.preview = preview.task, None
        if any(t is task for t in self.queue):
            self.queue = [t for t in self.queue if t is not task]
        elif rt.task is task:
            if rt.run is not None and rt.run.running:
                rt.run.stop()
            else:
                task.cancelled = True           # being prepared: it will not start
        listeners, preview.listeners = preview.listeners, []
        for callback in listeners:
            callback(None, _("Stopped."))
        self.emit("pair-changed", pair_id)

    def forget_listener(self, pair_id: str, callback) -> None:
        """A dialog closed while its preview runs: the preview goes on, and
        tells the user when it is ready."""
        rt = self.runtime.get(pair_id)
        if rt and rt.preview and callback in rt.preview.listeners:
            rt.preview.listeners.remove(callback)
            self.emit("pair-changed", pair_id)      # the window says it goes on

    def invalidate_preview(self, pair_id: str) -> None:
        """Something changed: a kept preview no longer tells the truth."""
        rt = self.runtime.get(pair_id)
        if rt is None or rt.preview is None:
            return
        if rt.preview.running:
            rt.preview.stale = True
        else:
            rt.preview = None
            self.emit("pair-changed", pair_id)
        pair = self.cfg.pair(pair_id)
        if pair is not None:
            self._want_preview_ahead(pair, rt)

    def review_args(self, pair_id: str) -> tuple[Mode, bool] | None:
        """The preview a pair waiting for the user needs: its first alignment,
        a repair, or the confirmation of a run stopped by a safety check."""
        pair, rt = self.cfg.pair(pair_id), self.runtime.get(pair_id)
        if pair is None or rt is None:
            return None
        if not pair.initialized or pair.needs_realign or rt.status is Status.NEEDS_REPAIR:
            return Mode.RESYNC, False
        if rt.status is Status.NEEDS_CONFIRMATION:
            return Mode.SYNC, True
        return None

    def _preview_finished(self, pair_id: str, task: Task, outcome: Outcome | None, error: str) -> None:
        rt = self.runtime.get(pair_id)
        preview = rt.preview if rt else None
        if preview is None or preview.task is not task:
            return                  # cancelled, or replaced by another question
        if outcome is not None and outcome.result is Result.CANCELLED:
            outcome, error = None, error or _("Stopped.")
        if outcome is not None and outcome.unreadable_dirs:
            outcome.message = access_message(outcome.unreadable_dirs)
        if preview.mode is Mode.CHECK and outcome is not None and outcome.result is not Result.OK:
            # A completed check may have differences. A failed one cannot
            # conclude that the two sides match, even with an empty report.
            outcome, error = None, outcome.message or _("The verification failed")
        if outcome is None and not error:
            error = _("The preview failed")
        preview.outcome, preview.error, preview.finished = outcome, error, time.time()
        listeners, preview.listeners = preview.listeners, []
        preview.seen = bool(listeners)
        for callback in listeners:
            callback(outcome, error)
        pair = self.cfg.pair(pair_id)
        if outcome is None or (preview.mode is not Mode.CHECK and not outcome.complete):
            if outcome is None:
                rt.preview = None
            if not listeners and preview.reason == "verify" and not preview.stale:
                self.emit("attention", pair_id, "error", error)
            elif not listeners and preview.reason == "preview" and not preview.stale:
                self.emit("attention", pair_id, "preview-failed",
                          error or (outcome and plain_reason(outcome.message)) or _("The preview failed"))
        elif (preview.reason == "ahead" and preview.mode is Mode.RESYNC and not preview.force and pair is not None
              and not pair.initialized and outcome.plan.empty
              and not outcome.plan.refused and not preview.stale
              and not pair.paused and not self.cfg.paused_all and not self.blocked_reason()):
            # a first alignment with nothing to align (the two folders already
            # match): nothing for the user to decide, so it goes on its own
            self.confirm(pair_id, Mode.RESYNC, False)
        elif preview.mode is Mode.CHECK:
            plan = outcome.plan
            differences = len(plan.upload) + len(plan.download) + len(plan.conflicts) + len(plan.error_paths)
            if differences:
                self.emit("attention", pair_id, "verify",
                          ngettext("{n} difference between this computer and Koofr",
                                   "{n} differences between this computer and Koofr", differences)
                          .format(n=count(differences)))
            elif not listeners and preview.reason == "verify":
                # asked for, its dialog closed while it ran: the good news all the same
                self.emit("attention", pair_id, "verified",
                          ngettext("{n} file, the same on both sides", "{n} files, the same on both sides",
                                   outcome.identical).format(n=count(outcome.identical)))
        elif (not listeners and preview.reason == "preview" and not preview.stale
              and self.review_args(pair_id) == (preview.mode, preview.force)):
            # the review the user asked for, its dialog closed while it ran: say it is ready
            plan = outcome.plan
            self.emit("attention", pair_id, "preview-ready",
                      describe(plan) if not plan.empty else plan_text.nothing_to_do())
        self.emit("pair-changed", pair_id)

    def _want_preview_ahead(self, pair: Pair, rt: PairRuntime) -> None:
        """A pair waiting for the user: its preview, prepared once things are
        quiet, opens at once when the user looks."""
        if not self.watch_folders or self._closing or self.login_required or self.review_args(pair.id) is None:
            return
        if rt.ahead_source:
            GLib.source_remove(rt.ahead_source)
        rt.ahead_source = GLib.timeout_add_seconds(max(1, int(PREVIEW_AHEAD_DELAY_S)), self._preview_ahead, pair.id)

    def _preview_ahead(self, pair_id: str) -> bool:
        pair, rt = self.cfg.pair(pair_id), self.runtime.get(pair_id)
        if pair is None or rt is None:
            return False
        rt.ahead_source = 0
        args = self.review_args(pair_id)
        if (args is None or pair.paused or self.cfg.paused_all or self.creds is None or self.rclone is None
                or self.blocked_reason() or rt.gone == "koofr-gone"):     # (that preview cannot run)
            return False
        kept = rt.preview
        if kept is not None and (kept.mode, kept.force) == args and (kept.running or (kept.outcome and not kept.stale)):
            return False            # the one there serves, until a change (its age is told on opening)
        self.preview(pair_id, *args, reason="ahead")
        return False

    def _cancel_previews_ahead(self) -> None:
        """Conditions changed (a metered network, a pause): what Spola
        prepares on its own stops; what the user asked for goes on."""
        for pair_id, rt in self.runtime.items():
            if rt.preview is not None and rt.preview.running and rt.preview.reason == "ahead":
                self.cancel_preview(pair_id)

    def confirm(self, pair_id: str, mode: Mode, force: bool,
                callback: Callable[[Outcome | None, str], None] | None = None) -> bool:
        """The real run the user confirmed after a preview: only with the
        preview the user saw, the one kept for this question, finished,
        fresh and not overtaken by a change (False otherwise: the dialog
        prepares it again). A confirmation of a run stopped by the deletion
        check carries the share of deletions that preview showed, with a
        small margin, as the run's --max-delete, never --force: a run that
        would delete more stops again and asks again. If bisync then stops
        because every file changed (its second check, made only once the
        deletions passed the first), the run is repeated with --force at
        once, as the preview showed that too. The run goes before every
        automatic run, after the ones confirmed earlier, and never stops the
        sync in progress: until its turn the pair says it is confirmed."""
        pair, rt = self.cfg.pair(pair_id), self.runtime.get(pair_id)
        if pair is None or rt is None:
            if callback:
                GLib.idle_add(lambda: callback(None, _("This folder is no longer synced.")) and False)
            return False
        kept = rt.preview
        if (kept is None or not kept.fresh() or not kept.outcome.complete or mode is Mode.CHECK
                or (kept.mode, kept.force) != (mode, force)):
            if callback:
                GLib.idle_add(lambda: callback(None, _("The preview is no longer current.")) and False)
            return False
        if rt.ahead_source:
            GLib.source_remove(rt.ahead_source)
            rt.ahead_source = 0
        max_delete = max_changes = None
        if mode is Mode.SYNC and force:
            # Files gone from both sides, or changed the same way on both,
            # count for the checks even when the preview has no action for
            # them. Use the local count taken with this preview, not only
            # the count from a previous run stopped by that check.
            stopped = rt.last_outcome if rt.last_outcome is not None and rt.last_outcome.safety == "deletes" else None
            max_delete = confirmed_max_delete(kept.outcome.plan, kept.counts, stopped.excess if stopped else None)
            max_changes = confirmed_max_changes(kept.outcome.plan, kept.bases, kept.changed_count)
        rt.before_run = (rt.status, rt.message)     # what this answers: back to it if the run is dropped
        rt.preview = None               # what it said is about to happen
        self._enqueue(Task(pair_id, mode, max_delete=max_delete, max_changes=max_changes, reason="confirmed",
                           callback=callback, links_ok=frozenset(risk.id for risk in kept.links_at_risk)),
                      front=True)
        if rt.task is None or rt.task.dry_run:
            self._set_status(pair, rt, Status.PENDING)
        return True

    def confirmed_waiting(self, pair_id: str) -> bool:
        """A run the user confirmed, queued behind the sync in progress."""
        return any(t.pair_id == pair_id and t.reason == "confirmed" and not t.dry_run for t in self.queue)

    def stop(self, pair_id: str) -> None:
        """The graceful stop, once: a second request while bisync saves its
        state would end it at once and leave its lock and listings behind
        (stopping at once is for quitting, after its own wait)."""
        rt = self.runtime.get(pair_id)
        if rt and rt.run and rt.run.running:
            if not rt.run.stopping:
                rt.run.stop()
                self.emit("pair-changed", pair_id)      # the window says it is stopping
        elif rt and rt.task is not None and rt.run is None:
            rt.task.cancelled = True        # still preparing: it will not start

    def set_filters(self, pair_id: str, text: str) -> bool:
        """Store the pair's exclusions. If they changed and the pair is
        aligned, it needs a new alignment (bisync refuses to run otherwise):
        the pair is marked for repair, to be confirmed from a preview."""
        pair, rt = self.cfg.pair(pair_id), self.runtime.get(pair_id)
        if pair is None or rt is None or not jobs.write_filters(self.paths, pair, text):
            return False
        if rt.unreadable_dirs and rt.task and rt.run is None and not rt.task.dry_run:
            rt.task.cancelled = True
            rt.before_run = (Status.NEEDS_REPAIR, _("The exclusions changed"))
        rt.unreadable_dirs = ()
        self._cancel_retry(rt)
        self.invalidate_preview(pair_id)
        self._follow_filters(pair, rt)
        if pair.initialized:
            pair.needs_realign = True
            self.save_config()
            self.queue = [t for t in self.queue if t.pair_id != pair_id or t.dry_run]
            if rt.run is None or (rt.task and rt.task.dry_run):
                self._set_status(pair, rt, Status.NEEDS_REPAIR, _("The exclusions changed"))
            else:
                rt.filters_changed = True       # once the run ends (bisync would refuse the next one)
        return True

    def conditions_changed(self) -> None:
        """Preferences about metered networks or power saving changed."""
        self._on_conditions()

    def _enqueue(self, task: Task, front: bool = False) -> None:
        # a run already queued does the same (a confirmed one, without the
        # safety check, covers an automatic one)
        duplicate = any(t.pair_id == task.pair_id and t.mode == task.mode and not t.dry_run and not task.dry_run
                        and (t.force == task.force or t.force) for t in self.queue)
        running_same = (self.active is not None and self.active.pair_id == task.pair_id
                        and not self.active.dry_run and not task.dry_run and task.reason not in ("confirmed",))
        if duplicate:
            if task.asked:      # the run on its way answers the user who asked, and is next in line
                queued = next(t for t in self.queue if t.pair_id == task.pair_id and t.mode == task.mode
                              and not t.dry_run)
                queued.asked = True
                if queued.reason != "confirmed":
                    self.queue.remove(queued)
                    self.queue.insert(self._next_in_line(), queued)
                    self.emit("pair-changed", task.pair_id)
            return
        if running_same:
            # it will run again afterwards if the changes need it
            self.runtime[task.pair_id].rerun_requested = True
            if task.asked:
                self.active.asked = True
            return
        rt = self.runtime.get(task.pair_id)
        if (not task.dry_run and rt is not None and rt.preview is not None and rt.preview.running
                and rt.preview.mode is Mode.CHECK and rt.preview.reason == "after-align"):
            self.cancel_preview(task.pair_id)       # the automatic verification yields to a sync
        if not task.dry_run and (task.asked or (front and task.reason == "confirmed")):
            # what the user asked for (Sync Now) or confirmed: next in line,
            # in the order given, before the automatic runs
            self.queue.insert(self._next_in_line(), task)
        elif front:
            self.queue.insert(0, task)
        else:
            self.queue.append(task)
        if not task.dry_run and rt is not None and self.waits_behind(task.pair_id):
            # its turn comes after another folder's sync, which may take hours:
            # the run in the queue is the retry, and the views say what it
            # waits for (waits_behind) instead of an error counting down
            self._cancel_retry(rt)
            pair = self.cfg.pair(task.pair_id)
            if rt.status is Status.ERROR and pair is not None:
                self._set_status(pair, rt, Status.PENDING)
            else:
                self.emit("pair-changed", task.pair_id)
        GLib.idle_add(self._next)

    def _next_in_line(self) -> int:
        """Where a run the user asked for or confirmed goes in the queue:
        after the ones asked for or confirmed before it."""
        return max((i + 1 for i, t in enumerate(self.queue)
                    if not t.dry_run and (t.asked or t.reason == "confirmed")), default=0)

    # -- running -----------------------------------------------------------------

    def _next(self) -> bool:
        """Fill the free lanes: the real run, the preview. A pair already busy
        in the other lane waits."""
        if self._shutdown_cb or self._closing or self._checking_login:
            return False
        for dry in (False, True):
            if (self.previewing if dry else self.active) is not None:
                continue
            task = next((t for t in self.queue if t.dry_run == dry and self._pair_free(t.pair_id)), None)
            if task is not None:
                self.queue = [t for t in self.queue if t is not task]
                self._prepare(task)
        return False

    def _pair_free(self, pair_id: str) -> bool:
        rt = self.runtime.get(pair_id)
        return rt is None or (rt.task is None and not rt.restoring and not rt.copying_back)

    def _set_lane(self, task: Task, value: Task | None) -> None:
        if task.dry_run:
            self.previewing = value
        else:
            self.active = value

    def _prepare(self, task: Task) -> None:
        pair = self.cfg.pair(task.pair_id)
        if pair is None:
            GLib.idle_add(self._next)
            return
        rt = self.runtime[pair.id]

        def fail(message: str, status: Status = Status.ERROR) -> None:
            if task.callback:
                task.callback(None, message)
            if not task.dry_run:
                self._set_status(pair, rt, status, message)
            GLib.idle_add(self._next)

        if self.creds is None:
            return fail(_("Sign in to Koofr first."))
        if self.rclone is None:
            return fail(_("rclone was not found."))
        if task.reason not in ("preview", "confirmed", "manual", "verify") and (pair.paused or self.blocked_reason()):
            if task.dry_run:
                return fail(_("Stopped."))
            self._set_status(pair, rt, Status.PAUSED)
            GLib.idle_add(self._next)
            return
        # Preparing a run walks the whole folder (the names Koofr refuses) and
        # can take seconds on a large one: off the main loop, so the window, a
        # preview dialog and the tray never freeze. The lane is taken meanwhile.
        # A preview leaves the pair's status alone: it decides nothing.
        self._set_lane(task, task)
        rt.task = task
        self._follow_filters(pair, rt)          # the filter file may have been edited by hand
        if task.reason != "confirmed":          # a confirmation remembers what it answered
            rt.before_run = (rt.status, rt.message)
        if not task.dry_run:
            self._cancel_retry(rt)
            self._set_status(pair, rt, Status.SYNCING, _("Preparing…"))
        else:
            self.emit("pair-changed", pair.id)
        koofr_root = jobs.remote_root(pair, self.dev_remote)
        cfg, paths, rclone, creds = self.cfg, self.paths, self.rclone, self.creds
        blocked_dirs = rt.unreadable_dirs
        # an automatic run waits for the files being written, but not for ever
        wait = (task.reason not in ("manual", "confirmed", "preview", "verify") and not task.dry_run
                and (not rt.busy_since or time.monotonic() - rt.busy_since < BUSY_WAIT_MAX_S))
        # what a fresh preview of this run says comes down: the disk must hold it
        preview = rt.preview
        downloads = (preview.outcome.plan.download_bytes if preview is not None and preview.outcome is not None
                     and preview.fresh() and preview.mode is task.mode else 0)

        def work():
            free = busy = changes = damaged = links = None
            denied = ()
            self._outwait_bisync_lock(pair, rt, task)
            try:
                if blocked_dirs and not task.dry_run and os.path.isfile(preflight.marker_path(pair)):
                    if problems := preflight.check_root_identity(pair):
                        raise jobs.NotReady(problems)
                    if remaining := preflight.still_unreadable(pair.local, blocked_dirs):
                        raise preflight.UnreadableDirectories(remaining)
                if self.dev_remote:
                    os.makedirs(koofr_root, exist_ok=True)
                env = koofr_env(creds.user, creds.obscured)
                job = jobs.prepare(cfg, pair, paths, task.mode, task.dry_run, task.force, path2_override=koofr_root,
                                   koofr_files=lambda: jobs.files_on_koofr(rclone, env, paths, pair, koofr_root),
                                   wait_for_writes=wait, max_delete=task.max_delete, max_changes=task.max_changes)
                job.request.gentle = time.monotonic() < rt.gentle_until
                if task.mode is Mode.CHECK:
                    argv = verify.check_args(rclone, job.request, paths.workdir(pair.id) / verify.REPORT)
                else:
                    argv = bisync_args(rclone, job.request)
                result = (job, argv, "")
                if not task.dry_run and (problem := local_space_problem(pair.local, paths.state, downloads)):
                    result = (None, None, problem)
                if task.mode is Mode.SYNC:
                    # a rename by case alone, a whole folder moved: on Koofr
                    # first, on the server (a preview only says it)
                    task.case_renames, found = jobs.renames_here(paths, pair)
                    if task.case_renames and not task.dry_run and not task.cancelled:
                        moved: list = []
                        problem = jobs.rename_on_koofr(rclone, env, cfg, pair, paths, task.case_renames, koofr_root,
                                                       moved)
                        jobs.record_moves(paths, pair, moved)
                        if problem:
                            result = (None, None, problem)
                    if result[0] is not None and found is not None and found.anything_gone and self.koofr_links:
                        # what is gone here goes on Koofr, and Koofr removes a
                        # public link with what it points to: never in silence
                        try:
                            every = self.koofr_links(creds, cfg.mount_id)
                        except Exception as e:
                            complain(f"reading the public links for {pair.name}", e)
                            result = (None, None, _("The public links on Koofr could not be checked. "
                                                    "Spola tries again."))
                        else:
                            md5 = self.koofr_md5
                            task.links_at_risk = jobs.links_at_risk(
                                pair, found, every, task.case_renames if task.dry_run else (),
                                (lambda path: md5(creds, cfg.mount_id, path)) if md5 else None)
                            if not task.dry_run and any(risk.id not in task.links_ok for risk in task.links_at_risk):
                                raise jobs.LinksAtRisk(task.links_at_risk)
                if task.dry_run and task.mode is not Mode.CHECK:
                    free = free_space(rclone, paths, creds, self.dev_remote)
                    task.bases = jobs.listed_files(paths, pair)
                    if task.bases is not None:
                        task.base_counts = tuple(filetree.folder_counts(side) for side in task.bases)
                    task.counts = listings.counts(paths.workdir(pair.id))
            except preflight.UnreadableDirectories as e:
                result, denied = (None, None, ""), e.paths
            except jobs.Busy as e:
                result, busy = (None, None, ""), e.paths
            except jobs.TooManyChanges as e:
                result, changes = (None, None, ""), e
            except jobs.LinksAtRisk as e:
                result, links = (None, None, ""), e.links
            except jobs.DamagedListings as e:
                result, damaged = (None, None, ""), str(e)
            except jobs.NotReady as e:
                result = (None, None, e.problems[0].message)
            except OSError as e:
                result = (None, None, str(e))
            except Exception as e:      # said, never a lane taken for good
                complain(f"preparing a run of {pair.name}", e)
                result = (None, None, f"{type(e).__name__}: {e}")
            GLib.idle_add(self._start_prepared, task, *result, free, busy, changes, damaged, links, denied)

        threading.Thread(target=work, name=f"prepare-{pair.id}", daemon=True).start()

    def _outwait_bisync_lock(self, pair: Pair, rt: PairRuntime, task: Task) -> None:
        """In the thread that prepares the run: the lock a run that ended
        abruptly left (Spola stopped with the session, a crash) expires on
        its own within two minutes (--max-lock). Waited for here, holding
        the lane, so that the run goes ahead instead of failing on it and
        losing its turn to a folder whose sync may take hours. A lock
        renewed meanwhile is a live run (the command line, a stray rclone):
        then bisync says so, and the run is tried again later as before."""
        workdir = self.paths.workdir(pair.id)
        expires = bisync_lock.expires(workdir)
        if expires is None or expires - time.time() > bisync_lock.WAIT_MAX_S:
            return

        def say() -> bool:
            if rt.task is task:
                self._set_status(pair, rt, Status.SYNCING, _("Picking up an interrupted sync…"))
            return False
        if not task.dry_run:
            GLib.idle_add(say)
        while (time.time() < expires + 1 and not task.cancelled and not self._closing
               and self._shutdown_cb is None):
            time.sleep(0.25)

    def _start_prepared(self, task: Task, job, argv, error: str, free: int | None = None,
                        busy: list[str] | None = None, changes=None, damaged: str | None = None,
                        links: list | None = None, denied: tuple[str, ...] = ()) -> bool:
        """The run prepared in a thread: start it, unless things changed
        meanwhile (shutdown, pair removed or paused, Stop pressed), or files
        already in sync are being written (`busy`): then it waits for them."""
        self._set_lane(task, None)
        if self._closing:
            self._lane_freed()
            return False
        pair = self.cfg.pair(task.pair_id)
        rt = self.runtime.get(task.pair_id)
        if pair is None or rt is None:
            removed = self._removed_preparing.pop(task.pair_id, None)
            if removed is not None:         # removed while this was prepared: now its state can go
                from .preflight import release_root
                release_root(removed)
                self.paths.forget(task.pair_id)
            GLib.idle_add(self._next)
            return False
        rt.task = None

        def restore() -> None:
            if task.dry_run:
                self.emit("pair-changed", pair.id)
                return
            status, message = rt.before_run
            if status in (Status.NEEDS_REPAIR, Status.NEEDS_CONFIRMATION):
                self._set_status(pair, rt, status, message)
            else:
                self._set_status(pair, rt, self._idle_status(pair, rt))

        def fail(message: str, status: Status = Status.ERROR) -> bool:
            if task.callback:
                task.callback(None, message)
            if task.dry_run:
                restore()
            else:
                if rt.before_run != (status, message):
                    # a run that cannot start says so once, not at every poll
                    self.emit("attention", pair.id, "error", message)
                rt.last_failure = message
                if not rt.retry_source:
                    rt.retry_source = GLib.timeout_add_seconds(RETRY_DELAYS_MIN[0] * 60, self._retry, pair.id)
                self._set_status(pair, rt, status, message)
            GLib.idle_add(self._next)
            return False

        if task.cancelled or (task.reason not in ("confirmed", "manual", "preview", "verify")
                              and (pair.paused or self.blocked_reason())):
            if task.callback:
                task.callback(None, _("Stopped."))
            restore()
            GLib.idle_add(self._next)
            return False
        if denied:
            message = access_message(denied)
            outcome = Outcome(Result.RETRY, 1, message, unreadable_dirs=denied)
            if not task.dry_run:
                rt.last_outcome = outcome
                if task.reason == "confirmed" or rt.filters_changed:
                    # A blocked confirmation must not become an ordinary sync.
                    status = rt.before_run[0] if not rt.filters_changed else Status.NEEDS_REPAIR
                    self._set_status(pair, rt, status, message)
                else:
                    self._wait_for_access(pair, rt, denied)
                self.emit("run-finished", pair.id, "manual" if task.asked else task.reason)
            if task.callback:
                task.callback(outcome, "")
            GLib.idle_add(self._next)
            return False
        if not task.dry_run and not error:
            rt.unreadable_dirs = ()
        if busy:
            if not rt.busy_since:
                rt.busy_since = time.monotonic()
            self._set_status(pair, rt, Status.PENDING,
                             _("Waiting for a file still being written: {name}").format(
                                 name=os.path.basename(busy[0])))
            self._settle_then_sync(pair, rt)
            GLib.idle_add(self._next)
            return False
        if changes is not None:
            # more files changed here at once than may go up over Koofr's
            # copies unasked: the run did not start; a preview, then a word
            rt.safety, rt.safety_changed = "changes", changes.changed
            message = _("{n} of {total} files changed on this computer at once").format(
                n=count(changes.changed), total=count(changes.total))
            if task.callback:
                task.callback(None, message)
            self._set_status(pair, rt, Status.NEEDS_CONFIRMATION, message)
            if rt.before_run[0] is not Status.NEEDS_CONFIRMATION:
                self.emit("attention", pair.id, "confirm", message)
            GLib.idle_add(self._next)
            return False
        if links is not None:
            # the run would remove on Koofr what a public link points to, and
            # Koofr removes the link with it: the run did not start; a
            # preview that names the links, then a word
            rt.safety = "links"
            message = (_("“{name}” has a public link, which this sync would remove on Koofr")
                       .format(name=os.path.basename(links[0].path)) if len(links) == 1 else
                       _("{n} public links would be removed on Koofr by this sync").format(n=count(len(links))))
            if task.callback:
                task.callback(None, message)
            self._set_status(pair, rt, Status.NEEDS_CONFIRMATION, message)
            if rt.before_run[0] is not Status.NEEDS_CONFIRMATION:
                self.emit("attention", pair.id, "confirm", message)
            GLib.idle_add(self._next)
            return False
        if damaged is not None:
            # the record of the last synced state cannot be read: a repair,
            # from the kept copy or with a new alignment, never a retry
            message = _("The record of the last synced state is damaged")
            if task.callback:
                task.callback(None, message)
            if task.dry_run:
                restore()
            else:
                complain("reading the listings", ValueError(damaged))
                self._set_status(pair, rt, Status.NEEDS_REPAIR, message)
                if rt.before_run[0] is not Status.NEEDS_REPAIR:
                    self.emit("attention", pair.id, "repair", message)
            GLib.idle_add(self._next)
            return False
        if error:
            return fail(error)
        if self.creds is None:
            return fail(_("Sign in to Koofr first."))
        dry = task.dry_run
        summarize = rclone_summarize
        if task.mode is Mode.CHECK:
            report = self.paths.workdir(pair.id) / verify.REPORT
            summarize = lambda code, events, _p1, _p2, cancelled=False: verify.summarize_check(  # noqa: E731
                code, events, report, cancelled)
        run = BisyncRun(argv, koofr_env(self.creds.user, self.creds.obscured),
                        self.paths.lock_file(pair.id), self.paths.log_dir(pair.id),
                        job.path1, job.path2,
                        on_event=lambda ev, pid=pair.id: self._post_event(pid, ev, dry),
                        on_exit=lambda out, t=task: self._post_exit(t, out), summarize=summarize)
        try:
            run.start()
        except PairBusy:
            return fail(_("This folder is being synced by another Spola process."), Status.PENDING)
        except OSError as e:
            return fail(str(e))
        except Exception as e:      # said, never a lane taken for good
            return fail(f"{type(e).__name__}: {e}")
        self._set_lane(task, task)
        rt.run, rt.task = run, task
        task.login_serial = self.login_serial
        if not task.dry_run:
            rt.last_failure = ""
        rt.ran_resync = job.request.mode is Mode.RESYNC
        rt.backup_run = job.request.backup_dir1.name if not task.dry_run else ""
        rt.pending_refused = job.refused
        if not task.dry_run:
            rt.busy_since, rt.pending_busy = 0.0, list(job.busy)
        rt.run_roots = (job.path1, job.path2)
        if task.dry_run:
            if rt.preview is not None and rt.preview.task is task:
                rt.preview.free_bytes, rt.preview.bases, rt.preview.counts = free, task.bases, task.counts
                rt.preview.base_counts = task.base_counts
                rt.preview.changed_count = job.changed_count
                rt.preview.links_at_risk = tuple(task.links_at_risk)
            self.emit("pair-changed", pair.id)
            return False
        rt.stats, rt.transferring = None, []
        rt.changed_during_run.clear()
        rt.activity = activity_mod.RunActivity()
        if self.cfg.keep_awake:
            self._inhibit_cookie = self.inhibit(_("Syncing with Koofr"))
        self._set_status(pair, rt, Status.SYNCING, _("Syncing…"))
        return False

    def _post_event(self, pair_id: str, ev: Event, dry: bool) -> None:
        """In the reader thread: queue a line for the main loop. A preview
        needs only its progress; its plan comes with the outcome."""
        if dry and ev.kind is not Kind.STATS:
            return
        with self._events_lock:
            self._events.append((pair_id, ev))
            if self._events_scheduled:
                return
            self._events_scheduled = True
        GLib.idle_add(self._drain_events)

    def _post_exit(self, task: Task, outcome: Outcome) -> None:
        """In the reader thread: the end of the run, after its last lines."""
        with self._events_lock:
            self._events.append((None, (task, outcome)))
            if self._events_scheduled:
                return
            self._events_scheduled = True
        GLib.idle_add(self._drain_events)

    def _drain_events(self) -> bool:
        """In the main loop: the queued lines (and ends of runs), in order, a
        slice at a time."""
        end = time.monotonic() + EVENT_SLICE_S
        while time.monotonic() < end:
            with self._events_lock:
                if not self._events:
                    self._events_scheduled = False
                    return False
                pair_id, item = self._events.popleft()
            try:
                if pair_id is None:
                    self._on_exit(*item)
                else:
                    self._on_event(pair_id, item)
            except Exception as e:      # one bad line or outcome must not stop the pump
                complain("handling rclone's output", e)
        return True

    def _on_event(self, pair_id: str, ev: Event) -> bool:
        rt = self.runtime.get(pair_id)
        pair = self.cfg.pair(pair_id)
        if rt is None or pair is None:
            return False
        real = not (rt.task and rt.task.dry_run)
        roots = list(rt.run_roots)
        if not real:
            if ev.kind is Kind.STATS and ev.stats and rt.preview is not None and rt.preview.task is rt.task:
                rt.preview.stats = ev.stats
                self.emit("pair-changed", pair_id)
            return False
        self._track(rt.activity, ev, lambda p: relative_path(p, roots))
        if ev.kind is Kind.STATS and ev.stats:
            rt.stats = ev.stats
            rt.transferring = list(ev.stats.get("transferring") or [])
            self.emit("pair-changed", pair_id)
        elif ev.kind is Kind.QUEUE and ev.path:
            self.emit("paths-changed", pair_id, rt.states.mark_syncing(relative_path(ev.path, list(rt.run_roots))))
        elif ev.kind is Kind.ERROR and ev.path:
            self.emit("paths-changed", pair_id, rt.states.mark_error(relative_path(ev.path, list(rt.run_roots))))
        elif ev.kind is Kind.COPIED and ev.path:
            self.emit("path-copied", pair_id, relative_path(ev.path, roots))
        return False

    @staticmethod
    def _track(act: activity_mod.RunActivity, ev: Event, rel) -> None:
        """The file-by-file activity of a real run, for the window."""
        if ev.kind is Kind.QUEUE and ev.path:
            kind = activity_mod.kind_of_queue(ev.side, ev.action)
            if kind:
                act.queued(rel(ev.path), kind)
        elif ev.kind is Kind.PHASE:
            act.phase(ev.side)
        elif ev.kind is Kind.MOVED and ev.path:
            act.move_seen(rel(ev.path), rel(ev.target))
        elif ev.kind is Kind.RENAMED and ev.path:
            act.renamed(rel(ev.path))
        elif ev.kind is Kind.CONFLICT and ev.path:
            act.warning(rel(ev.path))
        elif ev.kind is Kind.CONFLICT_RENAME:
            act.copies_renamed()
        elif ev.kind is Kind.STATS and ev.stats:
            act.transferring(list(ev.stats.get("transferring") or []), rel)
        elif ev.kind is Kind.COPIED and ev.path:
            act.copied(rel(ev.path), to_koofr=ev.side == "Path2")
        elif ev.kind is Kind.DELETED and ev.path:
            act.deleted(rel(ev.path), here=(ev.side == "Path1") if ev.side else None)
        elif ev.kind is Kind.BACKUP and ev.path:
            act.backed_up(rel(ev.path))
        elif ev.kind is Kind.ERROR and ev.path:
            act.failed(rel(ev.path))

    def _on_exit(self, task: Task, outcome: Outcome) -> bool:
        self._set_lane(task, None)
        if not task.dry_run and self._inhibit_cookie:
            self.uninhibit(self._inhibit_cookie)
            self._inhibit_cookie = 0
        pair = self.cfg.pair(task.pair_id)
        rt = self.runtime.get(task.pair_id)
        try:
            fold_case_renames(outcome.plan, task.case_renames)
            if pair is not None and rt is not None:
                rt.run, rt.task = None, None
                if not task.dry_run:
                    rt.transferring = []
                    rt.activity.run_ended(outcome.result is Result.OK)
                    self.invalidate_preview(pair.id)        # the folders are not what it saw
                try:
                    self._handle_outcome(pair, rt, task, outcome)
                except Exception as e:      # the outcome could not be read: said, and the pair in error
                    complain(f"reading the outcome of {pair.name}", e)
                    self._set_status(pair, rt, Status.ERROR, _("The outcome of the sync could not be read: {error}")
                                     .format(error=f"{type(e).__name__}: {e}"))
                if not task.dry_run and task.links_at_risk and outcome.result is Result.OK:
                    # confirmed, and done: said once more, with where to share again
                    rt.lost_links = list(task.links_at_risk)
                    for risk in task.links_at_risk:
                        self.emit("attention", pair.id, "link-lost", lost_link_message(risk))
                if not task.dry_run:
                    self.emit("run-finished", pair.id, "manual" if task.asked else task.reason)
            if task.callback:
                task.callback(outcome, "")
        finally:
            self._lane_freed()
        return False

    def _lane_freed(self) -> None:
        """A lane was just released: the shutdown waiting for both, or the next task."""
        if self._shutdown_cb:
            if self.active is None and self.previewing is None:
                cb, self._shutdown_cb = self._shutdown_cb, None
                cb()
            return
        GLib.idle_add(self._next)

    def _handle_outcome(self, pair: Pair, rt: PairRuntime, task: Task, outcome: Outcome) -> None:
        if outcome.remote_denial == "401" and outcome.result is not Result.CANCELLED:
            self._check_login(task.login_serial)
        if task.mode is Mode.CHECK:
            return          # a verification changes nothing and decides nothing (its dialog has the outcome)
        if not task.dry_run and rt.backup_run:
            # whatever the result: a run stopped half way may have kept copies too
            self._record_run(pair, rt.backup_run, list(outcome.plan.delete_local),
                             task.mode is Mode.RESYNC or rt.ran_resync)
            rt.backup_run = ""
        outcome.plan.refused = [r.path for r in rt.pending_refused]
        if rt.states.run_ended(outcome.plan.error_paths) and outcome.result is not Result.OK:
            self.emit("root-changed", pair.id)
        if task.dry_run:
            return          # a preview decides nothing (its dialog has the outcome)
        previous = rt.last_outcome
        rt.last_outcome = outcome
        result = outcome.result
        if result is Result.OK:
            rt.gone = ""
            new = {r.path for r in rt.pending_refused} - {r.path for r in rt.refused}
            rt.refused = list(rt.pending_refused)
            if new:
                self.emit("attention", pair.id, "refused",
                          ngettext("{n} file is not synced: Koofr does not accept its name.",
                                   "{n} files are not synced: Koofr does not accept their names.",
                                   len(rt.refused)).format(n=len(rt.refused)))
            rt.retries = 0
            rt.safety_changed = 0
            rt.last_sync = time.time()
            if rt.pending_busy:
                # new files left out while being written: synced once they settle
                rt.pending_busy = []
                self._settle_then_sync(pair, rt)
            if task.mode is Mode.RESYNC or (rt.ran_resync and task.reason != "seal"):
                # (a seal that became a resync itself, both sides still empty, is not sealed again)
                if pair.needs_realign and not rt.filters_changed:
                    pair.needs_realign = False
                    self.save_config()
                if not pair.initialized:
                    pair.initialized = True
                    self.save_config()
                    self._start_watcher(pair, rt)
                # A resync leaves no .lst-old behind, so an interruption of the
                # next run could not be recovered (--recover needs it). A run
                # right away, with nothing to do, writes it.
                self._enqueue(Task(pair.id, Mode.SYNC, reason="seal"), front=True)
                if task.reason == "confirmed":
                    # an alignment the user confirmed: both sides compared by
                    # checksum afterwards, a word only if they differ
                    self.verify(pair.id, reason="after-align")
            rt.status = Status.OK
            plan = outcome.plan
            try:
                jobs.keep_listings(self.paths, pair.id)     # the state just reached, kept for a bad day
            except OSError as e:
                complain("keeping the listings", e)
            if plan.upload or plan.delete_remote:
                self.refresh_space(min_age=60)          # what Koofr holds just changed
            if plan.delete_remote or plan.moved_remote:
                self.invalidate_trash()                 # files went to Koofr's trash
            self.recent.record(pair.id, pair.local, plan.upload + [new for _old, new in plan.moved_remote],
                               plan.download + plan.replace_local + [new for _old, new in plan.moved_local])
            foreign = self._follow_up(pair, rt, outcome)
            touched = set(plan.upload) | set(plan.download) | set(plan.delete_local) \
                | set(plan.replace_local) | set(plan.conflicts) \
                | {p for move in plan.moved_remote + plan.moved_local for p in move}

            def listed(paths: list[str]) -> None:
                rt.states.run_finished(paths, touched, plan.error_paths, rt.conflicts, foreign)
                self.emit("root-changed", pair.id)
                if plan.conflicts:
                    self._new_conflicts(pair, rt, plan.conflicts)
            self._refresh_listing(pair, rt, listed)
            if rt.filters_changed:
                rt.filters_changed = False
                self._set_status(pair, rt, Status.NEEDS_REPAIR, _("The exclusions changed"))
            else:
                self._set_status(pair, rt, self._idle_status(pair, rt))
        elif (result is Result.NEEDS_CONFIRMATION and task.reason == "confirmed" and task.max_delete is not None
              and not task.force and outcome.safety == "all-changed" and not outcome.unreadable_dirs
              and not outcome.remote_denial):
            # the deletions passed the bound of the confirmed preview (bisync
            # checks them first); every file changed, as the preview showed:
            # once more, past that check, with the callback for the real end
            self._enqueue(Task(pair.id, task.mode, force=True, max_changes=task.max_changes, reason="confirmed",
                               callback=task.callback), front=True)
            task.callback = None
            self._set_status(pair, rt, Status.PENDING)
        elif result is Result.NEEDS_CONFIRMATION:
            rt.safety = outcome.safety
            message = safety_message(outcome)
            self._set_status(pair, rt, Status.NEEDS_CONFIRMATION, message)
            self.emit("attention", pair.id, "confirm", message)
        elif (outcome.unreadable_dirs and result is Result.RETRY and task.mode is Mode.SYNC
              and task.reason != "confirmed" and not rt.filters_changed):
            self._wait_for_access(pair, rt, outcome.unreadable_dirs)
        elif outcome.remote_denial and result is Result.RETRY:
            code = outcome.remote_denial
            message = denial_message(code)
            if task.reason == "confirmed" or task.mode is Mode.RESYNC or rt.ran_resync or rt.filters_changed:
                status = rt.before_run[0]
                if rt.filters_changed or status not in (Status.NEEDS_CONFIRMATION, Status.NEEDS_REPAIR, Status.NEEDS_SETUP):
                    status = Status.NEEDS_REPAIR
                self._set_status(pair, rt, status, message)
            else:
                delay = self._schedule_retry(pair, rt, busy=True)
                rt.last_failure = _("{problem} Checking again in {n} min.").format(problem=message, n=delay)
                self._set_status(pair, rt, Status.ERROR, rt.last_failure)
            if code == "403" and (previous is None or previous.remote_denial != code):
                self.emit("attention", pair.id, "error", message)
        elif result is Result.NEEDS_REPAIR and (outcome.empty_side or outcome.root_missing):
            self._side_gone(pair, rt, outcome)
        elif result is Result.NEEDS_REPAIR or outcome.unreadable_dirs:
            # a line a person can read; the whole error stays as a detail
            message = access_message(outcome.unreadable_dirs) if outcome.unreadable_dirs else plain_reason(outcome.message)
            rt.detail = outcome.message
            if rt.filters_changed:          # bisync noticed the new exclusions too: say it in Spola's words
                rt.filters_changed = False
                message, rt.detail = _("The exclusions changed"), ""
            self._set_status(pair, rt, Status.NEEDS_REPAIR, message)
            self.emit("attention", pair.id, "repair", message)
        elif result is Result.CANCELLED:
            self._set_status(pair, rt, self._idle_status(pair, rt))
            if rt.rerun_requested:
                rt.rerun_requested = False
                self.request_sync(pair.id, "rerun")
        else:
            locked = "prior lock file" in (outcome.message or "")
            delay = self._schedule_retry(pair, rt, busy=outcome.busy, locked=locked)
            message = outcome.message or _("The sync stopped with an error.")
            if locked:
                # bisync's own lock, left by a run that ended abruptly (a crash, a
                # hard power-off); it expires two minutes after its last renewal
                message = _("A previous sync was interrupted: trying again in {n} min.").format(n=delay)
            if outcome.network:
                message = _("Koofr cannot be reached right now: trying again in {n} min.").format(n=delay)
            if outcome.busy:
                # nothing was changed and nothing is lost: later, and with
                # fewer requests at a time for a while (bisync_args, gentle)
                rt.gentle_until = time.monotonic() + GENTLE_HOURS * 3600
                rt.detail = outcome.message
                message = _("Koofr is receiving too many requests: trying again in {n} min, more slowly.") \
                    .format(n=delay)
            self._set_status(pair, rt, Status.ERROR, message)
            if rt.retries == 3:
                self.emit("attention", pair.id, "error", message)

    def _cancel_pair_timers(self, rt: PairRuntime) -> None:
        self._cancel_retry(rt)
        for source in (rt.debounce_source, rt.ahead_source, rt.busy_source):
            if source:
                GLib.source_remove(source)
        rt.debounce_source = rt.ahead_source = rt.busy_source = 0

    @staticmethod
    def _cancel_retry(rt: PairRuntime) -> None:
        if rt.retry_source:
            GLib.source_remove(rt.retry_source)
            rt.retry_source = 0

    def _schedule_retry(self, pair: Pair, rt: PairRuntime, *, busy=False, locked=False) -> int:
        delays = BUSY_DELAYS_MIN if busy else RETRY_DELAYS_MIN
        delay = 3 if locked else delays[min(rt.retries, len(delays) - 1)]
        if not locked:
            rt.retries += 1
        self._cancel_retry(rt)
        if not self._closing:
            rt.retry_source = GLib.timeout_add_seconds(delay * 60, self._retry, pair.id)
        return delay

    def _wait_for_access(self, pair: Pair, rt: PairRuntime, paths: tuple[str, ...]) -> None:
        first = not rt.unreadable_dirs
        rt.unreadable_dirs = paths
        delay = self._schedule_retry(pair, rt)
        message = _("{problem}. Checking again at {time}.").format(
            problem=access_message(paths), time=time.strftime("%H:%M", time.localtime(time.time() + 60 * delay)))
        rt.last_failure = message
        self._set_status(pair, rt, Status.ERROR, message)
        if first:
            self.emit("attention", pair.id, "error", message)

    def _retry(self, pair_id: str) -> bool:
        rt = self.runtime.get(pair_id)
        if rt:
            rt.retry_source = 0
        self.request_sync(pair_id, "retry")
        return False

    def _refresh_listing(self, pair: Pair, rt: PairRuntime, then: Callable[[list[str]], None] | None = None) -> None:
        """The last listing read again, off the main loop (close to a second
        for 40,000 entries, at every start and after every run): then, back
        on it, the conflicts and the synced paths for the file manager are
        set and `then(paths)` runs. A newer reading supersedes an older one
        still under way; a damaged listing counts as empty (the next run
        asks for the repair) rather than a crash at start."""
        rt.listing_serial += 1
        serial = rt.listing_serial
        workdir, initialized, name = self.paths.workdir(pair.id), pair.initialized, pair.name
        pattern = self._conflict_name

        def work():
            try:
                entries = listings.load(workdir, 1) if initialized else None
            except ValueError as e:
                complain(f"reading the listing of {name}", e)
                entries = None
            except Exception as e:      # said, never a state left half set
                complain(f"reading the listing of {name}", e)
                entries = None
            paths = [e.path for e in entries or []]
            conflicts = [e.path for e in entries or [] if not e.is_dir and pattern.search(e.path)]
            GLib.idle_add(apply, paths, conflicts)

        def apply(paths: list[str], conflicts: list[str]) -> bool:
            if rt.listing_serial != serial or self.cfg.pair(pair.id) is None:
                return False
            had = bool(rt.conflicts)
            rt.conflicts = conflicts
            rt.states.load_listing(paths)
            rt.states.conflicts = set(conflicts)
            rt.states.refused = {r.path for r in rt.refused}
            if then is not None:
                then(paths)
            if had != bool(conflicts) and rt.run is None and rt.status in (Status.OK, Status.CONFLICTS, Status.SKIPPED):
                # the status was set before this reading: a run that made (or
                # took away) conflicts says so now, not at the next run
                self._set_status(pair, rt, self._idle_status(pair, rt))
            return False

        threading.Thread(target=work, name=f"listing-{pair.id}", daemon=True).start()

    def _follow_up(self, pair: Pair, rt: PairRuntime, outcome: Outcome) -> set[str]:
        """Changes seen while rclone ran: ignore the ones rclone made itself.
        Returns the paths that changed on their own (still pending)."""
        touched = set(outcome.plan.download) | set(outcome.plan.delete_local) | set(outcome.plan.replace_local)
        for name in outcome.plan.conflicts:
            touched.add(name)
        for old, new in outcome.plan.moved_local:       # rclone moved these here itself
            touched |= {old, new}
        parents = {os.path.dirname(p) for p in touched}
        foreign = {rel for rel in rt.changed_during_run
                   if rel not in touched and rel not in parents and not self._conflict_name.search(rel)}
        rt.changed_during_run.clear()
        if foreign or rt.rerun_requested:
            rt.rerun_requested = False
            self._schedule_debounced(pair, rt)
        return foreign

    # -- local changes, periodic checks, conditions --------------------------------

    def _start_watcher(self, pair: Pair, rt: PairRuntime) -> None:
        if (not self.watch_folders or rt.watcher or not pair.initialized or pair.paused
                or not os.path.isdir(pair.local)):
            return
        # what the pair's filters leave out is not watched: the same answer
        # the scan of the names Koofr refuses and the states get (jobs.excluded_for)
        rt.watcher_filters = jobs.filters_stamp(self.paths, pair)
        rt.watcher = TreeWatcher(pair.local, lambda rel, pid=pair.id: self._on_local_change(pid, rel),
                                 ignore=jobs.excluded_for(self.paths, pair))
        rt.watcher.start()

    def _follow_filters(self, pair: Pair, rt: PairRuntime) -> None:
        """The exclusions changed since the monitor chose its folders (the
        dialog, the file edited by hand): it chooses again, the names Koofr
        refuses that are now left out leave the list, and the file managers
        ask again. Cheap when nothing changed: asked before every run."""
        if rt.watcher is None or rt.watcher_filters == jobs.filters_stamp(self.paths, pair):
            return
        rt.watcher.stop()
        rt.watcher = None
        self._start_watcher(pair, rt)
        self._drop_refused(pair, rt, lambda r: rt.states.excluded(r.path + ("/" if r.is_dir else "")))
        self.emit("root-changed", pair.id)

    def _on_local_change(self, pair_id: str, rel: str) -> None:
        pair, rt = self.cfg.pair(pair_id), self.runtime.get(pair_id)
        if pair is None or rt is None:
            return
        if pair.initialized:
            self.emit("paths-changed", pair_id, rt.states.mark_pending(rel))
        if rt.refused:
            # a name Koofr refused, renamed or deleted (or the folder that held
            # it): it leaves the list now, not at the end of the next run
            self._drop_refused(pair, rt, lambda r: (r.path == rel or r.path.startswith(rel + "/"))
                               and not os.path.lexists(os.path.join(pair.local, r.path)))
        if rt.preview is not None:
            self.invalidate_preview(pair_id)
        if rt.run is not None and not (rt.task and rt.task.dry_run):
            rt.changed_during_run.add(rel)
            return
        self._schedule_debounced(pair, rt)

    def _schedule_debounced(self, pair: Pair, rt: PairRuntime) -> None:
        now = time.monotonic()
        if not rt.debounce_source:
            rt.first_change = now
        else:
            GLib.source_remove(rt.debounce_source)
        delay = DEBOUNCE_S if now - rt.first_change < MAX_WAIT_S - DEBOUNCE_S else 1
        rt.debounce_source = GLib.timeout_add_seconds(delay, self._debounce_fired, pair.id)
        if rt.status in (Status.OK, Status.CONFLICTS, Status.SKIPPED):
            self._set_status(pair, rt, Status.PENDING)

    def _settle_then_sync(self, pair: Pair, rt: PairRuntime) -> None:
        """A run again once the files being written may have settled."""
        if rt.busy_source:
            GLib.source_remove(rt.busy_source)

        def fire() -> bool:
            rt.busy_source = 0
            self.request_sync(pair.id, "settled")
            return False
        rt.busy_source = GLib.timeout_add_seconds(jobs.SETTLE_S + 1, fire)

    def _debounce_fired(self, pair_id: str) -> bool:
        rt = self.runtime.get(pair_id)
        if rt:
            rt.debounce_source = 0
        self.request_sync(pair_id, "local-change")
        return False

    def _reschedule_poll(self) -> None:
        """Full runs every hour while the activity feed tells us what changed
        on Koofr, every `poll_minutes` when it does not."""
        if self._poll_source:
            GLib.source_remove(self._poll_source)
        minutes = self.cfg.full_check_minutes if self.feed_ok else self.cfg.poll_minutes
        self._poll_source = GLib.timeout_add_seconds(max(1, int(minutes)) * 60, self._poll)

    # -- Koofr's activity feed ------------------------------------------------------

    def _poll_activity(self) -> bool:
        creds = self.creds
        if (self._activity_busy or self._checking_login or creds is None or not creds.password or not self.feed_enabled
                or self.blocked_reason() or not any(p.initialized and not p.paused for p in self.cfg.pairs)):
            return True
        self._activity_busy = True
        since, mount_id, serial = self._activity_since, self.cfg.mount_id, self.login_serial

        def work():
            try:
                mount = mount_id or koofr_api.primary_mount_id(creds.user, creds.password)
                result = (mount, koofr_api.activity(creds.user, creds.password, mount, since)), None
            except Exception as e:          # an API answer not as expected, too: the feed falls back
                result = None, e
            GLib.idle_add(self._activity_done, *result, serial)

        threading.Thread(target=work, name="koofr-activity", daemon=True).start()
        return True

    def _activity_done(self, result, error, serial=None) -> bool:
        self._activity_busy = False
        if self._closing or (serial is not None and serial != self.login_serial):
            return False
        if error is not None or result is None:
            self._set_feed(False)
            return False
        mount_id, activities = result
        if mount_id != self.cfg.mount_id:
            self.cfg.mount_id = mount_id
            self.save_config()
        new = [a for a in activities if a.id not in self._activity_seen]
        if activities:
            # the feed may include the boundary instant: remember what was seen there
            self._activity_since = max(a.timestamp for a in activities)
            self._activity_seen = {a.id for a in activities if a.timestamp == self._activity_since}
        touched, _full = koofr_api.touched_pairs(new, self.cfg.pairs, mount_id, self.cfg.instance_id)
        for pair_id in sorted(touched):
            self.invalidate_preview(pair_id)
            self.request_sync(pair_id, "remote-change")
        self._set_feed(True)
        return False

    def _set_feed(self, ok: bool) -> None:
        if ok != self.feed_ok:
            self.feed_ok = ok
            self._reschedule_poll()
            self.emit("status-changed")

    def _poll(self) -> bool:
        self.sync_all("poll")
        self.refresh_space()
        return True

    def _on_conditions(self, *_args) -> None:
        # The command-line engine also receives Gio notifications. A network
        # change during one command must never queue the rest of the profile.
        if self._closing or not self.watch_folders:
            return
        if not self.blocked_reason():
            self.sync_all("conditions")
        else:
            # a metered connection or power saver mode, just now: an automatic
            # run stops (bisync saves its state and goes on later); one the user
            # asked for, or a preview, goes on
            task = self.active
            if task is not None and task.reason not in ("manual", "confirmed"):
                self.stop(task.pair_id)
            self._cancel_previews_ahead()
        for pair in self.cfg.pairs:
            rt = self.runtime[pair.id]
            if rt.run is None:
                self._set_status(pair, rt, self._idle_status(pair, rt))
        self.emit("status-changed")
