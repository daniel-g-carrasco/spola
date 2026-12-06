"""One rclone, written in three places: the tests (test.yml), the Windows
build (windows.yml) and the Flatpak manifest, which reads no variables.
A version moved in two of them and not in the third would leave the CI
green and one package with another rclone. The reading is the advisory
check's (tools/check_rclone_advisories.py), so both read it one way."""
import re
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

import _setup

sys.path.insert(0, str(_setup.ROOT / "tools"))
import check_rclone_advisories as check  # noqa: E402

PLACES = (check.TEST_WORKFLOW, check.WINDOWS_WORKFLOW, check.MANIFEST)


class RclonePinsTest(unittest.TestCase):
    def copy(self) -> Path:
        """A folder with the three files as they are in this checkout."""
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        for place in PLACES:
            (root / place).parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(_setup.ROOT / place, root / place)
        return root

    def edit(self, root: Path, place: str, old: str, new: str, count: int = 0):
        path = root / place
        text = path.read_text(encoding="utf-8")
        self.assertIn(old, text)
        path.write_text(text.replace(old, new, count or -1), encoding="utf-8")

    def test_the_three_places_pin_the_same_rclone(self):
        found = check.pins()
        self.assertEqual(set(found), set(PLACES))
        self.assertEqual(len(set(found.values())), 1, found)
        self.assertEqual(check.packaged_version(), "v" + found[check.MANIFEST])

    def test_one_place_moved_alone_fails(self):
        version = check.pins()[check.MANIFEST]
        major, minor, patch = version.split(".")
        other = f"{major}.{minor}.{int(patch) + 1}"
        moves = {check.TEST_WORKFLOW: [f'RCLONE_VERSION: "{version}"'],
                 check.WINDOWS_WORKFLOW: [f'SPOLA_RCLONE_RELEASE: "{version}"'],
                 check.MANIFEST: [f"v{version}"]}
        for place, olds in moves.items():
            with self.subTest(place):
                root = self.copy()
                for old in olds:
                    self.edit(root, place, old, old.replace(version, other))
                with self.assertRaisesRegex(ValueError, "the rclone versions differ"):
                    check.packaged_version(root)

    def test_the_manifest_downloads_match_its_version(self):
        version = check.pins()[check.MANIFEST]
        for name in (f"rclone-v{version}.tar.gz", f"rclone-v{version}-vendor.tar.gz"):
            with self.subTest(name):
                root = self.copy()
                self.edit(root, check.MANIFEST, f"v{version}/{name}", f"v0.0.1/{name.replace(version, '0.0.1')}")
                with self.assertRaises(ValueError):
                    check.pins(root)
        root = self.copy()
        self.edit(root, check.MANIFEST, f"fs.Version=v{version}", "fs.Version=v0.0.1")
        with self.assertRaisesRegex(ValueError, "fs.Version"):
            check.pins(root)

    def test_a_download_that_does_not_use_the_variable_fails(self):
        root = self.copy()
        version = check.pins()[check.TEST_WORKFLOW]
        self.edit(root, check.TEST_WORKFLOW, "v${RCLONE_VERSION}/rclone-v${RCLONE_VERSION}",
                  f"v{version}/rclone-v{version}", count=1)
        with self.assertRaisesRegex(ValueError, "does not use RCLONE_VERSION"):
            check.pins(root)
        root = self.copy()
        self.edit(root, check.WINDOWS_WORKFLOW, "download/v${SPOLA_RCLONE_RELEASE}", f"download/v{version}", count=1)
        with self.assertRaisesRegex(ValueError, "does not use SPOLA_RCLONE_RELEASE"):
            check.pins(root)

    def test_a_missing_checksum_fails(self):
        for place, variable in ((check.TEST_WORKFLOW, "RCLONE_LINUX_SHA256"),
                                (check.WINDOWS_WORKFLOW, "SPOLA_RCLONE_SHA256")):
            with self.subTest(place):
                root = self.copy()
                text = (root / place).read_text(encoding="utf-8")
                (root / place).write_text(re.sub(rf'{variable}: "[0-9a-f]+"', f'{variable}: "abc"', text),
                                          encoding="utf-8")
                with self.assertRaisesRegex(ValueError, variable):
                    check.pins(root)


if __name__ == "__main__":
    unittest.main()
