# SPDX-License-Identifier: GPL-3.0-or-later
"""The Windows source receipts, the shared downloads and the draft lookup,
without the network."""

import hashlib
import io
import json
import sys
import tarfile
import tempfile
import time
import unittest
import zipfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest import mock

import _setup

with mock.patch.object(sys, "path", [str(_setup.ROOT / "tools"), *sys.path]):
    import collect_sources as cs
    import downloads
    import linux_source_inputs as lsi
    import release_gate
    import windows_source_inputs as wsi

KEYRING = _setup.ROOT / "build-aux/windows/msys2-keyring/msys2.gpg"


def sdist(path, contents):
    with tarfile.open(path, "w:gz") as archive:
        for name, data in contents.items():
            item = tarfile.TarInfo(name)
            item.size = len(data)
            archive.addfile(item, io.BytesIO(data))


class WindowsSourceInputsTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)

    def test_the_msys2_files_are_named_after_the_inventory(self):
        component = {"name": "mingw-w64-ucrt-x86_64-cairo", "base": "mingw-w64-cairo", "version": "1.18.6-2"}
        binary, binary_url, source, source_url = wsi.msys2_files(component)
        self.assertEqual(binary, "mingw-w64-ucrt-x86_64-cairo-1.18.6-2-any.pkg.tar.zst")
        self.assertEqual(binary_url, "https://repo.msys2.org/mingw/ucrt64/" + binary)
        self.assertEqual(source, "mingw-w64-cairo-1.18.6-2.src.tar.zst")
        self.assertEqual(source_url, "https://repo.msys2.org/mingw/sources/" + source)

    def test_with_a_lock_a_package_outside_it_is_refused(self):
        lock = self.tmp / "msys2-packages.lock"
        lock.write_text("# comment\n\nABCDEF  a-1-1-any.pkg.tar.zst\n", encoding="utf-8")
        self.assertEqual(wsi.read_lock(lock), {"a-1-1-any.pkg.tar.zst": "abcdef"})
        with mock.patch.object(wsi, "fetch") as fetch, self.assertRaisesRegex(ValueError, "not in the lock"):
            wsi.msys2_receipt({"name": "b", "base": "b", "version": "1-1"}, self.tmp, wsi.read_lock(lock))
        fetch.assert_not_called()

    def test_without_a_lock_the_binary_is_fetched_by_name_and_version(self):
        with mock.patch.object(wsi, "fetch") as fetch:
            receipt = wsi.msys2_receipt({"name": "b", "base": "b-base", "version": "1-1"}, self.tmp)
        self.assertEqual(receipt["binary"], "b-1-1-any.pkg.tar.zst")
        self.assertEqual(receipt["source"], "b-base-1-1.src.tar.zst")
        self.assertIsNone(fetch.call_args_list[0].args[2])      # no lock: no pinned checksum

    def test_the_keyring_is_the_pinned_one(self):
        wsi.check_keyring(KEYRING)
        pin = json.loads((KEYRING.parent / wsi.KEYRING_PIN).read_text(encoding="utf-8"))
        for name, checksum in pin["files"].items():
            self.assertEqual(hashlib.sha256((KEYRING.parent / name).read_bytes()).hexdigest(), checksum, name)
        other = self.tmp / "msys2.gpg"
        other.write_bytes(KEYRING.read_bytes() + b"\n")
        (self.tmp / wsi.KEYRING_PIN).write_bytes((KEYRING.parent / wsi.KEYRING_PIN).read_bytes())
        with self.assertRaisesRegex(ValueError, "pinned"):
            wsi.check_keyring(other)

    def test_the_keyring_is_read_as_public_keys(self):
        packets = cs.public_keyring(KEYRING.read_bytes())
        self.assertTrue(packets and packets[0] & 0x80)               # an OpenPGP packet, not armour
        with self.assertRaisesRegex(cs.SourceError, "public keyring"):
            cs.public_keyring(b"-----BEGIN PGP " + b"PRIVATE KEY BLOCK-----")      # in two: no key in the sources

    def test_a_wheel_receipt_is_accepted_by_collect_sources(self):
        source = self.tmp / "certifi-1.0.tar.gz"
        sdist(source, {"certifi-1.0/LICENSE": b"licence", "certifi-1.0/certifi/core.py": b"code"})
        component = {"kind": "wheel", "name": "certifi", "version": "1.0"}
        rows = [{"target": "_internal/certifi/core.py", "component": "wheel:certifi",
                 "source": "certifi/core.py", "sha256": hashlib.sha256(b"compiled").hexdigest()}]
        receipt = wsi.adapter_receipt(component, rows, source)
        self.assertEqual(set(receipt["required_members"]), {"certifi-1.0/LICENSE", "certifi-1.0/certifi/core.py"})
        found, signature, detail = cs.verify_adapter(component, rows, self.tmp, receipt, "zstd")
        self.assertEqual((found, signature), (source, None))
        self.assertEqual(len(detail["members"]), 2)

    def test_only_known_kinds_get_a_receipt(self):
        inventory = {"components": {"generated:staging": {"kind": "generated", "name": "staging"},
                                    "other:thing": {"kind": "other", "name": "thing", "version": "1"}},
                     "files": []}
        with self.assertRaisesRegex(ValueError, "no source adapter"):
            wsi.receipts(inventory, self.tmp, None, self.tmp / "project.zip", workers=1)


class LinuxSourceInputsTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)

    def test_the_wheels_come_from_any_module_of_the_manifest(self):
        manifest = {"modules": [
            {"name": "python3-one", "sources": [
                {"type": "file", "url": "https://files.example/one-1.0-py3-none-any.whl", "sha256": "a" * 64},
                {"type": "file", "url": "https://files.example/one-1.0-cp312-linux_aarch64.whl", "sha256": "b" * 64,
                 "only-arches": ["aarch64"]}]},
            {"name": "the-app", "sources": [{"type": "dir", "path": "../.."}]},
            "shared-module.json"]}
        self.assertEqual([item["url"] for item in lsi.flatpak_report(manifest)],
                         ["https://files.example/one-1.0-py3-none-any.whl"])
        self.assertEqual(lsi.flatpak_report({"modules": [{"name": "the-app", "sources": []}]}), [])

    def test_the_apps_installed_files_are_the_git_archive(self):
        project = self.tmp / "project-git.zip"
        with zipfile.ZipFile(project, "w") as archive:
            archive.writestr("src/app/main.py", "print(1)\n")
            archive.writestr("README.md", "readme\n")
        bundle = self.tmp / "files"
        (bundle / "share/app/app").mkdir(parents=True)
        (bundle / "share/app/app/main.py").write_text("print(1)\n", encoding="utf-8", newline="\n")
        lsi.app_files(bundle, project, ["share/app/app=src/app"])
        (bundle / "share/app/app/main.py").write_text("print(2)\n", encoding="utf-8", newline="\n")
        with self.assertRaisesRegex(ValueError, "differs from Git"):
            lsi.app_files(bundle, project, ["share/app/app=src/app"])
        (bundle / "share/app/app/extra.py").write_text("", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "differ from the Git archive"):
            lsi.app_files(bundle, project, ["share/app/app=src/app"])

    def test_native_pins_follow_the_wheel_versions(self):
        pins = {"lxml": {"version": "6.1.3", "files": [["zlib.tar.gz", "https://files.example/zlib.tar.gz", "c" * 64]]}}
        with mock.patch.object(lsi, "fetch", lambda url, target, checksum: target), \
                ThreadPoolExecutor(max_workers=1) as pool:
            got = lsi.vendored_sources(pins, {"lxml": ("6.1.3", {})}, {}, self.tmp, pool)
            self.assertEqual([path.name for path in got], ["zlib.tar.gz"])
            self.assertEqual(lsi.vendored_sources(pins, {}, {}, self.tmp, pool), [])   # no such wheel here
            with self.assertRaisesRegex(ValueError, "pins must be updated"):
                lsi.vendored_sources(pins, {"lxml": ("6.2.0", {})}, {}, self.tmp, pool)


class DownloadsTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)

    def test_a_file_asked_twice_at_once_is_downloaded_once(self):
        # two MSYS2 components built from one source package ask for it together
        calls = []

        def slow(request, timeout):
            calls.append(request.full_url)
            time.sleep(0.2)
            return io.BytesIO(b"source")

        target = self.tmp / "mingw-w64-gcc-1-1.src.tar.zst"
        with mock.patch.object(downloads, "urlopen", slow), ThreadPoolExecutor(max_workers=2) as pool:
            done = list(pool.map(lambda _: downloads.fetch("https://example.invalid/gcc", target), range(2)))
        self.assertEqual(len(calls), 1)
        self.assertEqual(done, [target, target])

    def test_another_checksum_is_refused_also_for_a_file_already_there(self):
        target = self.tmp / "file"
        target.write_bytes(b"something else")
        with self.assertRaisesRegex(ValueError, "checksum differs"):
            downloads.fetch("https://example.invalid/file", target, hashlib.sha256(b"expected").hexdigest())


class DraftLookupTest(unittest.TestCase):
    def test_a_draft_is_found_by_its_tag_in_the_list(self):
        # GitHub's release-by-tag lookup answers 404 for a draft
        pages = [[{"tag_name": "v2.0.0", "draft": True}, {"tag_name": "v1.0.0", "draft": False}]]
        self.assertTrue(release_gate.pick_release(pages, "v2.0.0")["draft"])

    def test_no_release_or_two_with_the_same_tag_are_refused(self):
        with self.assertRaises(ValueError):
            release_gate.pick_release([[{"tag_name": "v1.0.0"}]], "v2.0.0")
        with self.assertRaises(ValueError):
            release_gate.pick_release([[{"tag_name": "v2.0.0"}], [{"tag_name": "v2.0.0"}]], "v2.0.0")

    def test_a_draft_without_signed_inventories_stays_a_draft(self):
        names = release_gate.names("some-app", "v1.0.0")
        uploaded = [name for key, name in names.items()] + [n + ".minisig" for n in names.values()]
        uploaded += ["release-notes.it.md"]
        client = mock.Mock()
        client.view.return_value = {"draft": True, "assets": [{"name": n} for n in uploaded]}
        verdict = release_gate.finish(client, "some-app", "v1.0.0", "RW-key")
        self.assertTrue(verdict.startswith("the release stays a draft, still missing"))
        self.assertIn(names["installer"] + ".inventory.json", verdict)
        client.publish.assert_not_called()


if __name__ == "__main__":
    unittest.main()
