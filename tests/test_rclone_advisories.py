"""The rclone shipped by Spola, against OSV and the advisories of rclone's
own repository (tools/check_rclone_advisories.py). No network: the
answers are stand-ins, the GitHub one the real list of 06/12/2026
(fixtures/rclone-advisories-2026-12-06.json, trimmed to what is read)."""
import contextlib
import io
import json
import os
import re
import sys
import unittest
from urllib.error import URLError
from unittest.mock import patch

import _setup

sys.path.insert(0, str(_setup.ROOT / "tools"))
import check_rclone_advisories as check  # noqa: E402

TODAY = json.loads((_setup.FIXTURES / "rclone-advisories-2026-12-06.json").read_text(encoding="utf-8"))
# the seven of 06/11/2026 that cover 1.75.2, fixed in 1.76.0 (sicurezza.md, S-01)
SEVEN = {"GHSA-66qv-66mg-9h74", "GHSA-hwj7-wp9g-wrv9", "GHSA-f8p4-8g4j-q3m2", "GHSA-3xpx-hjg2-vrjh",
         "GHSA-vmgx-g9c5-669p", "GHSA-m97j-7x65-wh93", "GHSA-r5wv-vqqh-2r9c"}


class Answer:
    """What urlopen gives back: a body and the headers."""

    def __init__(self, body, link=""):
        self.body = body if isinstance(body, bytes) else json.dumps(body).encode("utf-8")
        self.headers = {"Link": link} if link else {}

    def read(self, limit=-1):
        return self.body

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class Network:
    """The three addresses the check asks, answered from here; every
    request is kept."""

    def __init__(self, osv=None, github=None, latest="v1.76.0", pages=None):
        self.osv = osv if osv is not None else {}
        self.github = TODAY if github is None else github
        self.latest = latest
        self.pages = pages or {}
        self.requests = []

    def __call__(self, request, timeout=None):
        self.requests.append(request)
        url = request.full_url
        if url == check.QUERY_URL:
            return self.osv if isinstance(self.osv, Answer) else Answer(self.osv)
        if url in self.pages:
            return self.pages[url]
        if url == check.ADVISORIES_URL:
            return self.github if isinstance(self.github, Answer) else Answer(self.github)
        if url == check.LATEST_URL:
            return Answer({"tag_name": self.latest})
        raise AssertionError(f"unexpected address {url}")


def run(version, network):
    """(exit code, what was printed) of the check with that pinned version."""
    out = io.StringIO()
    with (
        patch.object(check, "packaged_version", return_value=version),
        patch.object(check, "urlopen", network),
        contextlib.redirect_stdout(out),
        contextlib.redirect_stderr(out),
    ):
        code = check.main()
    return code, out.getvalue()


def github_lines(text):
    return set(re.findall(r"^GitHub: \S+/advisories/(GHSA-[0-9a-z-]+) ", text, re.MULTILINE))


