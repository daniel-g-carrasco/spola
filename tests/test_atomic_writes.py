#!/usr/bin/env python3
"""MN-13: Spola's files written whole or not at all go through data/atomic.py,
which tries the rename again for a moment when Windows refuses it (an
antivirus or the indexer holding the file just written, seen on
14/11/2026). Here the refusal is made up: os.replace raises
PermissionError twice, and each file still arrives."""

import gzip
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import _setup  # noqa: F401
from spola.app import file_managers, jobs, recent, runner, versions
from spola.app.config import Pair
from spola.app.storage import Paths
from spola.data import atomic

RUN = "20261206-100000"           # versions.RUN_NAME


class RefusedTwice:
    """os.replace that fails with PermissionError the first two times."""

    def __init__(self):
        self.refused = 0
        self.real = os.replace

    def __call__(self, src, dst):
        if self.refused < 2:
            self.refused += 1
            raise PermissionError(13, "the file is held by another process", str(dst))
        return self.real(src, dst)


class AtomicWritesTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.paths = Paths(self.root / "config", self.root / "state", self.root / "data")
        self.refusal = RefusedTwice()
        for patch in (mock.patch.object(atomic.os, "replace", self.refusal),
                      mock.patch.object(atomic.time, "sleep", lambda _s: None)):
            patch.start()
            self.addCleanup(patch.stop)

    def leftovers(self, folder: Path) -> list[str]:
        return sorted(p.name for p in folder.iterdir() if p.name.endswith((".tmp", ".new", ".spola-tmp")))

    def assert_refused_twice(self):
        self.assertEqual(self.refusal.refused, 2)

    def test_exclusions(self):
        pair = Pair("0123456789ab", str(self.root / "here"), "/there")
        self.assertTrue(jobs.write_filters(self.paths, pair, "- *.tmp\n- build/**"))
        self.assert_refused_twice()
        path = self.paths.filters_file(pair.id)
        self.assertEqual(jobs.read_filters(self.paths, pair), "- *.tmp\n- build/**\n")
        # the line ends of a text file, as ensure_filters writes them: bisync compares the checksum
        self.assertEqual(path.read_bytes(), "- *.tmp\n- build/**\n".replace("\n", os.linesep).encode())
        self.assertEqual(self.leftovers(path.parent), [])

    def test_manifest_of_the_backups(self):
        versions.write_manifest(self.paths, "p1", RUN, {"relazione.odt": "replaced"})
        self.assert_refused_twice()
        self.assertEqual(versions.read_manifest(self.paths, "p1", RUN), {"relazione.odt": "replaced"})
        self.assertEqual(self.leftovers(versions.manifest_path(self.paths, "p1", RUN).parent), [])

    def test_recent_files(self):
        here = self.root / "here"
        here.mkdir()
        (here / "a.txt").write_text("a")
        store = recent.Recent(self.root / "state" / "recent.json")
        self.assertTrue(store.record("p1", str(here), ["a.txt"], []))
        self.assert_refused_twice()
        self.assertEqual([f.path for f in recent.Recent(store.file).items], ["a.txt"])

    def test_recent_files_that_cannot_be_saved_are_said(self):
        store = recent.Recent(self.root / "state" / "recent.json")
        with mock.patch.object(atomic, "write_bytes", side_effect=OSError(28, "No space left on device")), \
                mock.patch.object(recent, "complain") as complain:
            store._save()
        complain.assert_called_once()

    def test_compressed_run_log(self):
        log = self.root / "run.jsonl"
        log.write_bytes(b'{"a": 1}\n')            # (bytes: write_text would make it \r\n on Windows)
        target = runner.compress(log)
        self.assert_refused_twice()
        self.assertEqual(gzip.decompress(target.read_bytes()), b'{"a": 1}\n')
        self.assertFalse(log.exists())
        self.assertEqual(self.leftovers(self.root), [])

    def test_a_compression_that_fails_leaves_the_log(self):
        log = self.root / "run.jsonl"
        log.write_text("x")
        with mock.patch.object(atomic, "replace_patiently", side_effect=OSError(5, "I/O error")), \
                self.assertRaises(OSError):
            runner.compress(log)
        self.assertTrue(log.exists())
        self.assertEqual(self.leftovers(self.root), [])

    def test_thunar_actions(self):
        uca = self.root / "config" / "Thunar" / "uca.xml"
        uca.parent.mkdir(parents=True)
        uca.write_text("<?xml version='1.0' encoding='UTF-8'?>\n<actions><action><unique-id>mine</unique-id>"
                       "</action></actions>\n", encoding="utf-8")
        environ = {"HOME": str(self.root), "XDG_CONFIG_HOME": str(self.root / "config")}
        self.assertTrue(file_managers._write_uca(environ, add=True))
        self.assert_refused_twice()
        text = uca.read_text(encoding="utf-8")
        self.assertTrue(text.startswith("<?xml version='1.0' encoding='UTF-8'?>"))
        self.assertIn("<unique-id>mine</unique-id>", text)
        self.assertIn(file_managers.UCA_PREFIX, text)
        self.assertEqual(self.leftovers(uca.parent), [])


if __name__ == "__main__":
    unittest.main()
