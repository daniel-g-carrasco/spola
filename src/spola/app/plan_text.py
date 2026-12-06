"""What a run does, in the user's words, for the window's preview and for
the command line alike: the kinds of change of a plan (rclone.Plan), in the
order they are shown, and the public links the run would remove on Koofr
(jobs.LinkAtRisk). One text each, so the two never say it differently."""

from __future__ import annotations

from dataclasses import dataclass

from spola.i18n import _, count, ngettext


@dataclass(frozen=True)
class Section:
    """One kind of change of a plan: `kind` is its field of the plan
    ("upload", "moved_remote"...), `items` its paths, or (from, to) pairs
    for the moves; `on_koofr`: the file is only on Koofr for now, so it is
    shown there; `side`: the listing it belongs to (0 this computer, 1
    Koofr), for how much of a folder it touches."""
    kind: str
    items: list
    title: str
    on_koofr: bool = False
    side: int = 0
    moves: bool = False


def sections(plan) -> list[Section]:
    """Every kind of change of `plan`, empty ones too, in the preview's order."""
    return [
        Section("upload", plan.upload, _("Copied to Koofr")),
        Section("download", plan.download, _("Copied to this computer"), on_koofr=True, side=1),
        Section("moved_remote", plan.moved_remote, _("Moved or renamed here: moved the same way on Koofr"),
                moves=True),
        Section("moved_local", plan.moved_local, _("Moved or renamed on Koofr: moved the same way here"),
                side=1, moves=True),
        Section("replace_local", plan.replace_local,
                _("Replaced here by the newer Koofr version (the old one goes to the backup)")),
        Section("delete_local", plan.delete_local, _("Deleted here (moved to Spola's backup)")),
        Section("delete_remote", plan.delete_remote, _("Deleted on Koofr"), on_koofr=True, side=1),
        Section("conflicts", plan.conflicts, _("Changed on both sides: both versions are kept")),
        Section("refused", plan.refused, _("Left out: Koofr does not accept these names (rename them to sync them)")),
    ]


def nothing_to_do() -> str:
    return _("Nothing to do: the two folders already match.")


def links_title() -> str:
    return _("Public Links That Stop Working")


def links_explanation() -> str:
    return _("Koofr removes a public link together with the file or folder it points to. "
             "A new link has a different address: whoever has the old one needs the new one.")


def opened(n: int) -> str:
    """How often a public link was opened (a link at risk, a link shared)."""
    return ngettext("Opened {n} time", "Opened {n} times", n).format(n=count(n))


def link_successor(risk) -> str:
    """Where the files of a link seem to be now, "" when nobody knows."""
    if not risk.successor:
        return ""
    return _("Its files seem to be in “{folder}” now: after the sync, share that folder again.").format(
        folder=risk.successor)
