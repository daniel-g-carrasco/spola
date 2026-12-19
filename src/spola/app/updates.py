# SPDX-License-Identifier: GPL-3.0-or-later
"""A newer version, from the GitHub releases (Windows; on Linux the Flatpak
brings it, from the desktop's software centre).

The latest release from GitHub's API, standard library only: by itself at
start and when the window comes back, at most every CHECK_EVERY_HOURS
(check_due), and whenever asked. The installed build downloads the
release's installer, checks it against the SHA-256 GitHub publishes for it
and against the project's own signature (minisign.py: the CI signs it with
a key GitHub does not hold, so an installer replaced in the release with
its digest is still refused), and starts it (installer_command): Setup
asks the running app to quit, replaces the files and starts it again. The
portable build and a run from the sources open the release page. A
project with no release yet is NoRelease: nothing to update to, not a
failure.

What an update never does: start an installer that is not the one named
for the release's own version (an answer that pairs a newer tag with an
older, duly signed installer would otherwise install that older one), read
more than the release says, or check a file another process of the user
could still swap before Setup reads it: the check is made on the file
already held (hold()).

The module knows no app: whose releases, and which key signs them, is a
Project the caller gives (app/services.py makes this app's).
"""

from __future__ import annotations

import datetime
import hashlib
import http.client
import json
import os
import re
import shutil
import sys
import tempfile
import threading
import urllib.error
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from pathlib import Path
from urllib.parse import quote

from ..i18n import _
from . import minisign

SIGNATURE_SUFFIX = ".minisig"
SIGNATURE_MAX_BYTES = 4096
# what is read at most: GitHub's answer about a release (a few tens of KB),
# an installer whose size the release does not give
RELEASE_MAX_BYTES = 2**20
ITALIAN_NOTES = "release-notes.it.md"
NOTES_MAX_BYTES = 256 * 1024
INSTALLER_MAX_BYTES = 512 * 2**20
CHUNK = 256 * 1024
# a check made by itself, at start or when the window comes back: at most this
# often. Once a day missed a release published after the morning's check
# (14/11/2026); GitHub allows 60 requests an hour without a token
CHECK_EVERY_HOURS = 4


class UpdateError(Exception):
    """An update failure. For latest_release, http_response records whether
    HTTP headers arrived, even if reading or interpreting the body failed.
    Other operations and local developer fixtures default to False."""

    def __init__(self, *args, http_response: bool = False):
        super().__init__(*args)
        self.http_response = http_response


class NoRelease(UpdateError):
    """GitHub has no release of the project yet (it answers 404 for the
    latest): nothing to update to, not a failure. A caller that takes every
    UpdateError as a failure still does (its text is GitHub's answer, as
    before); one that knows NoRelease says nothing, or says it its way: a
    check by itself that logs it logs "GitHub answered 404" at every start."""


@dataclass(frozen=True)
class Project:
    """Whose releases these are: what an app tells this module about itself."""
    repo: str               # "owner/name" on GitHub
    slug: str               # the file names of a release: <slug>-setup-v1.2.3-windows-x64.exe
    exe_name: str           # the Windows executable's name: the User-Agent of the requests
    version: str            # the version running
    public_key: str         # the releases' signing key (minisign), its public half
    env_prefix: str = ""    # the developer aids' variables start with it (ENV_PREFIX); "": the slug's, "MY_APP"

    @property
    def releases_url(self) -> str:
        return f"https://github.com/{self.repo}/releases"

    @property
    def latest_release_api(self) -> str:
        return f"https://api.github.com/repos/{self.repo}/releases/latest"

    @property
    def downloads(self) -> str:
        return f"https://github.com/{self.repo}/releases/download/"

    @property
    def download_folder_prefix(self) -> str:
        return f"{self.slug}-update-"

    @property
    def _prefix(self) -> str:
        return self.env_prefix or self.slug.upper().replace("-", "_")

    @property
    def dev_release_variable(self) -> str:
        """Developer aid: the environment variable naming a release described
        in a local file, to try the dialog without publishing one."""
        return f"{self._prefix}_DEV_RELEASE_API"

    @property
    def dev_downloads_variable(self) -> str:
        """Developer aid, with dev_release_variable: the prefix the files of
        that release must have (needed by the frozen build: release_source)."""
        return f"{self._prefix}_DEV_RELEASE_DOWNLOADS"

    def installer_name(self, version: str) -> str:
        return f"{self.slug}-setup-v{version.strip().lstrip('vV')}-windows-x64.exe"

    def is_installer(self, name: str) -> bool:
        """A released version's installer by its name: never the "dev" builds of the CI."""
        return bool(re.match(rf"^{re.escape(self.slug)}-setup-v\d+(\.\d+){{1,3}}-windows-x64\.exe$", name, re.IGNORECASE))


