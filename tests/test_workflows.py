"""What the workflows promise about themselves, read from their text (no
YAML library: the standard library only). Each rule here was once broken
or missing (the audits of 06/12/2026): a list of GTK test modules that
had lost three, ruff without a version, the Flatpak container by a tag
that moves, a checkout that kept its token, a tool installed in the step
that held the signing key, the signing jobs without an environment of
their own, the scan of secrets that missed the pushes to main; and since
07/12/2026 one approval per release: three signing jobs had asked for
three."""

import re
import unittest

import _setup

WORKFLOWS = _setup.ROOT / ".github" / "workflows"
KEYS = ("secrets.MINISIGN_SECRET_KEY", "secrets.FLATPAK_GPG_PRIVATE_KEY")


def text(name: str) -> str:
    return (WORKFLOWS / name).read_text(encoding="utf-8")


def jobs(name: str) -> dict[str, str]:
    """{job: its lines} of a workflow."""
    body = text(name).split("\njobs:\n", 1)[1]
    found = re.split(r"^  ([\w-]+):\s*\n", body, flags=re.MULTILINE)
    return dict(zip(found[1::2], found[2::2], strict=True))


def steps(job: str) -> list[str]:
    return ["      - " + step for step in re.split(r"^      - ", job, flags=re.MULTILINE)[1:]]


def every_job():
    for path in sorted(WORKFLOWS.glob("*.yml")):
        for name, job in jobs(path.name).items():
            yield f"{path.name} {name}", job


