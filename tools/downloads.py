#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Downloads for the source collection, in one place: every tool that fetches
an archive from a fixed origin (MSYS2, PyPI, a project's release) uses fetch().

A file is downloaded once, under a temporary name, then put in place; a few
attempts survive a network that drops; a checksum, when known, is checked
every time, also on a file already there. Two callers asking for the same file
at the same time (two MSYS2 components built from one source package) wait
for each other instead of writing the same temporary file.
"""

from __future__ import annotations

import shutil
import threading
import time
from pathlib import Path
from urllib.request import Request, urlopen

from package_inventory import sha256

CHUNK = 1 << 20
ATTEMPTS = 3

_LOCKS: dict[Path, threading.Lock] = {}
_LOCKS_GUARD = threading.Lock()


def _lock(target):
    with _LOCKS_GUARD:
        return _LOCKS.setdefault(Path(target).resolve(), threading.Lock())


def fetch(url, target, checksum=None):
    """target, downloaded from url if it is not there yet; checked against
    checksum (SHA-256, lower case) when one is given."""
    target = Path(target)
    with _lock(target):
        if not target.exists():
            part = target.with_name(target.name + ".part")
            for attempt in range(1, ATTEMPTS + 1):
                try:
                    request = Request(url, headers={"User-Agent": "source-collection"})
                    with urlopen(request, timeout=300) as response, part.open("wb") as output:
                        shutil.copyfileobj(response, output, CHUNK)
                    break
                except OSError:
                    part.unlink(missing_ok=True)
                    if attempt == ATTEMPTS:
                        raise
                    time.sleep(5 * attempt)
            part.replace(target)
        if checksum is not None and sha256(target) != checksum.lower():
            raise ValueError(f"download checksum differs: {target.name}")
        return target
