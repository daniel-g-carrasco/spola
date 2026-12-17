#!/usr/bin/env python3
"""Record the actual rclone and its Go dependencies in both Spola packages.
Recheck their identities offline before signing, without executing artifacts.
"""
import argparse
import hashlib
import json
import platform
import subprocess
import zipfile
from pathlib import Path

from check_rclone_advisories import MANIFEST, ROOT, packaged_version

INVENTORY = "spola-inventory.json"


def digest(stream):
    return hashlib.file_digest(stream, "sha256").hexdigest()


def describe(binary):
    def version(*args):
        return subprocess.check_output([str(binary.resolve()), "version", *args], text=True, timeout=30)

    expected = packaged_version()
    if version().splitlines()[0] != f"rclone {expected}":
        raise ValueError("the packaged rclone differs from the release pin")
    lines = version("--deps").splitlines()
    go = lines[lines.index("Go Version:") + 1].removeprefix("- ")
    modules = {}
    for line in lines[lines.index("Dependencies:") + 1:]:
        name, revision = line.removeprefix("- ").split()
        modules[name] = revision
    if not go.startswith("go1.") or not modules:
        raise ValueError("incomplete rclone build information")
    with binary.open("rb") as stream:
        return dict(version=expected, sha256=digest(stream), go=go, modules=modules)


def inventory(root, packages):
    import gi
    gi.require_version("Gtk", "4.0")
    gi.require_version("Adw", "1")
    from gi.repository import Adw, GLib, Gtk

    def numbers(library):
        return ".".join(str(getattr(library, part + "_VERSION")) for part in ("MAJOR", "MINOR", "MICRO"))

    runtime = dict(python=platform.python_version(), pygobject=gi.__version__,
                   gtk=numbers(Gtk), libadwaita=numbers(Adw), glib=numbers(GLib))
    if packages:
        # Keep the build environment separate from files actually shipped.
        runtime["msys2_build"] = dict(line.split() for line in packages.read_text(encoding="utf-8").splitlines())
        runtime["native_files"] = {}
        for path in root.rglob("*"):
            if path.suffix.lower() in {".dll", ".pyd", ".exe"} and path.is_file():
                with path.open("rb") as stream:
                    runtime["native_files"][path.relative_to(root).as_posix()] = digest(stream)
        binary, target = root / "_internal/rclone.exe", root
    else:
        manifest = (ROOT / MANIFEST).read_text(encoding="utf-8").splitlines()
        for key in ("runtime", "runtime-version"):
            runtime[key] = next(s.split()[1].strip("'") for s in manifest if s.startswith(key + ":"))
        binary, target = root / "bin/rclone", root / "share/spola"
    data = dict(runtime=runtime, rclone=describe(binary))
    (target / INVENTORY).write_text(json.dumps(data, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def verify(metadata, binary):
    component = json.loads(metadata)["rclone"]
    if (component["version"] != packaged_version() or component["sha256"] != digest(binary)
            or not component["modules"] or not component["go"]):
        raise ValueError("invalid rclone inventory or packaged binary")


def verify_release(portable, flatpak_inventory, rclone):
    with zipfile.ZipFile(portable) as archive:
        manifest, binary = "Spola/" + INVENTORY, "Spola/_internal/rclone.exe"
        if any(archive.namelist().count(name) != 1 for name in (manifest, binary)):
            raise ValueError("missing or ambiguous Spola package contents")
        with archive.open(binary) as stream:
            verify(archive.read(manifest), stream)
    with rclone.open("rb") as stream:
        verify(flatpak_inventory.read_bytes(), stream)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_subparsers(dest="action", required=True)
    record = modes.add_parser("record")
    record.add_argument("root", type=Path)
    record.add_argument("--packages", type=Path)
    check = modes.add_parser("verify")
    check.add_argument("portable", type=Path)
    check.add_argument("inventory", type=Path)
    check.add_argument("binary", type=Path)
    args = parser.parse_args()
    if args.action == "record":
        inventory(args.root, args.packages)
    else:
        verify_release(args.portable, args.inventory, args.binary)
