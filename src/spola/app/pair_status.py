"""The status of a synced folder, the most serious first. Its own module:
the engine and its parts (trash_service.py, conflict_service.py) all need
it; app/engine.py gives it on as engine.Status."""

import enum

from spola.i18n import _


class Status(enum.IntEnum):
    """Most serious first: the overall status is the minimum over pairs."""
    NEEDS_REPAIR = 0
    NEEDS_CONFIRMATION = 1
    ERROR = 2
    CONFLICTS = 3
    SKIPPED = 4          # synced, but some files are left out (names Koofr refuses)
    SYNCING = 5
    PENDING = 6
    NEEDS_SETUP = 7
    PAUSED = 8
    OK = 9


def status_text(status: Status) -> str:
    return {
        Status.OK: _("Up to date"),
        Status.SYNCING: _("Syncing"),
        Status.PENDING: _("Changes waiting to be synced"),
        Status.PAUSED: _("Paused"),
        Status.NEEDS_SETUP: _("First alignment to confirm"),
        Status.ERROR: _("Error"),
        Status.NEEDS_REPAIR: _("Needs repair"),
        Status.NEEDS_CONFIRMATION: _("Waiting for your confirmation"),
        Status.CONFLICTS: _("Conflicts to check"),
        Status.SKIPPED: _("Some files cannot be synced"),
    }[status]
