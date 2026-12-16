import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch
import zipfile

from consume_vcpkg_bundle import download_candidate, prepare, select, unpack_transport, REPO, SIGNER
from vcpkg_bundle import verify_digest, restore

SOURCE = "b1af662d0b43fd238b9379dc3934642d0b970bea"
VCPKG = "9e593bb18ea69cc5095e012465dcd675a822ed0d"
PRODUCER = "1e36801e5b5a5d4216dcb6acb0f8c0b359f6c392"
ENTRY = dict(platform="linux", source_sha=SOURCE, vcpkg_sha=VCPKG,
             producer_sha=PRODUCER, producer_ref="refs/tags/vcpkg-deps-test",
             artifact_id=17027529067, run_id=49854898952,
             sha256="b6bef028cb117f2f3c42f33d9fa03afcea6179a014174bc9ee66a79f35e86baf")


class ConsumerTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.policy = self.root / "policy.json"

    def write(self, *entries):
        self.policy.write_text(json.dumps({"version": 1, "bundles": entries}), encoding="utf-8")

    def consume(self, platform="linux", source=SOURCE, vcpkg=VCPKG):
        return prepare(self.policy, platform, source, vcpkg, self.root)

    @patch("consume_vcpkg_bundle.download_candidate")
    def test_no_authorization(self, download):
        self.write()
        self.assertEqual(self.consume(), "clear")
        self.write(ENTRY)
        for kwargs in ({"platform": "windows"}, {"source": "a"*40}, {"vcpkg": "b"*40}):
            self.assertEqual(self.consume(**kwargs), "clear")
        self.write(dict(ENTRY, producer_ref="refs/heads/issue-32/vcpkg-dependency-producer"))
        self.assertEqual(self.consume(), "clear")
        self.write(ENTRY, ENTRY)
        self.assertEqual(self.consume(), "clear")
        download.assert_not_called()

    @patch("consume_vcpkg_bundle.restore")
    @patch("consume_vcpkg_bundle.download_candidate")
    def test_read_only_exact_policy(self, download, verify):
        self.write(ENTRY)
        download.return_value = self.root / "candidate.zip"
        def extract(archive, dest, *args):
            dest.mkdir()
        verify.side_effect = extract
        result = self.consume()
        self.assertTrue(result.startswith("clear;files,"))
        self.assertTrue(result.endswith(",read"))
        self.assertEqual(verify.call_args.args[2:],
                         (ENTRY["sha256"], REPO, SIGNER, PRODUCER, ENTRY["producer_ref"]))
        self.assertEqual(download.call_args.args[0], ENTRY)
        self.assertNotEqual(self.consume(), result)

    @patch("consume_vcpkg_bundle.download_candidate")
    def test_failed_download_fallback(self, download):
        self.write(ENTRY)
        for error in (OSError("missing"), subprocess.TimeoutExpired("gh", 120),
                      subprocess.CalledProcessError(1, "gh"), zipfile.BadZipFile("bad")):
            download.side_effect = error
            self.assertEqual(self.consume(), "clear")

    @patch("consume_vcpkg_bundle.restore", side_effect=ValueError("digest mismatch"))
    @patch("consume_vcpkg_bundle.download_candidate")
    def test_failed_verification_fallback(self, download, verify):
        self.write(ENTRY)
        download.return_value = self.root / "candidate.zip"
        self.assertEqual(self.consume(), "clear")
        verify.assert_called_once()

    def test_transport(self):
        inner = self.root / "bundle-linux.zip"
        transport = self.root / "transport.zip"
        for name in ("../bundle-linux.zip", "other.zip", "bundle-linux.zip"):
            with zipfile.ZipFile(transport, "w") as archive:
                archive.writestr(name, b"fixture")
                if name == "bundle-linux.zip":
                    archive.writestr("extra", b"fixture")
            with self.assertRaises(ValueError):
                unpack_transport(transport, inner)
            self.assertFalse(inner.exists())
        with zipfile.ZipFile(transport, "w") as archive:
            archive.writestr(inner.name, b"fixture")
        unpack_transport(transport, inner)
        self.assertEqual(inner.read_bytes(), b"fixture")

    @unittest.skipUnless(os.environ.get("TEST_REAL_TRANSPORT") == "1", "requires live GitHub artifact")
    def test_live_transport_and_unapproved_tag(self):
        candidate = download_candidate(ENTRY, self.root)
        verify_digest(candidate, ENTRY["sha256"])
        with self.assertRaises(subprocess.CalledProcessError):
            restore(candidate, self.root / "rejected", ENTRY["sha256"], REPO, SIGNER,
                    PRODUCER, ENTRY["producer_ref"])
        self.assertFalse((self.root / "rejected").exists())
        self.write(ENTRY)
        self.assertEqual(self.consume(), "clear")
