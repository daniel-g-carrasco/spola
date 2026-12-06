#!/usr/bin/env python3
"""Koofr's activity feed as a doorbell: which pairs a change concerns, our
own changes ignored, a full page treated as "everything changed"."""

import base64
import itertools
import ssl
import sys
import tempfile
import unittest
import urllib.request
from pathlib import Path
from unittest import mock

import _setup  # noqa: F401

from spola.app import koofr_api, services, updates
from spola.app.config import Pair
from spola.app.koofr_api import ACTIVITY_LIMIT, Activity, folder_url, touched_pairs, user_agent, web_url

PAIRS = [Pair("work", "/h/data/work", "/data/work"), Pair("photos", "/h/p", "/data/media/photos"),
         Pair("test", "/h/s/t", "/spola-test")]
MOUNT = "m-1"


# a self-signed CA made for this test only (openssl req -x509, EC P-256, CN "Spola test CA")
CERT = (
    "MIIBZjCCAQygAwIBAgIUYhP4LPjgk2iqEJ+pjWTP3QIfK7cwCgYIKoZIzj0EAwIwGDEWMBQGA1UEAwwNU3BvbGEgdGVzdCBD"
    "QTAgFw0yNjEyMDYxNzA1MzFaGA8yMTI2MTExMjE3MDUzMVowGDEWMBQGA1UEAwwNU3BvbGEgdGVzdCBDQTBZMBMGByqGSM49"
    "AgEGCCqGSM49AwEHA0IABCINqcRz/3+jkSOwuwNUlh0nursXOyvDeCaJPxYuocsX9IIloEmJuQBje3ZFQqcvYzUJnBAWRM4a"
    "n4uiw/gNSEajMjAwMB0GA1UdDgQWBBRv6fu+0jS1hHq1aAbY1ItFPYX5+jAPBgNVHRMBAf8EBTADAQH/MAoGCCqGSM49BAMC"
    "A0gAMEUCIDZZsiVQpldSsLXd0DGK+FhJXK4NEdy5Jni/GuC8HBKTAiEA/IZsZg++slZVl2WhMuPkGoK9KUkRdHvGjlu6ujNd"
    "lUQ="
)


_ids = itertools.count(1)


def act(path, new_path="", agent="Koofr web", mount=MOUNT):
    i = next(_ids)
    return Activity(str(i), 1000 + i, "file_uploaded", mount, path, new_path, agent)


class TouchedPairsTest(unittest.TestCase):
    def touched(self, *acts, instance="abcd1234"):
        return touched_pairs(list(acts), PAIRS, MOUNT, instance)

    def test_paths_map_to_pairs(self):
        self.assertEqual(self.touched(act("/data/work/a.txt")), ({"work"}, False))
        self.assertEqual(self.touched(act("/data/workshop/a.txt")), (set(), False))   # prefix, not parent
        self.assertEqual(self.touched(act("/data/media/photos")), ({"photos"}, False))
        self.assertEqual(self.touched(act("/elsewhere/x", "/spola-test/x")), ({"test"}, False))   # moved in
        self.assertEqual(self.touched(act("/data")), ({"work", "photos"}, False))     # a parent changed

    def test_own_changes_and_other_mounts_are_ignored(self):
        mine = act("/data/work/a.txt", agent=user_agent("abcd1234"))
        self.assertIn("abcd1234", mine.user_agent)
        self.assertEqual(self.touched(mine), (set(), False))
        self.assertEqual(self.touched(act("/data/work/a.txt", mount="dropbox")), (set(), False))
        # another computer running Spola has another instance id: not ignored
        self.assertEqual(self.touched(act("/data/work/a.txt", agent=user_agent("ffff0000"))), ({"work"}, False))

    def test_full_page_means_everything(self):
        acts = [act("/elsewhere/x") for _ in range(ACTIVITY_LIMIT)]
        self.assertEqual(self.touched(*acts), ({"work", "photos", "test"}, True))

    def test_web_url(self):
        self.assertEqual(web_url("m-1", "/spola-test/a b"), "https://app.koofr.net/app/storage/m-1?path=%2Fspola-test%2Fa+b")

    def test_folder_url_is_the_folder_holding_the_file(self):
        base = "https://app.koofr.net/app/storage/m-1?path="
        self.assertEqual(folder_url("m-1", "/data/imports", "Foto/2025/a.jpg"), base + "%2Fdata%2Fimports%2FFoto%2F2025")
        self.assertEqual(folder_url("m-1", "/data/imports", "a.jpg"), base + "%2Fdata%2Fimports")
        self.assertEqual(folder_url("m-1", "/", "a.jpg"), base + "%2F")
        self.assertEqual(web_url("", "/x"), "https://app.koofr.net/app/storage")


class TlsTest(unittest.TestCase):
    """MN-10: Koofr's calls and the update check trust the same
    certificates, the frozen build's bundle included (updates.ssl_context)."""

    def test_koofr_uses_the_update_checks_context(self):
        made = object()
        with mock.patch.object(updates, "ssl_context", return_value=made), \
                mock.patch.object(koofr_api.urllib.request, "build_opener") as build:
            koofr_api._open(urllib.request.Request("https://app.koofr.net/api/v2/mounts"), 1)
        handler = build.call_args.args[0]
        self.assertIs(handler._context, made)

    def test_the_bundle_of_the_frozen_build_reaches_both(self):
        pem = ssl.DER_cert_to_PEM_cert(base64.b64decode(CERT))
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "certs").mkdir()
            (Path(tmp) / "certs" / "ca-bundle.crt").write_text(pem)
            contexts = []
            with mock.patch.object(sys, "frozen", True, create=True), \
                    mock.patch.object(sys, "_MEIPASS", tmp, create=True), \
                    mock.patch.object(koofr_api.urllib.request, "build_opener") as build, \
                    mock.patch.object(updates.urllib.request, "urlopen") as urlopen:
                koofr_api._open(urllib.request.Request("https://app.koofr.net/api/v2/mounts"), 1)
                contexts.append(build.call_args.args[0]._context)
                updates._get(services.project(), "https://api.github.com/x", 1)
                contexts.append(urlopen.call_args.kwargs["context"])
        bundled = [c.get_ca_certs(binary_form=True) for c in contexts]
        # (on Windows the default context holds the system's certificates too)
        self.assertIn(base64.b64decode(CERT), bundled[0])
        self.assertEqual(sorted(bundled[0]), sorted(bundled[1]))


class RedirectTest(unittest.TestCase):
    def test_the_password_follows_a_redirect_only_to_the_same_host_over_https(self):
        def follow(newurl):
            request = urllib.request.Request("https://app.koofr.net/api/v2/mounts",
                                             headers={"Authorization": "Basic secret"})
            return koofr_api._PasswordStaysHome().redirect_request(request, None, 302, "Found", {}, newurl)
        self.assertEqual(follow("https://app.koofr.net/api/v2/mounts/").get_header("Authorization"), "Basic secret")
        self.assertIsNone(follow("https://elsewhere.example/api").get_header("Authorization"))
        self.assertIsNone(follow("http://app.koofr.net/api/v2/mounts").get_header("Authorization"))


if __name__ == "__main__":
    unittest.main()
