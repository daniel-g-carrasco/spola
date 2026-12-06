#!/usr/bin/env python3
"""The rclone that Spola ships, against the published advisories.

    python3 tools/check_rclone_advisories.py

The version is read where it is pinned: the tests (test.yml), the Windows
build (windows.yml) and the Flatpak manifest. The three must agree, with
the download addresses written for that version (pins() below, which
tests/test_rclone_pins.py asks too).

Two sources, because neither sees everything: OSV, and the advisories of
rclone's own repository on GitHub. The second are not always in GitHub's
global database (so not in OSV or Dependabot either): on 06/12/2026 seven
of them covered 1.75.2 and OSV knew none.

A version is affected when it lies in an advisory's range and below the
version the advisory names as patched: some ranges are written loosely
(GHSA-66qv-66mg-9h74 says "<= 1.76.0", fixed in 1.76.0; GHSA-r5wv-vqqh-2r9c
">= 1.59.0", fixed in 1.76.0). A range that cannot be read is judged by its
patched version alone; with neither, the advisory is printed for a person
to read, and the check fails.

GITHUB_TOKEN, when set, is sent to GitHub (read-only use: fewer limits);
without it the public API is asked all the same.

Exit codes: 0 nothing applies, 1 an advisory applies (or one to read by
hand), 2 the check could not be made.
"""

from __future__ import annotations

import json
import os
import re
import sys
from pathlib import Path
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parents[1]
MODULE = "github.com/rclone/rclone"
QUERY_URL = "https://api.osv.dev/v1/query"
GITHUB_API = "https://api.github.com/repos/rclone/rclone"
ADVISORIES_URL = f"{GITHUB_API}/security-advisories?per_page=100"
LATEST_URL = f"{GITHUB_API}/releases/latest"
MAX_PAGES = 20
LIMIT = 10_000_000          # bytes read from one answer

TEST_WORKFLOW = ".github/workflows/test.yml"
WINDOWS_WORKFLOW = ".github/workflows/windows.yml"
MANIFEST = "build-aux/flatpak/io.github.daniel_g_carrasco.spola.yaml"
_VERSION = r"[0-9]+\.[0-9]+\.[0-9]+"
_SHA256 = r"[0-9a-f]{64}"
_DOWNLOAD = "https://github.com/rclone/rclone/releases/download/"


# ---- the pinned version ----------------------------------------------------

def _one(pattern: str, text: str, where: str, what: str) -> str:
    found = re.findall(pattern, text, re.MULTILINE)
    if len(found) != 1:
        raise ValueError(f"{where}: {what} found {len(found)} times, not once")
    return found[0]


def pins(root: Path = ROOT) -> dict[str, str]:
    """{file: rclone version} for the three places that pin it, each
    checked for its own coherence (checksums there, addresses written for
    that version). ValueError when one cannot be read."""
    test = (root / TEST_WORKFLOW).read_text(encoding="utf-8")
    version = _one(rf'^  RCLONE_VERSION: "({_VERSION})"$', test, TEST_WORKFLOW, "RCLONE_VERSION")
    _one(rf'^  RCLONE_LINUX_SHA256: "({_SHA256})"$', test, TEST_WORKFLOW, "RCLONE_LINUX_SHA256")
    if test.count(_DOWNLOAD) != test.count(_DOWNLOAD + "v${RCLONE_VERSION}/rclone-v${RCLONE_VERSION}-linux-amd64.zip"):
        raise ValueError(f"{TEST_WORKFLOW}: an rclone download that does not use RCLONE_VERSION")
    found = {TEST_WORKFLOW: version}

    windows = (root / WINDOWS_WORKFLOW).read_text(encoding="utf-8")
    found[WINDOWS_WORKFLOW] = _one(rf'^  SPOLA_RCLONE_RELEASE: "({_VERSION})"$', windows, WINDOWS_WORKFLOW,
                                   "SPOLA_RCLONE_RELEASE")
    _one(rf'^  SPOLA_RCLONE_SHA256: "({_SHA256})"$', windows, WINDOWS_WORKFLOW, "SPOLA_RCLONE_SHA256")
    if "/download/v" in windows.replace("download/v${SPOLA_RCLONE_RELEASE}", ""):
        raise ValueError(f"{WINDOWS_WORKFLOW}: an rclone download that does not use SPOLA_RCLONE_RELEASE")

    manifest = (root / MANIFEST).read_text(encoding="utf-8")
    version = _one(rf"fs\.Version=v({_VERSION})\b", manifest, MANIFEST, "fs.Version")
    for name in ("", "-vendor"):
        url = _one(rf"^ +url: {re.escape(_DOWNLOAD)}v({_VERSION})/rclone-v\1{name}\.tar\.gz\n +sha256: {_SHA256}$",
                   manifest, MANIFEST, f"the rclone{name} tarball with its sha256")
        if url != version:
            raise ValueError(f"{MANIFEST}: the rclone{name} tarball is {url}, fs.Version is {version}")
    if manifest.count(_DOWNLOAD) != 2:
        raise ValueError(f"{MANIFEST}: rclone downloads other than the two tarballs")
    found[MANIFEST] = version
    return found