class RcloneAdvisoriesTest(unittest.TestCase):
    def setUp(self):
        patcher = patch.dict(os.environ)
        patcher.start()
        self.addCleanup(patcher.stop)
        os.environ.pop("GITHUB_TOKEN", None)

    def test_1_75_2_fails_on_the_seven_advisories_of_rclone_repository(self):
        code, out = run("v1.75.2", Network())
        self.assertEqual(code, 1)
        self.assertEqual(github_lines(out), SEVEN)
        self.assertNotIn("To read by hand", out)
        self.assertIn("A newer rclone exists: v1.76.0.", out)

    def test_1_76_0_passes_the_loose_ranges_closed_by_their_patched_version(self):
        # GHSA-66qv says "<= 1.76.0" and GHSA-r5wv ">= 1.59.0", both fixed in
        # 1.76.0 (checked in rclone's code: proxy.go and xattr.go of v1.76.0)
        code, out = run("v1.76.0", Network())
        self.assertEqual(code, 0, out)
        self.assertEqual(github_lines(out), set())
        self.assertIn("No advisory from OSV or rclone's repository covers v1.76.0.", out)
        self.assertNotIn("newer", out)

    def test_an_older_version_also_meets_the_october_ones(self):
        applies, unknown = self.with_network(Network(), check.github_advisories, "v1.75.1")
        ids = {item["id"] for item in applies}
        self.assertTrue(SEVEN < ids)
        self.assertIn("GHSA-w33h-3qgq-8mv8", ids)      # selfupdate, fixed in 1.75.2
        self.assertEqual(unknown, [])

    def test_osv_advisory_is_reported(self):
        code, out = run("v1.76.0", Network(osv={"vulns": [{"id": "TEST-RCLONE-1"}]}))
        self.assertEqual(code, 1)
        self.assertIn("https://osv.dev/vulnerability/TEST-RCLONE-1", out)

    def test_osv_is_asked_for_the_pinned_version(self):
        network = Network()
        run("v1.76.0", network)
        osv = [r for r in network.requests if r.full_url == check.QUERY_URL]
        self.assertEqual([json.loads(r.data) for r in osv],
                         [{"package": {"ecosystem": "Go", "name": "github.com/rclone/rclone"}, "version": "v1.76.0"}])

    def test_the_forms_of_github_ranges(self):
        v = check.parse_version
        cases = [(">= 1.56.0, <= 1.75.2", "1.75.2", True), (">= 1.56.0, <= 1.75.2", "1.76.0", False),
                 (">=1.46.0, <= 1.75.2", "1.46.0", True), ("< 1.76.0", "1.75.2", True), ("< 1.76.0", "1.76.0", False),
                 (">=v1.68.0 <= 1.75.1", "1.70.0", True), (">=v1.68.0 <= 1.75.1", "1.67.9", False),
                 (">= 1.59.0", "1.80.0", True), ("= v1.75.0", "1.75.0", True), ("= v1.75.0", "1.75.1", False),
                 (">= 1.37, <= 1.74.1", "1.37.0", True), (">= v1.56.0, <= v1.75.1", "1.75.2", False),
                 (">=a", "1.0.0", None), ("all versions < fixed", "1.0.0", None),
                 ("v1.74.0-240", "1.74.0", None), ("From 1.59.0 to 1.68.1", "1.60.0", None), ("", "1.0.0", None)]
        for text, version, expected in cases:
            with self.subTest(text=text, version=version):
                self.assertIs(check.in_range(v(version), text), expected)

    def test_patched_version_decides_a_loose_or_unread_range(self):
        v = check.parse_version
        loose = {"vulnerable_version_range": ">= 1.51.0, <= 1.76.0", "patched_versions": "v1.76.0"}
        self.assertTrue(check.affects(v("1.75.2"), loose))
        self.assertFalse(check.affects(v("1.76.0"), loose))
        unread = {"vulnerable_version_range": "all versions < fixed", "patched_versions": "1.75.1"}
        self.assertTrue(check.affects(v("1.75.0"), unread))
        self.assertFalse(check.affects(v("1.75.1"), unread))
        self.assertIsNone(check.affects(v("1.76.0"), {"vulnerable_version_range": "some", "patched_versions": None}))

    def test_an_advisory_that_cannot_be_judged_fails_the_check(self):
        odd = [{"ghsa_id": "GHSA-aaaa-bbbb-cccc", "severity": "high", "summary": "odd",
                "vulnerabilities": [{"vulnerable_version_range": "every release", "patched_versions": None}]}]
        code, out = run("v1.76.0", Network(github=odd))
        self.assertEqual(code, 1)
        self.assertIn("To read by hand (range not understood): "
                      "https://github.com/rclone/rclone/security/advisories/GHSA-aaaa-bbbb-cccc", out)

    def test_a_withdrawn_advisory_does_not_count(self):
        gone = [{"ghsa_id": "GHSA-aaaa-bbbb-cccc", "severity": "high", "summary": "gone",
                 "withdrawn_at": "2026-11-07T00:00:00Z",
                 "vulnerabilities": [{"vulnerable_version_range": "< 9.0.0", "patched_versions": None}]}]
        self.assertEqual(run("v1.76.0", Network(github=gone))[0], 0)

    def test_a_newer_rclone_is_said_without_failing(self):
        code, out = run("v1.76.0", Network(latest="v1.77.0"))
        self.assertEqual(code, 0)
        self.assertIn("A newer rclone exists: v1.77.0.", out)

    def test_github_pages_are_followed_on_github_only(self):
        second = check.GITHUB_API + "/security-advisories?per_page=100&page=2"
        last = [TODAY[0]]           # GHSA-hwj7, covers 1.75.2
        network = Network(github=Answer([], link=f'<{second}>; rel="next", <{second}>; rel="last"'),
                          pages={second: Answer(last)})
        code, out = run("v1.75.2", network)
        self.assertEqual(code, 1)
        self.assertEqual(github_lines(out), {"GHSA-hwj7-wp9g-wrv9"})
        elsewhere = Network(github=Answer([], link='<https://example.com/next>; rel="next"'))
        code, out = run("v1.75.2", elsewhere)
        self.assertEqual(code, 2)
        self.assertIn("pagination leads elsewhere", out)

    def test_the_token_goes_to_github_only_and_only_when_set(self):
        network = Network()
        run("v1.76.0", network)
        self.assertFalse([r for r in network.requests if r.has_header("Authorization")])
        os.environ["GITHUB_TOKEN"] = "fixture-token"
        network = Network()
        run("v1.76.0", network)
        for request in network.requests:
            with self.subTest(request.full_url):
                if request.full_url.startswith(check.GITHUB_API):
                    self.assertEqual(request.get_header("Authorization"), "Bearer fixture-token")
                else:
                    self.assertFalse(request.has_header("Authorization"))

    def test_network_and_invalid_responses_exit_without_claiming_a_clean_scan(self):
        for network in (Network(osv=Answer(b"")), Network(osv={"vulns": [{"id": None}]}),
                        Network(github={"message": "Not Found"}), Network(github=[{"ghsa_id": "x"}]),
                        Network(latest="latest")):
            with self.subTest(network=network.__dict__):
                code, out = run("v1.76.0", network)
                self.assertEqual(code, 2)
                self.assertIn("rclone advisory check unavailable", out)
                self.assertNotIn("No advisory", out)

        def offline(request, timeout=None):
            raise URLError("offline fixture")
        code, out = run("v1.76.0", offline)
        self.assertEqual(code, 2)
        self.assertNotIn("No advisory", out)

    def with_network(self, network, function, *args):
        with patch.object(check, "urlopen", network):
            return function(*args)


if __name__ == "__main__":
    unittest.main()
