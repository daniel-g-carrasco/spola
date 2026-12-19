"""The components adopted by this application must have recorded fingerprints."""

import json
import tempfile
import unittest
from pathlib import Path

import _setup

REQUIRED = {
    "gtk/comune/src/gui/input_style.py",
    "gtk/comune/tools/release_gate.py",
    "gtk/comune/tools/downloads.py",
    "gtk/comune/tools/windows_source_inputs.py",
    "gtk/comune/tools/linux_source_inputs.py",
    "gtk/comune/tests/test_release_sources.py",
    "gtk/comune/tests/test_collect_sources.py",
    "gtk/comune/tools/collect_sources.py",
    "gtk/comune/tests/test_package_inventory.py",
    "gtk/comune/tools/package_inventory.py",
    "gtk/comune/tools/check_alignment.py",
    "gtk/comune/src/gui/sizing.py",
    "gtk/comune/src/gui/secondaries.py",
    "gtk/comune/tests/test_secondary_geometry.py",
    "gtk/comune/tests/test_release_dialog.py",
    "gtk/comune/src/gui/release_dialog.py",
    "gtk/comune/src/gui/about_widgets.py",
    "gtk/comune/src/gui/update_widgets.py",
}


def missing_components(root):
    path = root / "impronte" / "gtk.json"
    if not path.is_file():
        return REQUIRED
    manifest = json.loads(path.read_text(encoding="utf-8"))
    if manifest.get("group") != "gtk":
        return REQUIRED
    present = {entry["source"] for entry in manifest.get("files", []) if entry.get("sha256")}
    return REQUIRED - present


class GtkComponents(unittest.TestCase):
    def test_this_app_requires_the_gtk_group(self):
        self.assertEqual(missing_components(_setup.ROOT), set())

    def test_missing_and_empty_manifests_report_the_required_components(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            self.assertEqual(missing_components(root), REQUIRED)
            manifest = root / "impronte" / "gtk.json"
            manifest.parent.mkdir()
            manifest.write_text('{"group":"gtk","files":[]}', encoding="utf-8")
            self.assertEqual(missing_components(root), REQUIRED)