@dataclass(frozen=True)
class Asset:
    name: str
    url: str
    size: int
    sha256: str = ""            # from GitHub's "digest", when it gives one
    signature_url: str = ""     # its .minisig among the release's files, when there is one


@dataclass
class Release:
    version: str
    url: str                    # the release's page
    notes: str
    assets: list[Asset] = field(default_factory=list)
    tag: str = ""
    notes_in_english: bool = False


def notes_sections(notes: str, limit: int = 12) -> list[tuple[str, list[str]]]:
    """A release's notes (the version's section of CHANGELOG.md, as Markdown)
    as (heading, items) for the update window: "### Fixed" is a heading, a
    "- " line with the lines that continue it one item, a paragraph of its
    own an item too. GitHub's "Full Changelog" line and what is left of
    Markdown's emphasis are dropped; at most `limit` items in all."""
    sections: list[tuple[str, list[str]]] = []
    items: list[str] | None = None
    open_item = False

    def add(text: str) -> None:
        nonlocal items
        if items is None:
            items = []
            sections.append(("", items))
        items.append(text)

    for raw in notes.replace("\r\n", "\n").split("\n"):
        line = raw.strip()
        if not line:
            open_item = False
            continue
        if "full changelog" in line.lower() and "http" in line.lower():
            continue
        line = re.sub(r"\*\*|__|`", "", line)
        if line.startswith("#"):
            items = []
            sections.append((line.lstrip("#").strip(), items))
            open_item = False
        elif line[:2] in ("- ", "* "):
            add(line[2:].strip())
            open_item = True
        elif open_item and items:
            items[-1] += " " + line
        else:
            add(line)
            open_item = True
    kept, left = [], limit
    for heading, found in sections:
        if found and left > 0:
            kept.append((heading, found[:left]))
            left -= len(found[:left])
    return kept


def parse_version(text: str) -> tuple[int, ...]:
    """'v1.2.0' -> (1, 2, 0); what is not a number counts as 0."""
    parts = []
    for piece in text.strip().lstrip("vV").split("."):
        m = re.match(r"\d+", piece)
        parts.append(int(m.group()) if m else 0)
    return tuple(parts)


def is_newer(candidate: str, current: str) -> bool:
    a, b = parse_version(candidate), parse_version(current)
    n = max(len(a), len(b))
    return a + (0,) * (n - len(a)) > b + (0,) * (n - len(b))


def check_due(last: str, now: datetime.datetime, every_hours: float = CHECK_EVERY_HOURS) -> bool:
    """Whether a check made by itself is due now. `last` is when the last
    one was made, as the settings keep it (check_stamp); a date alone, as
    the once-a-day check wrote it, counts from that day's midnight. An empty
    or unreadable value is due, and so is one in the future (a clock put
    back would otherwise stop the checks until it got there again)."""
    try:
        then = datetime.datetime.fromisoformat(last.strip())
    except (AttributeError, TypeError, ValueError):
        return True
    if then.tzinfo is not None:
        then = then.astimezone().replace(tzinfo=None)    # the settings' times are local
    return then > now or now - then >= datetime.timedelta(hours=every_hours)


def check_stamp(now: datetime.datetime) -> str:
    """The time of a check, as the settings keep it: "2026-11-14T10:23:05"."""
    return now.replace(microsecond=0, tzinfo=None).isoformat()


def installed_build() -> bool:
    """The Inno Setup installation (its uninstaller next to the exe), not
    the portable zip nor the sources."""
    return (sys.platform == "win32" and bool(getattr(sys, "frozen", False))
            and (Path(sys.executable).parent / "unins000.exe").is_file())


def checks_by_itself(platform: str | None = None, frozen: bool | None = None) -> bool:
    """Whether the checks made by themselves (check_due says when) are for
    this run: the Windows build only. The Flatpak's updates come from the
    desktop's software centre, and a run from the sources (the developer's,
    the tests') asks nobody unless asked."""
    platform = sys.platform if platform is None else platform
    frozen = bool(getattr(sys, "frozen", False)) if frozen is None else frozen
    return platform == "win32" and frozen


