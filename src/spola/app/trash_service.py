"""Koofr's trash and the restores, a part of the engine (Engine inherits
TrashService): Koofr's trash read page by page and shared by every dialog,
files brought back from it, the copies Spola keeps here of the files a
sync replaced or deleted (versions.py), put back, recorded and pruned, and
a folder left with nothing on one side, which the trash or an upload
brings back.
The state stays the engine's (Engine.trash_read, Engine.versions, each
pair's PairRuntime); the methods are the engine's, here in a file of their
own (maintenance audit of 2026-12-06, MN-16)."""

from __future__ import annotations

import json
import os
import subprocess
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from gi.repository import GLib

from spola.data import listings
from spola.i18n import _, count
from . import jobs
from . import trash as trash_mod
from . import versions as versions_mod
from .account import Credentials
from .config import Pair
from .log import complain
from .pair_status import Status
from .rclone import MODIFY_WINDOW_NS, Outcome, koofr_env, no_window
from .storage import Paths

if TYPE_CHECKING:
    from .engine import PairRuntime

TRASH_TTL_S = 5 * 60            # Koofr's trash read once serves this long (it is read whole: 87 pages took 78 s)
TRASH_TRIES = 3                 # a page that times out is asked again, this many times in all
TRASH_RETRY_S = 2


def gone_message(gone: str) -> str:
    """What a side with nothing left means (PairRuntime.gone)."""
    return {
        "koofr-gone": _("The folder is no longer on Koofr: deleted or moved there. The files here are untouched."),
        "koofr-empty": _("The folder on Koofr is empty: everything in it was deleted there. "
                         "The files here are untouched."),
        "here-empty": _("The folder on this computer is empty: everything in it was deleted or moved. "
                        "The files on Koofr are untouched."),
    }[gone]


@dataclass
class TrashRead:
    """Koofr's trash as last read, shared by every dialog: Koofr cannot
    give the trash of one folder, only the whole account's, page by page."""
    entries: list = field(default_factory=list)
    read_at: float = 0.0            # time.time() of the last complete reading
    loading: bool = False
    error: str = ""
    generation: int = 0             # a reading superseded (signed out, stopped) is ignored
    listeners: list = field(default_factory=list)   # listener(entries, done, error)
    cursor: str | None = None       # first page not yet delivered to the main loop
    resumable: bool = False
    paused_at: float = 0.0          # when a stopped or failed reading became resumable
    invalidated: bool = False
    cancelled: threading.Event = field(default_factory=threading.Event)


