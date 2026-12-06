"""The files that are not synced as they are, a part of the engine (Engine
inherits ConflictService): the conflicts (a file changed on both sides,
kept twice), resolved by hand, all at once or by the folder's rule, and the
names Koofr refuses, held against the disk and renamed. Both are local
file operations that the next run carries to Koofr, refused while a run of
the folder is in progress. The state stays the engine's (each pair's
PairRuntime); the methods are the engine's, here in a file of their own
(maintenance audit of 2026-12-06, MN-16)."""

from __future__ import annotations

import os
from typing import TYPE_CHECKING

from spola.core.states import ancestors_and_self
from spola.i18n import _, ngettext
from . import conflicts as conflicts_mod
from .config import Pair
from .pair_status import Status

if TYPE_CHECKING:
    from .engine import PairRuntime


class ConflictService:
    """Engine's methods for the conflicts and the names Koofr refuses."""

    # -- conflicts ------------------------------------------------------------------------

    def conflicts(self, pair_id: str) -> list[conflicts_mod.Conflict]:
        pair, rt = self.cfg.pair(pair_id), self.runtime.get(pair_id)
        if pair is None or rt is None:
            return []
        return conflicts_mod.group(rt.conflicts, pair.local)

    def resolve_conflict(self, pair_id: str, conflict: conflicts_mod.Conflict, choice: str) -> None:
        """Local file operations only; the next run carries them to Koofr.
        Refused while a run of the pair is in progress."""
        pair, rt = self.cfg.pair(pair_id), self.runtime.get(pair_id)
        if pair is None or rt is None:
            return
        self._check_not_syncing(rt)
        conflicts_mod.resolve(pair.local, conflict, choice, trash=self._keep_discarded(pair, conflict.original),
                              pair=pair)
        self._forget_conflicts(pair, rt, {c.path for c in conflict.copies})
        self.refresh_versions(pair.id)
        self.request_sync(pair_id, "conflict-resolved")

    def resolve_conflicts(self, pair_id: str, decisions: list[conflicts_mod.Decision]) -> tuple[int, list[str]]:
        """Many at once (Resolve All): the decided ones, then one sync for
        them all. Returns how many were resolved, and why the others were not."""
        pair, rt = self.cfg.pair(pair_id), self.runtime.get(pair_id)
        if pair is None or rt is None:
            return 0, []
        self._check_not_syncing(rt)
        done, errors = self._resolve_decided(pair, rt, decisions)
        if done:
            self.request_sync(pair_id, "conflict-resolved")
        return done, errors

    def conflict_rule(self, pair: Pair) -> str:
        """The folder's own rule for new conflicts, or the general one."""
        rule = pair.conflict_rule or self.cfg.conflict_rule
        return rule if rule in conflicts_mod.RULES else conflicts_mod.ASK

    def _new_conflicts(self, pair: Pair, rt: PairRuntime, originals: list[str]) -> None:
        """Conflicts a run just found: the folder's rule, if any, resolves
        what it can (the latest conflict of each file only), the user hears
        about what is left."""
        new, done = set(originals), 0
        rule = self.conflict_rule(pair)
        if rule != conflicts_mod.ASK:
            latest = {c.original: c for c in self.conflicts(pair.id) if c.original in new}
            done, _errors = self._resolve_decided(pair, rt, [conflicts_mod.decide(c, rule) for c in latest.values()])
            if done:
                self.emit("attention", pair.id, "resolved",
                          ngettext("{n} conflict resolved: both versions are kept, renamed.",
                                   "{n} conflicts resolved: both versions are kept, renamed.", done).format(n=done)
                          if rule == conflicts_mod.BOTH else
                          ngettext("{n} conflict resolved by the folder's rule: the version not kept is among the "
                                   "folder's kept copies.",
                                   "{n} conflicts resolved by the folder's rule: the versions not kept are among the "
                                   "folder's kept copies.", done).format(n=done))
                self.request_sync(pair.id, "conflict-resolved")
        left = len(new) - done
        if left > 0:
            self.emit("attention", pair.id, "conflicts",
                      ngettext("{n} file was changed both here and on Koofr: both versions are kept.",
                               "{n} files were changed both here and on Koofr: both versions are kept.",
                               left).format(n=left))

    def _resolve_decided(self, pair: Pair, rt: PairRuntime,
                         decisions: list[conflicts_mod.Decision]) -> tuple[int, list[str]]:
        done, errors, gone = 0, [], set()
        for decision in decisions:
            if decision.choice is None:
                continue
            try:
                conflicts_mod.resolve(pair.local, decision.conflict, decision.choice,
                                      trash=self._keep_discarded(pair, decision.conflict.original), pair=pair)
            except (conflicts_mod.ResolveError, OSError) as e:
                errors.append(f"{decision.conflict.original}: {e}")
                continue
            done += 1
            gone |= {c.path for c in decision.conflict.copies}
        if gone:
            self._forget_conflicts(pair, rt, gone)
            self.refresh_versions(pair.id)
        return done, errors

    def _forget_conflicts(self, pair: Pair, rt: PairRuntime, gone: set[str]) -> None:
        self.invalidate_preview(pair.id)
        rt.conflicts = [p for p in rt.conflicts if p not in gone]
        rt.states.conflicts = set(rt.conflicts)
        self.emit("root-changed", pair.id)
        if rt.run is None:
            self._set_status(pair, rt, self._idle_status(pair, rt))

    def _check_not_syncing(self, rt: PairRuntime) -> None:
        if rt.run is not None and not (rt.task and rt.task.dry_run):
            raise conflicts_mod.ResolveError(_("Wait for the current sync to finish."))

    # -- names Koofr refuses ---------------------------------------------------------------

    def rename_refused(self, pair_id: str, renames: list[tuple[str, str]]) -> tuple[int, list[str]]:
        """Give the files Koofr refuses a name it accepts (local renames, as
        planned by preflight.rename_plan): the next run syncs them. Returns how
        many were renamed, and why the others were not."""
        pair, rt = self.cfg.pair(pair_id), self.runtime.get(pair_id)
        if pair is None or rt is None:
            return 0, []
        self._check_not_syncing(rt)
        from .preflight import check_write_target
        done: set[str] = set()
        errors: list[str] = []
        for old, new in renames:
            src, dst = os.path.join(pair.local, old), os.path.join(pair.local, new)
            # the folder, or one on the way, replaced since the list was made
            # (a link, another drive): nothing renamed outside the pair
            problems = check_write_target(pair, old) or check_write_target(pair, new)
            if problems:
                errors.append(problems[0].message)
            elif not os.path.lexists(src):
                errors.append(_("“{name}” is no longer there.").format(name=old))
            elif os.path.lexists(dst):
                errors.append(_("A file named “{name}” exists now: rename it first.").format(name=new))
            else:
                try:
                    os.rename(src, dst)
                    done.add(old)
                except OSError as e:
                    errors.append(f"{old}: {e.strerror or e}")
        if done:
            self.invalidate_preview(pair_id)
            rt.refused = [r for r in rt.refused if r.path not in done]
            rt.pending_refused = [r for r in rt.pending_refused if r.path not in done]
            rt.states.refused = {r.path for r in rt.refused}
            self.emit("root-changed", pair_id)
            if rt.run is None:
                self._set_status(pair, rt, self._idle_status(pair, rt))
            if pair.initialized:
                self.request_sync(pair_id, "renamed")
        return len(done), errors

    def recheck_refused(self, pair_id: str) -> int:
        """The names Koofr refuses, held against the disk (when the user
        looks at them): a file renamed or deleted while nobody watched, or
        in a folder now left out, leaves the list at once, and a run follows
        to sync what took its place. Returns how many left the list."""
        pair, rt = self.cfg.pair(pair_id), self.runtime.get(pair_id)
        if pair is None or rt is None or not rt.refused:
            return 0
        dropped = self._drop_refused(pair, rt, lambda r: (
            not os.path.lexists(os.path.join(pair.local, r.path))
            or rt.states.excluded(r.path + ("/" if r.is_dir else ""))))
        if dropped and pair.initialized:
            self.invalidate_preview(pair_id)
            self.request_sync(pair_id, "recheck")
        return dropped

    def _drop_refused(self, pair: Pair, rt: PairRuntime, gone) -> int:
        """Take out of the list of the names Koofr refuses the ones `gone`
        says are no longer a matter (not there any more, left out by the
        filters): the list follows the disk, not the last run. Returns how
        many left it."""
        dropped = {r.path for r in rt.refused if gone(r)}
        if not dropped:
            return 0
        rt.refused = [r for r in rt.refused if r.path not in dropped]
        rt.pending_refused = [r for r in rt.pending_refused if r.path not in dropped]
        rt.states.refused = {r.path for r in rt.refused}
        changed = set()
        for path in dropped:
            changed.update(ancestors_and_self(path))
        self.emit("paths-changed", pair.id, sorted(changed))
        if rt.run is None and rt.status is Status.SKIPPED:
            self._set_status(pair, rt, self._idle_status(pair, rt))
        else:
            self.emit("pair-changed", pair.id)
        return len(dropped)