class WorkflowsTest(unittest.TestCase):
    def test_ruff_is_one_version_with_its_hash_and_the_models_rules(self):
        pin = r"ruff==[0-9.]+ --hash=sha256:[0-9a-f]{64}"
        self.assertEqual(re.findall(pin, text("test.yml")), re.findall(pin, text("security.yml")))
        self.assertEqual(len(re.findall(pin, text("test.yml"))), 1)
        self.assertIn("--require-hashes", jobs("test.yml")["core"])
        self.assertRegex(jobs("test.yml")["core"], r'ruff"? check --config tools/ruff\.toml \.')
        # never on PATH: the venv's python3 would run the tests, without PyGObject
        self.assertNotRegex(jobs("test.yml")["core"], r"ruff/bin\"? >> \"?\$GITHUB_PATH")
        self.assertNotRegex(text("test.yml"), r"pipx install ruff")
        version = tuple(int(n) for n in re.search(r"ruff==([0-9.]+)", text("test.yml")).group(1).split("."))
        rules = (_setup.ROOT / "tools" / "ruff.toml").read_text(encoding="utf-8")
        low, high = re.search(r'required-version = ">=([0-9.]+),<([0-9.]+)"', rules).groups()
        self.assertTrue(tuple(map(int, low.split("."))) <= version < tuple(map(int, high.split("."))))

    def test_the_gtk_job_runs_every_test_and_fails_on_the_wrong_skips(self):
        gtk = jobs("test.yml")["gtk"]
        self.assertIn("xvfb-run -a python3", gtk)
        self.assertIn('argv=["unittest", "discover", "-s", ".", "-v"]', gtk)
        self.assertIn("os._exit(", gtk)                                  # GTK must not keep it alive at the end
        self.assertNotRegex(gtk, r"-m unittest -v test_")              # no list of modules to forget one
        self.assertIn("""grep -E "skipped '(GTK 4 and libadwaita|no display|rclone)" ../gtk-tests.log""", gtk)
        self.assertIn("> ../gtk-tests.log 2>&1 || rc=$?", gtk)            # a file, not a pipe a leftover can hold
        self.assertNotIn("| tee", gtk)
        self.assertIn('test "$rc" -eq 0', gtk)

    def test_the_flatpak_container_is_one_image_by_digest(self):
        images = {}
        for path in sorted(WORKFLOWS.glob("*.yml")):
            for image in re.findall(r"^ +image: (ghcr\.io/\S+)$", text(path.name), re.MULTILINE):
                images.setdefault(image, []).append(path.name)
        self.assertEqual(len(images), 1, images)
        image, where = next(iter(images.items()))
        self.assertRegex(image, r"@sha256:[0-9a-f]{64}$")
        self.assertEqual(sorted(where), ["build.yml"])

    def test_every_checkout_leaves_no_token_behind(self):
        for name, job in every_job():
            for step in steps(job):
                if "uses: actions/checkout@" in step:
                    with self.subTest(name):
                        self.assertIn("persist-credentials: false", step)

    def test_one_job_signs_in_the_release_environment_on_a_tag(self):
        # one approval per release: the builds sign nothing, the final job
        # of release.yml signs everything (minisign and GPG)
        signing = sorted(name for name, job in every_job() if any(key in job for key in KEYS))
        self.assertEqual(signing, ["release.yml release"])
        environments = sorted(name for name, job in every_job() if re.search(r"(?m)^    environment:", job))
        self.assertEqual(environments, ["release.yml release"])
        release = jobs("release.yml")["release"]
        self.assertRegex(release, r"(?m)^    environment: release$")
        self.assertIn("    if: startsWith(github.ref, 'refs/tags/v')\n", release)
        gate = jobs("release.yml")["advisories"]
        self.assertIn("    needs: [build, windows]\n", gate)
        self.assertIn("uses: ./.github/workflows/rclone-advisories.yml", gate)
        self.assertIn("  workflow_call:", text("rclone-advisories.yml"))
        self.assertIn("    needs: [build, windows, advisories]\n", release)
        self.assertLess(release.index("tools/spola_inventory.py verify"), release.index("tools/minisign_sign.sh"))
        self.assertLess(release.index("ostree init --repo=imported"), release.index("flatpak build-import-bundle"))
        self.assertIn("tools/spola_inventory.py record", text("windows.yml"))
        on = text("release.yml").split("\non:\n", 1)[1].split("\n\n", 1)[0]
        self.assertEqual(on, '  push:\n    tags: ["v*"]')
        # the builds it calls get no secret, and only it can write
        self.assertNotIn("secrets: inherit", text("release.yml"))
        writing = sorted(name for name, job in every_job() if "contents: write" in job)
        self.assertEqual(writing, ["release.yml release"])
        for path in sorted(WORKFLOWS.glob("*.yml")):
            if path.name != "test.yml":          # called only, with its caller's token
                with self.subTest(path.name):
                    self.assertIn("\npermissions:\n  contents: read\n", text(path.name))

    def test_no_step_with_a_key_installs_or_downloads_anything(self):
        for name, job in every_job():
            for step in steps(job):
                if any(key in step for key in KEYS):
                    with self.subTest(name, step=step.splitlines()[0]):
                        self.assertNotRegex(step, r"apt-get|dnf |pip |pipx |curl |wget |npm ")

    def test_every_minisign_signature_comes_from_the_one_script(self):
        for name, job in every_job():
            for step in steps(job):
                if "secrets.MINISIGN_SECRET_KEY" in step:
                    with self.subTest(name):
                        self.assertIn("tools/minisign_sign.sh ", step)
                        self.assertNotIn("minisign -S", step)
        release = jobs("release.yml")["release"]
        self.assertIn("tools/minisign_sign.sh release/spola.flatpak \\\n", release)
        self.assertIn('gh release upload "$tag" release/* ', release)

    def test_security_scans_main_too(self):
        security = text("security.yml")
        on = security.split("\non:\n", 1)[1].split("\npermissions:", 1)[0]
        self.assertIn("  pull_request:\n", on)
        self.assertIn("  push:\n    branches: [main]\n", on)
        self.assertIn("github.event.pull_request.base.sha || github.event.before", security)


if __name__ == "__main__":
    unittest.main()
