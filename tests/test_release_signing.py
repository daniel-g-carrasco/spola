"""The release files are signed by one script, tools/minisign_sign.sh,
which the one signing job calls (the final job of release.yml: the
Flatpak, the installer and the zip). It reads the public key the installed app trusts
from src/spola/__init__.py, so a secret key that is not Spola's stops the
step before anything is uploaded. Run here with a key of the test's own;
skipped where minisign or sh are missing."""

import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

import _setup
from spola import PUBLIC_KEY
from spola.app import minisign

SCRIPT = _setup.ROOT / "tools" / "minisign_sign.sh"
MINISIGN = shutil.which("minisign")
SH = shutil.which("sh")


@unittest.skipUnless(MINISIGN and SH, "minisign and sh are needed to sign")
class SigningScriptTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        keys = self.tmp / "keys"
        keys.mkdir()
        # an Ed25519 key, as Spola's: minisign 2 makes SLH-DSA keys unless
        # told -E, which the older ones (Ubuntu's) do not know
        for extra in (["-E"], []):
            made = subprocess.run([MINISIGN, "-G", *extra, "-W", "-f", "-p", str(keys / "pub"), "-s", str(keys / "sec")],
                                  capture_output=True, stdin=subprocess.DEVNULL)
            if made.returncode == 0:
                break
        self.assertEqual(made.returncode, 0, made.stderr)
        self.public = (keys / "pub").read_text(encoding="utf-8").splitlines()[1]
        self.secret = (keys / "sec").read_text(encoding="utf-8")
        self.runner_temp = self.tmp / "runner"
        self.runner_temp.mkdir()
        self.file = self.tmp / "spola.flatpak"
        self.file.write_bytes(b"not really a flatpak\n")

    def checkout_with(self, public: str) -> Path:
        """A checkout of the script whose app trusts that public key."""
        root = self.tmp / "checkout"
        (root / "tools").mkdir(parents=True)
        (root / "src" / "spola").mkdir(parents=True)
        shutil.copyfile(SCRIPT, root / "tools" / SCRIPT.name)
        (root / "src" / "spola" / "__init__.py").write_text(f'PUBLIC_KEY = "{public}"\n', encoding="utf-8")
        return root / "tools" / SCRIPT.name

    def sign(self, script: Path, secret: str | None):
        env = {k: v for k, v in os.environ.items() if k != "MINISIGN_SECRET_KEY"}
        env.update(RUNNER_TEMP=str(self.runner_temp), PATH=os.pathsep.join([str(Path(MINISIGN).parent),
                                                                             env.get("PATH", "")]))
        if secret is not None:
            env["MINISIGN_SECRET_KEY"] = secret
        return subprocess.run([SH, str(script), str(self.file)], env=env, capture_output=True, text=True,
                              stdin=subprocess.DEVNULL)

    def verified(self) -> str:
        digest = minisign.blake2b()
        digest.update(self.file.read_bytes())
        signature = Path(f"{self.file}.minisig").read_text(encoding="utf-8")
        return minisign.verify(digest.digest(), signature, self.public)

    def test_a_file_is_signed_and_the_signature_names_it(self):
        done = self.sign(self.checkout_with(self.public), self.secret)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn("file:spola.flatpak hashed", self.verified())
        self.assertEqual(list(self.runner_temp.iterdir()), [])          # the key file is gone

    def test_the_secret_without_its_comment_line_works_too(self):
        bare = "\n".join(self.secret.splitlines()[1:])
        done = self.sign(self.checkout_with(self.public), bare)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn("file:spola.flatpak", self.verified())

    def test_a_key_that_is_not_spolas_stops_the_step(self):
        # the real script: it checks with Spola's own key, which this secret is not
        self.assertNotEqual(self.public, PUBLIC_KEY)
        done = self.sign(SCRIPT, self.secret)
        self.assertNotEqual(done.returncode, 0)
        self.assertEqual(list(self.runner_temp.iterdir()), [])

    def test_no_secret_no_signature(self):
        done = self.sign(self.checkout_with(self.public), None)
        self.assertNotEqual(done.returncode, 0)
        self.assertIn("MINISIGN_SECRET_KEY is empty", done.stderr)
        self.assertFalse(Path(f"{self.file}.minisig").exists())


class ScriptKeyTest(unittest.TestCase):
    def test_the_script_reads_the_key_spola_trusts(self):
        text = SCRIPT.read_text(encoding="utf-8")
        self.assertIn('"$root/src/spola/__init__.py"', text)
        self.assertNotIn("RW", text.replace("RW[A-Za-z0-9+/]", ""))     # no key written in the script
        init = (_setup.ROOT / "src" / "spola" / "__init__.py").read_text(encoding="utf-8")
        self.assertIn(f'\nPUBLIC_KEY = "{PUBLIC_KEY}"\n', init)        # the line the script reads


if __name__ == "__main__":
    unittest.main()
