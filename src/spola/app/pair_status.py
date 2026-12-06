"""The status of a synced folder, the most serious first. Its own module:
the engine and its parts (trash_service.py, conflict_service.py) all need
it; app/engine.py gives it on as engine.Status."""

import enum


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