def distribution_channel(environ=None) -> str:
    """How this run was delivered: "flatpak", "installed" (Setup),
    "portable" (the zip) or "source". Never inferred from a release."""
    environ = os.environ if environ is None else environ
    if environ.get("FLATPAK_ID") or Path("/.flatpak-info").is_file():
        return "flatpak"
    if installed_build():
        return "installed"
    if getattr(sys, "frozen", False):
        return "portable"
    return "source"


def automatic_install_supported() -> bool:
    """An update can be installed without the user's hands: Setup's build only."""
    return distribution_channel() == "installed"


def automatic_install_allowed(*, enabled: bool, opted_in: bool, channel: str,
                              signed_installer: bool, dirty: bool) -> bool:
    """The rule only, for an update installed without asking: the checks on
    (`enabled`), the user's choice (`opted_in`), Setup's build (`channel`),
    an installer signed for the release, and no unsaved work (`dirty`). The
    download must still verify the signature before anything runs."""
    return enabled and opted_in and channel == "installed" and signed_installer and not dirty


def ssl_context():
    """The frozen Windows build ships a CA bundle: MSYS2's OpenSSL does not
    always see the Windows certificate store."""
    import ssl
    context = ssl.create_default_context()
    bundled = Path(getattr(sys, "_MEIPASS", "")) / "certs" / "ca-bundle.crt"
    if getattr(sys, "frozen", False) and bundled.is_file():
        try:
            context.load_verify_locations(cafile=str(bundled))
        except (ssl.SSLError, OSError):
            pass
    return context


def _get(project: Project, url: str, timeout: float):
    request = urllib.request.Request(url, headers={"User-Agent": f"{project.exe_name}/{project.version}",
                                                   "Accept": "application/vnd.github+json"})
    return urllib.request.urlopen(request, timeout=timeout, context=ssl_context())


def parse_release(project: Project, data: dict) -> Release:
    tag = data.get("tag_name") if isinstance(data, dict) else None
    if not isinstance(tag, str) or not tag.strip():
        raise UpdateError(_("unexpected answer from GitHub"))
    listed = data.get("assets") or []
    if not isinstance(listed, list) or any(not isinstance(asset, dict) for asset in listed):
        raise UpdateError(_("unexpected answer from GitHub"))
    signatures = {str(a.get("name") or ""): str(a.get("browser_download_url") or "") for a in listed}
    assets = []
    for a in listed:
        name, digest = str(a.get("name") or ""), str(a.get("digest") or "")
        try:
            size = int(a.get("size") or 0)
        except (TypeError, ValueError, OverflowError):
            raise UpdateError(_("unexpected answer from GitHub")) from None
        assets.append(Asset(name, str(a.get("browser_download_url") or ""), size,
                            digest[7:] if digest.startswith("sha256:") else "",
                            signatures.get(name + SIGNATURE_SUFFIX, "")))
    return Release(tag.lstrip("vV"), str(data.get("html_url") or project.releases_url), str(data.get("body") or ""),
                   assets, tag=tag)


def release_source(project: Project, environ=None, frozen: bool | None = None) -> tuple[str, str]:
    """Where the latest release is asked, and the prefix its files must
    have: GitHub's. Developer aid, to try the whole update without
    publishing a release: project.dev_release_variable names another answer
    (a local file, a local server); from the sources it is enough, the
    frozen build also needs project.dev_downloads_variable (the prefix of
    its files' addresses). Either way the installer must still be signed
    with the project's key and named for the release's version: these
    variables change where a file is fetched, never what is trusted."""
    environ = os.environ if environ is None else environ
    frozen = bool(getattr(sys, "frozen", False)) if frozen is None else frozen
    api = environ.get(project.dev_release_variable)
    downloads = environ.get(project.dev_downloads_variable)
    if api and (downloads or not frozen):
        return api, downloads or project.downloads
    return project.latest_release_api, project.downloads


def latest_release(project: Project, timeout: float = 15.0) -> Release:
    url = release_source(project)[0]
    http_response = False
    try:
        response = _get(project, url, timeout)
        http_response = url.lower().startswith(("https://", "http://"))
        with response as stream:
            raw = stream.read(RELEASE_MAX_BYTES + 1)
        if len(raw) > RELEASE_MAX_BYTES:
            raise UpdateError(_("unexpected answer from GitHub"))
        return parse_release(project, json.loads(raw))
    except urllib.error.HTTPError as e:
        e.close()                       # the answer's body, not left to the collector
        error_type = NoRelease if e.code == 404 else UpdateError
        raise error_type(_("GitHub answered {code}").format(code=e.code), http_response=True) from None
    except UpdateError as e:
        e.http_response = http_response
        raise
    except (OSError, ValueError, http.client.HTTPException) as e:
        raise UpdateError(str(getattr(e, "reason", e)), http_response=http_response) from None