def packaged_version(root: Path = ROOT) -> str:
    """The one rclone release Spola ships, as "v1.2.3"."""
    found = pins(root)
    if len(set(found.values())) != 1:
        raise ValueError("the rclone versions differ: " + ", ".join(f"{k} {v}" for k, v in found.items()))
    return "v" + next(iter(found.values()))


# ---- versions and ranges ---------------------------------------------------

def parse_version(text: str) -> tuple[int, int, int] | None:
    """(1, 76, 0) for "1.76.0", "v1.76.0" or "1.76"; None for anything else."""
    match = re.fullmatch(r"\s*v?([0-9]+)(?:\.([0-9]+))?(?:\.([0-9]+))?\s*", text or "")
    if match is None:
        return None
    return tuple(int(part or 0) for part in match.groups())


_BOUND = re.compile(r"(>=|<=|>|<|=)\s*(v?[0-9]+(?:\.[0-9]+){0,2})(?![0-9.\-])")
_COMPARE = {">=": tuple.__ge__, "<=": tuple.__le__, ">": tuple.__gt__, "<": tuple.__lt__, "=": tuple.__eq__}


def in_range(version: tuple[int, int, int], text: str) -> bool | None:
    """Whether the version is in a GitHub range (">= 1.2.0, <= 1.3.4",
    "< 1.4.0", ">=v1.2.0 <= 1.3.4", "= v1.3.0"); None when the range is
    written some other way."""
    bounds = list(_BOUND.finditer(text or ""))
    if not bounds or _BOUND.sub("", text).replace(",", "").strip():
        return None
    return all(_COMPARE[b.group(1)](version, parse_version(b.group(2))) for b in bounds)


def affects(version: tuple[int, int, int], vulnerability: dict) -> bool | None:
    """Whether one entry of an advisory's "vulnerabilities" covers the
    version; None when neither its range nor its patched version say."""
    patched = [parse_version(part) for part in str(vulnerability.get("patched_versions") or "").split(",")]
    patched = min((p for p in patched if p is not None), default=None)
    inside = in_range(version, str(vulnerability.get("vulnerable_version_range") or ""))
    if patched is not None and version >= patched:
        return False
    if inside is None:
        return None if patched is None else True
    return inside


# ---- the sources -----------------------------------------------------------

def _read(request: Request):
    """(the decoded JSON, the answer's Link header)."""
    with urlopen(request, timeout=30) as response:
        body = json.loads(response.read(LIMIT))
        link = response.headers.get("Link", "") if response.headers is not None else ""
    return body, link or ""


def _github(url: str) -> Request:
    headers = {"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28",
               "User-Agent": "rclone-advisories-check"}
    token = os.environ.get("GITHUB_TOKEN", "").strip()
    if token:
        headers["Authorization"] = f"Bearer {token}"
    return Request(url, headers=headers)