class TrashService:
    """Engine's methods for Koofr's trash and the copies kept here."""

    # -- Koofr's trash ---------------------------------------------------------------------

    def trash_entries(self, listener: Callable[[list, bool, str], None]) -> Callable[[], None]:
        """Koofr's trash (trash.Entry, newest first), for `listener(entries,
        done, error)` on the main loop: at once with a reading less than
        TRASH_TTL_S old, else page by page as it is read (done=False) and
        once more at the end. A page that times out is asked again. Returns
        a function that stops the calls (a dialog closed). The last listener
        leaving stops further requests; retry resumes at the unread page."""
        state = self.trash_read
        active = True

        def deliver(entries, done, error):
            nonlocal active
            if not active:
                return False
            if done:
                active = False
                if deliver in state.listeners:
                    state.listeners.remove(deliver)
            listener(entries, done, error)
            return False

        def stop():
            nonlocal active
            active = False
            if deliver in state.listeners:
                state.listeners.remove(deliver)
            if state.loading and not state.listeners:
                self._stop_trash_read(state)

        if self.creds is None:
            GLib.idle_add(deliver, [], True, _("Sign in to Koofr first."))
            return stop
        state.listeners.append(deliver)
        fresh = not state.loading and not state.error and time.time() - state.read_at < TRASH_TTL_S
        if fresh:
            def cached():
                if not active or self.trash_read is not state:
                    return False
                if state.read_at:
                    deliver(list(state.entries), True, "")
                elif not state.loading:
                    self._read_trash()       # invalidated before the cached callback ran
                else:
                    deliver(list(state.entries), False, "")
                return False
            GLib.idle_add(cached)
        elif state.loading:
            GLib.idle_add(lambda: deliver(list(state.entries), False, "")
                          if deliver in state.listeners else False)
        else:
            self._read_trash()
        return stop

    @staticmethod
    def _stop_trash_read(state: TrashRead) -> None:
        state.cancelled.set()
        state.generation += 1
        state.loading = False
        state.paused_at = time.time()

    def invalidate_trash(self) -> None:
        """The trash changed (a restore, a sync that deleted on Koofr): the
        next look reads it again."""
        self.trash_read.read_at = 0.0
        self.trash_read.resumable = False
        self.trash_read.invalidated = True

    def _read_trash(self) -> None:
        state = self.trash_read
        state.generation += 1
        generation = state.generation
        if state.resumable and time.time() - state.paused_at > TRASH_TTL_S:
            state.resumable = False      # too old to continue: the newest deletions would be missed
        if not state.resumable:
            state.entries, state.cursor = [], None
        state.loading, state.error, state.read_at = True, "", 0.0
        state.resumable, state.invalidated = True, False
        cancelled = state.cancelled = threading.Event()
        api = self.koofr_trash(self.creds)

        def tell(entries, done, error):
            for listener in list(state.listeners):
                try:
                    listener(entries, done, error)
                except Exception as e:      # one dialog's trouble must not stop the others
                    complain("showing Koofr's trash", e)

        def page(found: list, cursor: str | None) -> bool:
            if state.generation == generation:
                state.entries.extend(found)
                state.cursor = cursor
                if not cursor:
                    return finished("")    # last page and completion are one main-loop update
                tell(list(state.entries), False, "")
            return False

        def retrying() -> bool:
            if state.generation == generation:
                tell(list(state.entries), False, _("Koofr is taking longer to respond. Retrying…"))
            return False

        def finished(error: str) -> bool:
            if state.generation != generation:
                return False
            if state.invalidated:
                error = _("The trash changed during the search. Search again to refresh the results.")
            state.loading, state.error = False, error
            state.resumable = bool(error) and not state.invalidated
            state.paused_at = time.time()
            if not error:
                state.read_at = time.time()
            tell(list(state.entries), True, error)
            return False

        def initial() -> bool:
            if state.generation == generation and state.loading:
                tell(list(state.entries), False, "")
            return False

        GLib.idle_add(initial)       # kept pages are visible even while the next request waits

        def work():
            cursor = state.cursor
            try:
                for _page in range(trash_mod.MAX_PAGES):
                    for attempt in range(TRASH_TRIES):
                        if cancelled.is_set():
                            return
                        try:
                            entries, cursor_next = api.page(cursor)
                            break
                        except Exception:
                            if cancelled.is_set():
                                return
                            if attempt == TRASH_TRIES - 1:
                                raise
                            GLib.idle_add(retrying)
                            if cancelled.wait(TRASH_RETRY_S):
                                return
                    if cancelled.is_set():
                        return
                    if not entries or cursor_next == cursor:
                        cursor_next = None       # the end of the list, however Koofr says it (an empty page, a cursor that does not move)
                    GLib.idle_add(page, entries, cursor_next)
                    if not cursor_next:
                        return              # the last page delivers completion atomically
                    cursor = cursor_next
                else:
                    raise ValueError(_("The trash is large. Continue searching to read the remaining files."))
            except Exception as e:          # shown to the user, with what was read so far
                error = str(e)
            GLib.idle_add(finished, error)
        threading.Thread(target=work, name="koofr-trash", daemon=True).start()

    def restore_from_trash(self, pair_id: str, entries: list, progress: Callable[[int, int], None],
                           done: Callable[[trash_mod.Result | None, int, str], None]) -> bool:
        """Bring back from Koofr's trash the chosen files of this folder, with
        no run of the folder meanwhile. Then: the folders that were in the
        last listing and are empty are made again on Koofr (the trash does not
        hold folders), and, since Koofr gives every restored file today's
        date and sets a date only on upload, the files identical to this
        computer's (same size, unchanged here) get Koofr's new date in both
        of bisync's listings: the next run sees them changed here and uploads
        them again with their own date, and both listings agree at the end
        (bisync checks it). `done(result, reuploads, error)`. False when the
        folder is busy."""
        pair, rt = self.cfg.pair(pair_id), self.runtime.get(pair_id)
        if pair is None or rt is None or self.creds is None or not entries:
            return False
        if ((rt.task is not None and not rt.task.dry_run) or rt.restoring
                or any(t.pair_id == pair_id and not t.dry_run for t in self.queue)):
            return False
        self.cancel_preview(pair_id)        # a preview or verification under way changes nothing: it yields
        rt.restoring = True
        rt.preview = None
        self._set_status(pair, rt, Status.SYNCING, _("Restoring from Koofr's trash…"))
        api, creds, paths, rclone = self.koofr_trash(self.creds), self.creds, self.paths, self.rclone
        koofr_root = jobs.remote_root(pair, self.dev_remote)
        root = pair.remote.rstrip("/")
        cancelled = threading.Event()
        rt.restore_cancel = cancelled

        def tell(n, total):
            GLib.idle_add(lambda: progress(n, total) and False)
            message = _("Restoring from Koofr's trash: {n} of {total}").format(n=count(n), total=count(total))
            GLib.idle_add(lambda: self._restore_message(pair_id, message) and False)

        def work():
            reuploads, error = 0, ""
            try:
                result = trash_mod.restore(api, entries, tell, cancelled.is_set)
                if not result.cancelled and pair.initialized:
                    reuploads = self._after_restore(pair, root, entries, rclone, creds, paths, koofr_root)
            except Exception as e:      # shown to the user
                result, error = None, str(e)
            GLib.idle_add(lambda: self._restore_done(pair_id, result, reuploads, error, done) and False)
        threading.Thread(target=work, name=f"restore-{pair_id}", daemon=True).start()
        return True

    def cancel_restore(self, pair_id: str) -> None:
        rt = self.runtime.get(pair_id)
        cancel = rt.restore_cancel if rt else None
        if cancel is not None:
            cancel.set()

    def _restore_message(self, pair_id: str, message: str) -> None:
        pair, rt = self.cfg.pair(pair_id), self.runtime.get(pair_id)
        if pair is not None and rt is not None and rt.restoring:
            self._set_status(pair, rt, Status.SYNCING, message)

    def _after_restore(self, pair: Pair, root: str, entries: list, rclone: str, creds: Credentials,
                       paths: Paths, remote: str) -> int:
        """(In the restore's thread.) Empty folders made again, dates set for
        the upload that puts them back: how many files will go up again."""
        workdir = paths.workdir(pair.id)
        lst1, lst2 = listings.find(workdir, 1), listings.find(workdir, 2)
        if lst1 is None or lst2 is None:
            return 0
        before = {e.path: e for e in listings.load(workdir, 2) or []}
        here = {e.path: e for e in listings.load(workdir, 1) or []}
        env = koofr_env(creds.user, creds.obscured)
        listed = subprocess.run([rclone, "lsjson", "-R", "--hash", remote, "--config", str(paths.rclone_config),
                                 "--checkers", "16"], env=env, capture_output=True, text=True, timeout=3600,
                                **no_window())
        if listed.returncode != 0:
            raise OSError(_("Koofr could not be listed after the restore: {error}").format(
                error=(listed.stderr.strip().splitlines() or ["?"])[-1]))
        now = {f["Path"]: f for f in json.loads(listed.stdout or "[]")}
        # the folders of the last listing that are not on Koofr any more, empty there
        for rel, entry in before.items():
            if entry.is_dir and rel not in now and os.path.isdir(os.path.join(pair.local, rel)):
                subprocess.run([rclone, "mkdir", f"{remote.rstrip('/')}/{rel}", "--config", str(paths.rclone_config)],
                               env=env, capture_output=True, timeout=120, **no_window())
        times = {}
        for e in entries:
            rel = e.path[len(root) + 1:] if root else e.path.lstrip("/")
            was, mine, there = before.get(rel), here.get(rel), now.get(rel)
            if was is None or mine is None or there is None or was.is_dir or there.get("IsDir"):
                continue
            # the same file still, by size, by the date this computer's listing
            # has for it (within Koofr's millisecond) and by Koofr's own md5 of
            # the restored copy: otherwise bisync settles it, with its backups
            local = os.path.join(pair.local, rel)
            try:
                st = os.stat(local)
            except OSError:
                continue
            known = listings.modtime_ns(mine.modtime)
            md5 = (there.get("Hashes") or {}).get("md5", "")
            # the content, where the listing knows a hash: Koofr's listings do,
            # a local "Koofr" of the tests does not ("-")
            same_content = was.hash == "-" or (bool(md5) and was.hash == f"md5:{md5}")
            if (st.st_size == mine.size == was.size == there.get("Size") and same_content
                    and known is not None and abs(st.st_mtime_ns - known) <= MODIFY_WINDOW_NS):
                times[rel] = listings.bisync_time(there["ModTime"])
        if times:
            listings.retime(lst2, times)
            listings.retime(lst1, times)
        return len(times)

    def _restore_done(self, pair_id: str, result, reuploads: int, error: str, done) -> None:
        self.invalidate_trash()             # what came back left the trash
        pair, rt = self.cfg.pair(pair_id), self.runtime.get(pair_id)
        if rt is not None:
            rt.restoring = False
            rt.restore_cancel = None
        if pair is not None and rt is not None:
            if rt.gone and not error and result is not None and result.restored:
                rt.gone, rt.status = "", Status.PENDING     # the folder is back on Koofr: sync again
            self._set_status(pair, rt, self._idle_status(pair, rt))
            self.invalidate_preview(pair_id)
            if not error:
                self.request_sync(pair_id, "manual")        # the uploads that put the dates back
        done(result, reuploads, error)
        GLib.idle_add(self._next)

    # -- the copies kept here (versions.py) --------------------------------------------

    def prune_now(self, plan=None) -> None:
        """A daily cleanup, or just the groups reviewed when shortening retention."""
        threading.Thread(target=self._prune_backups, args=(plan,), name="prune-backups", daemon=True).start()

    def refresh_versions(self, pair_id: str, then: Callable[[], None] | None = None) -> None:
        """Read the pair's kept copies again, in a thread (a stat walk of
        its backups); `versions-changed` when they are in."""
        pair = self.cfg.pair(pair_id)
        if pair is None:
            return
        paths = self.paths

        def work():
            try:
                found = versions_mod.scan(paths, pair)
            except Exception as e:      # said; the old index stays
                complain(f"reading the kept copies of {pair.name}", e)
                return
            GLib.idle_add(done, found)

        def done(found) -> bool:
            if self.cfg.pair(pair_id) is pair:
                self.versions[pair_id] = versions_mod.Index(pair, found)
                self.emit("versions-changed", pair_id)
            if then is not None:
                then()
            return False
        threading.Thread(target=work, name=f"versions-{pair_id}", daemon=True).start()

    def versions_index(self, pair_id: str) -> versions_mod.Index:
        """The pair's kept copies as last read (empty before the first
        reading, or for a pair that is gone)."""
        pair = self.cfg.pair(pair_id) or Pair("", "", "")
        return self.versions.get(pair_id) or versions_mod.Index(pair)

    def restore_version(self, pair_id: str, version_id: str, mode: str,
                        done: Callable[[str, str], None]) -> None:
        """Put a kept copy back ("copy": next to the file under a readable
        name; "replace": in its place, the file there now kept aside first),
        in a thread: a copy of gigabytes would stop the window. `done(rel,
        error)` on the main loop: the relative path written, or why not.
        The next sync uploads it: asked for at once. Refused while a run of
        the pair is in progress, as resolving a conflict is: rclone may have
        the file open (on Windows it cannot then be moved aside), and the
        run's listing would not know what the restore wrote; and no run of
        the pair starts while it copies."""
        pair, rt = self.cfg.pair(pair_id), self.runtime.get(pair_id)

        def refuse(error: str) -> None:
            GLib.idle_add(lambda: done("", error) and False)
        if pair is None or rt is None:
            return refuse(_("This folder is no longer synced."))
        if (rt.task is not None and not rt.task.dry_run) or rt.restoring or rt.copying_back:
            return refuse(_("Wait for the current sync to finish."))
        version = self.versions_index(pair_id).by_id(version_id)
        if version is None:
            return refuse("no such version")
        rt.copying_back = True
        language = self.cfg.conflict_language

        def work() -> None:
            try:
                rel, error = versions_mod.restore(self.paths, pair, version, mode, language), ""
            except (OSError, ValueError) as e:
                rel, error = "", str(e)
            GLib.idle_add(lambda: finished(rel, error) and False)

        def finished(rel: str, error: str) -> None:
            rt.copying_back = False
            if not error and self.cfg.pair(pair_id) is not None:
                self.refresh_versions(pair_id)
                self.invalidate_preview(pair_id)
                self.request_sync(pair_id, "restored")
            done(rel, error)
            GLib.idle_add(self._next)       # what waited for the copy
        threading.Thread(target=work, name=f"restore-version-{pair_id}", daemon=True).start()

    def _keep_discarded(self, pair: Pair, original: str) -> Callable[[str], None]:
        """Where the copy not kept of a resolved conflict goes: among the
        folder's kept copies, under the file's own name, reason "conflict"."""
        if self.trash is not None:
            return self.trash

        def keep(path: str) -> None:
            versions_mod.keep_aside(self.paths, pair, original, "conflict", source=path)
        return keep

    def _record_run(self, pair: Pair, run: str, deleted: list[str], realigned: bool) -> None:
        """After a real run: the manifest of what it kept (in a thread), then
        the index again."""
        paths = self.paths

        def work():
            try:
                versions_mod.record_run(paths, pair, run, deleted, realigned)
            except Exception as e:
                complain(f"writing the manifest of {pair.name}", e)
            GLib.idle_add(lambda: self.refresh_versions(pair.id) and False)
        threading.Thread(target=work, name=f"manifest-{pair.id}", daemon=True).start()

    def _prune_backups(self, plan=None) -> bool:
        approved = None if plan is None else frozenset(plan.runs)
        try:
            ids = jobs.backup_pairs(self.paths) if plan is None else {run.pair_id for run in approved}
        except OSError:
            ids = []
        for pair_id in ids:
            if plan is not None and self.cfg.backup_days != plan.days:
                return False
            try:
                days = plan.days if plan is not None else self.cfg.backup_days
                if jobs.prune_backups(self.paths, pair_id, days, approved=approved) and self.cfg.pair(pair_id):
                    GLib.idle_add(lambda pid=pair_id: self.refresh_versions(pid) and False)
                if plan is None and self.cfg.pair(pair_id) is None:
                    self.paths.backup_dir(pair_id).rmdir()      # only once empty
            except (OSError, ValueError):
                pass
        if plan is not None:
            return True
        # rclone's fragments of downloads cut short (a crash, a kill), a day old
        for pair in list(self.cfg.pairs):
            try:
                jobs.remove_stale_partials(pair, jobs.excluded_for(self.paths, pair))
            except Exception as e:      # said; tried again tomorrow
                complain(f"removing rclone's leftovers in {pair.name}", e)
        return True

    # -- a side with nothing left (its ways back: the trash, an upload) -------------------

    def _side_gone(self, pair: Pair, rt: PairRuntime, outcome: Outcome) -> None:
        """bisync stopped because one side has nothing at all: it will not
        empty the other one, and a repair could not help. Here: say which
        side. On Koofr: whether the folder is still there, asked in a thread."""
        if outcome.empty_side == "Path1":
            self._set_gone(pair.id, "here-empty")
            return
        self._set_gone(pair.id, "koofr-empty")          # until Koofr answers
        rclone, creds, paths = self.rclone, self.creds, self.paths
        koofr_root = jobs.remote_root(pair, self.dev_remote)
        if rclone is None or creds is None:
            return

        def work():
            exists = jobs.koofr_folder_exists(rclone, koofr_env(creds.user, creds.obscured), paths, pair, koofr_root)
            if exists is False:
                GLib.idle_add(lambda: self._set_gone(pair.id, "koofr-gone", tell=False) and False)
        threading.Thread(target=work, name=f"gone-{pair.id}", daemon=True).start()

    def _set_gone(self, pair_id: str, gone: str, tell: bool = True) -> None:
        pair, rt = self.cfg.pair(pair_id), self.runtime.get(pair_id)
        if pair is None or rt is None or rt.run is not None:
            return
        rt.gone = gone
        message = gone_message(gone)
        self._set_status(pair, rt, Status.NEEDS_REPAIR, message)
        if tell:
            self.emit("attention", pair.id, "gone", message)

    def make_koofr_folder(self, pair_id: str, done: Callable[[str], None]) -> None:
        """The folder gone from Koofr made again there, empty, so that this
        computer's files can go up with a repair (its preview first)."""
        pair = self.cfg.pair(pair_id)
        if pair is None or self.rclone is None or self.creds is None:
            GLib.idle_add(lambda: done(_("Sign in to Koofr first.")) and False)
            return
        rclone, creds, paths = self.rclone, self.creds, self.paths
        koofr_root = jobs.remote_root(pair, self.dev_remote)

        def work():
            error = jobs.make_koofr_folder(rclone, koofr_env(creds.user, creds.obscured), paths, pair, koofr_root)

            def finished():
                if not error:
                    self._set_gone(pair_id, "koofr-empty", tell=False)
                done(error)
            GLib.idle_add(lambda: finished() and False)
        threading.Thread(target=work, name=f"mkdir-{pair_id}", daemon=True).start()
