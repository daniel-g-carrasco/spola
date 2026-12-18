# SPDX-License-Identifier: GPL-3.0-or-later
import contextlib
import hashlib
import importlib.util
import io
import shutil
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

TOOL = Path(__file__).resolve().parents[1] / "tools" / "check_public.py"
spec = importlib.util.spec_from_file_location("check_public", TOOL)
checker = importlib.util.module_from_spec(spec)
spec.loader.exec_module(checker)


class PublicSnapshot(unittest.TestCase):
    def test_rules(self):
        for text in ("C:" + r"\Users\demo", "C:" + r"\\Users\\demo", "/home/" + "demo",
                     "/var/" + "home/", "I:" + "\\", "person@" + "somewhere.dev",
                     "API_TOKEN=" + "abc123xyz", "postgres://" + "person:abc123xyz@localhost/db",
                     "ghp_" + "a" * 36, "AKIA" + "A" * 16,
                     "-----BEGIN " + "OPENSSH PRIVATE KEY-----", 'password = "' + "Q9abc789" + '"'):
            with self.subTest(text=text):
                self.assertIsNotNone(checker.category(text, set()))
        self.assertIsNone(checker.category("test@example.org", set()))

    @unittest.skipUnless(shutil.which("git"), "git is not installed here (MSYS2 without git)")
    def test_index_and_redaction(self):
        with tempfile.TemporaryDirectory() as tmp:
            def git(*args):
                subprocess.run(["git", *args], cwd=tmp, check=True, capture_output=True)

            def scan():
                return subprocess.run([sys.executable, TOOL], cwd=tmp, capture_output=True, text=True, check=False)

            git("init")
            secret = "ghp_" + "a" * 36
            file = Path(tmp, "note")
            file.write_bytes(secret.encode("utf-16"))
            git("add", "note")
            file.write_text("clean", encoding="utf-8")
            result = scan()
            self.assertEqual(result.returncode, 1, result.stderr)
            self.assertIn("possible credential", result.stdout)
            self.assertNotIn(secret, result.stdout)
            git("add", "note")
            self.assertEqual(scan().returncode, 0)


def archive(name, payload):
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr(name, payload)
    return buffer.getvalue()


class PushTests(unittest.TestCase):
    def test_reviewed_schema_line_does_not_exempt_other_uses(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "terms"
            path.write_text("demoKey\n12345", encoding="utf-8")
            rules = checker.local_rules(path)
            line = 'field = "demoKey"'
            technical = {hashlib.sha256(line.encode()).hexdigest()}
            self.assertFalse(checker.restricted(line, rules, technical))
            self.assertTrue(checker.restricted(line + " # demoKey", rules, technical))
            self.assertTrue(checker.restricted(line + "\nref12345", rules, technical))

    def test_a_wheel_must_be_readable_and_its_members_are_checked(self):
        with self.assertRaises(zipfile.BadZipFile):
            list(checker.contents("engine.whl", b"incomplete"))
        self.assertIn("probe", list(checker.contents("engine.whl", archive("source.py", b"probe"))))

    def test_archive_limits_and_invalid_inputs(self):
        for data in [b"broken", archive("file", b"0123456789")]:
            with self.assertRaises((ValueError, zipfile.BadZipFile)):
                list(checker.contents("source-snapshot.zip", data, budget=[5, 1]))

    @unittest.skipUnless(shutil.which("git"), "git is not installed")
    def test_new_private_branch_checks_previous_nested_zip_and_redacts(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "repo"
            rules = Path(tmp) / "rules"
            marker = "demo" + "Sensitive"
            rules.write_text(marker, encoding="utf-8")
            repo.mkdir()

            def git(*args):
                return subprocess.check_output(["git", "-C", repo, *args], stderr=subprocess.PIPE).decode().strip()

            git("init")
            git("config", "user.name", "Test")
            git("config", "user.email", "test@example.org")
            git("remote", "add", "origin", "https://example.org/private")
            item = repo / "snapshot"
            item.write_bytes(archive("file", b"safe"))
            git("add", "snapshot")
            git("commit", "-m", "Safe base")
            base = git("rev-parse", "HEAD")
            git("update-ref", "refs/remotes/origin/main", base)
            item.write_bytes(archive("inner.zip", archive("patch.diff", marker.upper().encode())))
            git("commit", "-am", "Add archive")
            item.write_bytes(archive("file", b"safe"))
            git("commit", "-am", "Clean tip")
            with contextlib.chdir(repo), contextlib.redirect_stderr(io.StringIO()) as errors:
                def check(tip, old):
                    line = f"HEAD {tip} refs/heads/test {old}"
                    return checker.pre_push("origin", [line], rules)

                zeros = "0" * len(base)
                self.assertEqual(check(base, zeros), 0)
                self.assertEqual(check(zeros, base), 0)
                for previous in [base, zeros]:
                    self.assertEqual(check(git("rev-parse", "HEAD"), previous), 1)
                self.assertNotIn(marker.lower(), errors.getvalue().lower())
                self.assertIn("blob", errors.getvalue())
                previous = git("rev-parse", "HEAD")
                git("commit", "--allow-empty", "-m", marker)
                git("commit", "--allow-empty", "-m", "Safe final message")
                self.assertEqual(check(git("rev-parse", "HEAD"), previous), 1)
                self.assertNotIn(marker.lower(), errors.getvalue().lower())
                self.assertIn("commit", errors.getvalue())
