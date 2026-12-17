"""Check the real packaging contract with small, inert binaries."""
import json
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

import _setup

sys.path.insert(0, str(_setup.ROOT / "tools"))
import spola_inventory as inventory  # noqa: E402


class PackagedRclone(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.binary = self.root / "rclone"
        self.binary.write_bytes(b"fixture")
        self.pin = inventory.packaged_version()
        self.version = f"rclone {self.pin}\n- os/type: linux\n"
        self.build = "Go Version:\n- go1.27.5\nDependencies:\n- example.org/module v1.2.3\n"

    def record(self, version, build):
        with patch.object(inventory.subprocess, "check_output", side_effect=[version, build]):
            return inventory.describe(self.binary)

    def test_build_rejects_another_pin_or_missing_dependency_list(self):
        for version, build in (("rclone v0.0.0", self.build), (self.version, ""),
                               (self.version, self.build.split("- example")[0])):
            with self.subTest(version=version, build=build), self.assertRaises(ValueError):
                self.record(version, build)

    def test_both_release_artifacts_must_match_their_inventory_and_the_checked_pin(self):
        data = self.record(self.version, self.build)
        self.assertEqual(data["modules"], {"example.org/module": "v1.2.3"})
        portable, manifest = self.root / "test.zip", self.root / "inventory.json"

        def package(component, content):
            with zipfile.ZipFile(portable, "w") as archive:
                archive.writestr("Spola/_internal/rclone.exe", content)
                archive.writestr("Spola/" + inventory.INVENTORY, json.dumps({"rclone": component}))

        def verify():
            inventory.verify_release(portable, manifest, self.binary)

        manifest.write_text(json.dumps({"rclone": data}), encoding="utf-8")
        package(data, b"fixture")
        verify()
        package(data, b"changed")
        with self.assertRaises(ValueError):
            verify()
        package(dict(data, version="v0.0.0"), b"fixture")
        with self.assertRaises(ValueError):
            verify()
        package(data, b"fixture")
        self.binary.write_bytes(b"changed")
        with self.assertRaises(ValueError):
            verify()
