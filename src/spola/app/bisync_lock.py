"""bisync's own lock file, in the pair's workdir: the one place that reads it.

bisync writes it at the start of a run and removes it at the end; a live run
renews it every minute (--max-lock 2m in rclone.bisync_args), so it expires
two minutes after its last renewal. A run that ends abruptly (killed, the
session closed, a crash) leaves it behind, and the next run fails on it
("prior lock file found") until it expires. The file is JSON:
{"Session": ..., "PID": "1057", "TimeRenewed": ..., "TimeExpires": ...},
times as Go writes them (local, nanoseconds).
"""

from __future__ import annotations

import datetime
import json
import re
import time
from pathlib import Path

from .log import complain

SUFFIX = ".lck"
# the lock of a run that ended abruptly expires at most this long after it is
# found (renewed every minute, valid two): waited for, not failed on
WAIT_MAX_S = 150


def _read(lock: Path) -> dict | None:
    try:
        found = json.loads(lock.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return found if isinstance(found, dict) else None


def _when(text) -> float | None:
    try:
        # Go writes nanoseconds: Python reads at most microseconds
        text = re.sub(r"(\.\d{6})\d+", r"\1", str(text).replace("Z", "+00:00"))
        return datetime.datetime.fromisoformat(text).timestamp()
    except ValueError:
        return None


def expires(workdir: Path, now: float | None = None) -> float | None:
    """When the lock in `workdir` expires (epoch seconds), if it is still
    valid; None when there is none, it expired, or it cannot be read (then
    bisync itself decides)."""
    now = time.time() if now is None else now
    for lock in workdir.glob("*" + SUFFIX):
        found = _read(lock)
        when = _when(found.get("TimeExpires")) if found else None
        if when is not None and when > now:
            return when
    return None


def remove_dead(workdir: Path, pid: int) -> bool:
    """The lock left by the rclone process `pid`, which has ended (reaped:
    nothing can renew it any more), removed so that the next run does not
    fail on it. A lock that names another process is left alone. True when
    one was removed."""
    removed = False
    for lock in workdir.glob("*" + SUFFIX):
        found = _read(lock)
        if found is None or str(found.get("PID", "")) != str(pid):
            continue
        try:
            lock.unlink()
            removed = True
        except FileNotFoundError:
            pass
        except OSError as e:
            complain("removing the lock of an ended run", e)
    return removed