def with_localized_notes(project: Project, release: Release, language: str, timeout: float = 10.0) -> Release:
    """Load the Italian asset for this exact release. Call off the UI thread.

    A missing or unusable translation leaves the English release body available.
    """
    if re.split(r"[-_]", language.lower(), maxsplit=1)[0] != "it" or not is_newer(release.version, project.version):
        return release
    fallback = replace(release, notes_in_english=bool(release.notes))
    tag = release.tag or f"v{release.version}"
    allowed = {f"{project.downloads}{quote(tag, safe='')}/{ITALIAN_NOTES}"}
    downloads = release_source(project)[1]
    if downloads != project.downloads:
        allowed.add(f"{downloads.rstrip('/')}/{ITALIAN_NOTES}")
    matches = [asset for asset in release.assets if asset.name == ITALIAN_NOTES and asset.url in allowed]
    if len(matches) != 1:
        return fallback
    asset = matches[0]
    if asset.size < 0 or asset.size > NOTES_MAX_BYTES:
        return fallback
    try:
        with _get(project, asset.url, timeout) as response:
            raw = response.read(NOTES_MAX_BYTES + 1)
        if len(raw) > NOTES_MAX_BYTES or (asset.size and asset.size != len(raw)):
            return fallback
        if asset.sha256 and hashlib.sha256(raw).hexdigest() != asset.sha256.lower():
            return fallback
        identity, _, notes = raw.decode("utf-8").partition("\n")
        if identity.strip() != f"<!-- release-notes: it v{release.version} -->" or not notes_sections(notes):
            return fallback
    except urllib.error.HTTPError as error:
        error.close()
        return fallback
    except (OSError, ValueError, http.client.HTTPException):
        return fallback
    return replace(release, notes=notes.strip(), notes_in_english=False)


def installer_of(project: Project, release: Release) -> Asset | None:
    """The release's installer: the one named for the release's own version,
    from the project's own releases, with the SHA-256 GitHub gives for it
    and its signature. Else None: the dialog then opens the release page."""
    wanted = project.installer_name(release.version).lower()
    downloads = release_source(project)[1]
    return next((a for a in release.assets
                 if project.is_installer(a.name) and a.name.lower() == wanted and a.url.startswith(downloads)
                 and a.sha256 and a.signature_url.startswith(downloads)), None)


def per_user_install() -> bool:
    """Installed for this user only (under the profile's local app data), as
    Setup does by default: an update then never needs to elevate."""
    local = os.environ.get("LOCALAPPDATA", "")
    return bool(local) and os.path.normcase(os.path.abspath(sys.executable)).startswith(
        os.path.normcase(os.path.abspath(local)) + os.sep)


def installer_command(installer: Path, restart: bool = False) -> list[str]:
    """Setup as the app starts it: silent but with its progress shown, no
    restart of Windows, and for this user only when the app is installed
    for this user (no elevation). `restart`: the app quits as soon as Setup
    has started, so Setup cannot see it running (its mutex): /RESTARTAPP=1
    asks Setup to start it again at the end (the app's .iss must read it)."""
    args = [str(installer), "/SILENT", "/SUPPRESSMSGBOXES", "/NORESTART"]
    if per_user_install():
        args.append("/CURRENTUSER")
    if restart:
        args.append("/RESTARTAPP=1")
    return args


_held: dict = {}        # path -> handle of the installers kept open (see hold)


def hold(path: Path) -> None:
    """Windows: the downloaded installer kept open, with no write or delete
    sharing, until the app exits: no other process of the user can replace
    or rename it between the check (made on the file already held, see
    download) and the moment Setup reads it (and reads it again, elevated,
    when the app is installed for all users: the file of a process of the
    user would then run as an administrator). Setup only needs to read it.
    Elsewhere nothing to do."""
    if sys.platform != "win32":
        return
    import ctypes
    from ctypes import wintypes
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p,
                                     wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
    kernel32.CreateFileW.restype = wintypes.HANDLE
    generic_read, share_read, open_existing = 0x80000000, 0x1, 3
    handle = kernel32.CreateFileW(str(path), generic_read, share_read, None, open_existing, 0, None)
    if handle in (None, ctypes.c_void_p(-1).value):
        raise OSError(ctypes.get_last_error(), "the installer could not be kept open")
    _held[str(path)] = handle