def osv_advisories(version: str) -> list[str]:
    query = {"package": {"ecosystem": "Go", "name": MODULE}, "version": version}
    matches = set()
    seen_tokens = set()
    while True:
        request = Request(QUERY_URL, data=json.dumps(query).encode("utf-8"),
                          headers={"Content-Type": "application/json"})
        result, _ = _read(request)
        if (
            not isinstance(result, dict)
            or result.keys() - {"vulns", "next_page_token"}
            or not isinstance(result.get("vulns", []), list)
        ):
            raise ValueError("unexpected OSV response")
        for entry in result.get("vulns", []):
            advisory_id = entry.get("id") if isinstance(entry, dict) else None
            if not isinstance(advisory_id, str) or not re.fullmatch(r"[A-Za-z0-9-]+", advisory_id):
                raise ValueError("unexpected OSV advisory identifier")
            matches.add(advisory_id)
        token = result.get("next_page_token")
        if not token:
            return sorted(matches)
        if not isinstance(token, str) or token in seen_tokens:
            raise ValueError("invalid OSV pagination")
        seen_tokens.add(token)
        query["page_token"] = token


def _next_page(link: str) -> str | None:
    for part in link.split(","):
        match = re.fullmatch(r'\s*<([^>]+)>\s*;\s*rel="next"\s*', part)
        if match:
            if not match.group(1).startswith(GITHUB_API + "/"):
                raise ValueError("GitHub pagination leads elsewhere")
            return match.group(1)
    return None


def github_advisories(version: str) -> tuple[list[dict], list[dict]]:
    """(the advisories of rclone's repository that cover the version, the
    ones that cannot be judged), each {"id", "severity", "summary"}."""
    wanted = parse_version(version)
    applies, unknown = [], []
    url, pages = ADVISORIES_URL, 0
    while url:
        pages += 1
        if pages > MAX_PAGES:
            raise ValueError("too many pages of GitHub advisories")
        result, link = _read(_github(url))
        if not isinstance(result, list):
            raise ValueError("unexpected GitHub advisories response")
        for entry in result:
            ghsa = entry.get("ghsa_id") if isinstance(entry, dict) else None
            vulnerabilities = entry.get("vulnerabilities") if isinstance(entry, dict) else None
            if not isinstance(ghsa, str) or not re.fullmatch(r"GHSA(-[0-9a-z]{4}){3}", ghsa) \
                    or not isinstance(vulnerabilities, list) \
                    or not all(isinstance(v, dict) for v in vulnerabilities):
                raise ValueError("unexpected GitHub advisory")
            if entry.get("withdrawn_at") or entry.get("state", "published") != "published":
                continue
            answers = [affects(wanted, v) for v in vulnerabilities]
            item = {"id": ghsa, "severity": str(entry.get("severity") or "?"),
                    "summary": " ".join(str(entry.get("summary") or "").split())[:160]}
            if any(answers):
                applies.append(item)
            elif None in answers or not answers:
                unknown.append(item)
        url = _next_page(link)
    return applies, unknown


def latest_release() -> str:
    result, _ = _read(_github(LATEST_URL))
    tag = result.get("tag_name") if isinstance(result, dict) else None
    if not isinstance(tag, str) or parse_version(tag) is None:
        raise ValueError("unexpected latest rclone release")
    return tag


# ---- the check -------------------------------------------------------------

def main() -> int:
    try:
        version = packaged_version()
        osv = osv_advisories(version)
        github, unknown = github_advisories(version)
        latest = latest_release()
    except (OSError, ValueError) as error:
        print(f"rclone advisory check unavailable: {error}", file=sys.stderr)
        return 2
    print(f"Pinned: {MODULE} {version}.")
    if parse_version(latest) > parse_version(version):
        print(f"A newer rclone exists: {latest}.")
    for advisory in osv:
        print(f"OSV: https://osv.dev/vulnerability/{advisory}")
    for item in github:
        print(f"GitHub: https://github.com/rclone/rclone/security/advisories/{item['id']} "
              f"({item['severity']}) {item['summary']}")
    for item in unknown:
        print(f"To read by hand (range not understood): "
              f"https://github.com/rclone/rclone/security/advisories/{item['id']} {item['summary']}")
    if osv or github or unknown:
        print(f"{len(osv) + len(github)} advisories cover {version}, {len(unknown)} to read by hand.")
        return 1
    print(f"No advisory from OSV or rclone's repository covers {version}.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