def _let_go(path: Path) -> None:
    """One installer kept open, let go: a refused one, so it can be removed."""
    handle = _held.pop(str(path), None)
    if handle is not None:
        import ctypes
        ctypes.windll.kernel32.CloseHandle(handle)


def release_held() -> None:
    """The installers kept open, let go (at quit, and in the tests)."""
    for path in list(_held):
        _let_go(Path(path))


def download_folder(project: Project) -> Path:
    """A new folder of its own for an installer, in the temporary folder."""
    return Path(tempfile.mkdtemp(prefix=project.download_folder_prefix))


def clean_downloads(project: Project) -> None:
    """The installers of earlier updates, gone (Setup has finished with them
    by the time the app starts again)."""
    for folder in Path(tempfile.gettempdir()).glob(project.download_folder_prefix + "*"):
        shutil.rmtree(folder, ignore_errors=True)


def download(project: Project, asset: Asset, dest: Path, progress: Callable[[int, int], None] | None = None,
             cancelled: threading.Event | None = None) -> Path:
    """The asset, in dest, held (hold) and then checked against its size,
    its SHA-256 and its signature, read back from the held file: what is
    checked is what Setup will read. A file that does not match is let go
    and removed; without a SHA-256 or a signature nothing is downloaded."""
    if not asset.sha256:
        raise UpdateError(_("the release gives no checksum for the installer: not downloaded"))
    if not asset.signature_url:
        raise UpdateError(_("the release gives no signature for the installer: not downloaded"))
    part = dest.with_name(dest.name + ".part")
    if type(asset.size) is not int or not 0 <= asset.size <= INSTALLER_MAX_BYTES:
        raise UpdateError(_("the file downloaded does not match the release: not started"))
    limit = asset.size or INSTALLER_MAX_BYTES
    if shutil.disk_usage(dest.parent).free < limit:
        raise UpdateError(_("download failed ({code})").format(code="ENOSPC"))
    try:
        with _get(project, asset.signature_url, 30) as response:
            signature = response.read(SIGNATURE_MAX_BYTES).decode("utf-8", "replace")
        with _get(project, asset.url, 30) as response, open(part, "wb") as out:
            total = int(response.headers.get("Content-Length") or asset.size or 0)
            if total < 0 or total > INSTALLER_MAX_BYTES:
                raise UpdateError(_("the file downloaded does not match the release: not started"))
            done = 0
            while True:
                if cancelled is not None and cancelled.is_set():
                    raise UpdateError(_("cancelled"))
                chunk = response.read(CHUNK)
                if not chunk:
                    break
                if done + len(chunk) > limit:       # more than the release says: no disk filled with it
                    raise UpdateError(_("the file downloaded does not match the release: not started"))
                out.write(chunk)
                done += len(chunk)
                if progress:
                    progress(done, total)
        part.replace(dest)
        try:
            hold(dest)
            _check(project, asset, dest, signature, limit)
        except BaseException:
            _let_go(dest)
            dest.unlink(missing_ok=True)
            raise
        return dest
    except urllib.error.HTTPError as e:
        e.close()
        raise UpdateError(_("download failed ({code})").format(code=e.code)) from None
    except (urllib.error.URLError, OSError) as e:
        raise UpdateError(str(getattr(e, "reason", e))) from None
    finally:
        try:
            part.unlink()
        except OSError:
            pass


def _check(project: Project, asset: Asset, path: Path, signature: str, limit: int) -> None:
    """The installer on disk, read back after hold(), against the release's
    size and SHA-256 and the project's signature (a connection cut short
    ends the reading without an error, so the size counts too)."""
    digest, signed = hashlib.sha256(), minisign.blake2b()
    done = 0
    with open(path, "rb") as held:
        while chunk := held.read(CHUNK):
            done += len(chunk)
            if done > limit:
                raise UpdateError(_("the file downloaded does not match the release: not started"))
            digest.update(chunk)
            signed.update(chunk)
    if (asset.size and done != asset.size) or digest.hexdigest().lower() != asset.sha256.lower():
        raise UpdateError(_("the file downloaded does not match the release: not started"))
    try:
        trusted = minisign.verify(signed.digest(), signature, project.public_key)
    except minisign.SignatureError:
        trusted = ""
    # the comment names the file: another release's installer, signed
    # too, is not this one
    if f"file:{asset.name}" not in trusted.split():
        raise UpdateError(_("the installer is not signed by the project: not started"))
