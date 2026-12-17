import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch
import zipfile

from consume_vcpkg_bundle import download_asset, download_candidate, gh_json, prepare, SIGNER_PATH
from vcpkg_bundle import verify_digest

REPO = "bashrusakh/rustdesk"
VCPKG = "9e593bb18ea69cc5095e012465dcd675a822ed0d"
SHA = "1e36801e5b5a5d4216dcb6acb0f8c0b359f6c392"
REF = "refs/tags/workflow-v1.2.3"
DIGEST = "b6bef028cb117f2f3c42f33d9fa03afcea6179a014174bc9ee66a79f35e86baf"


class ConsumerTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)

    def consume(self, repo=REPO, ref=REF, sha=SHA, protected=True, platform="linux", vcpkg=VCPKG):
        return prepare(repo, ref, sha, protected, platform, vcpkg, self.root)

    @patch("consume_vcpkg_bundle.download_candidate")
    def test_only_protected_client_tag(self, download):
        for kwargs in ({"protected": False}, {"ref": "refs/heads/main"},
                       {"ref": "refs/tags/vcpkg-deps-old"}, {"sha": "wrong"},
                       {"platform": "other"}, {"vcpkg": "wrong"}, {"repo": "../bad"}):
            self.assertEqual(self.consume(**kwargs), "clear")
        download.assert_not_called()

    @patch("consume_vcpkg_bundle.restore")
    @patch("consume_vcpkg_bundle.download_candidate")
    def test_exact_workflow_and_subject_read_only(self, download, verify):
        download.return_value = (self.root / "candidate.zip", DIGEST)
        verify.side_effect = lambda archive, dest, *args, **kwargs: dest.mkdir()
        result = self.consume()
        self.assertTrue(result.startswith("clear;files,"))
        self.assertTrue(result.endswith(",read"))
        self.assertEqual(verify.call_args.args[2:], (DIGEST, REPO, REPO+SIGNER_PATH, SHA, REF))
        self.assertEqual(verify.call_args.kwargs, {"subject": f"bundle-linux-{VCPKG}.zip"})
        self.assertEqual(download.call_args.args[:3], (REPO, REF, "linux"))
        self.assertNotEqual(self.consume(), result)

    @patch("consume_vcpkg_bundle.download_candidate")
    def test_download_failure_fallback(self, download):
        for error in (OSError("missing"), subprocess.TimeoutExpired("gh", 120),
                      subprocess.CalledProcessError(1, "gh"), zipfile.BadZipFile("bad")):
            download.side_effect = error
            self.assertEqual(self.consume(), "clear")

    @patch("consume_vcpkg_bundle.restore")
    @patch("consume_vcpkg_bundle.download_candidate")
    def test_failed_attestation_fallback(self, download, verify):
        download.return_value = (self.root / "candidate.zip", DIGEST)
        for error in (ValueError("digest mismatch"), ValueError("wrong signed subject"),
                      subprocess.CalledProcessError(1, "gh"), subprocess.TimeoutExpired("gh", 120)):
            verify.side_effect = error
            self.assertEqual(self.consume(), "clear")

    @patch("consume_vcpkg_bundle.download_asset")
    @patch("consume_vcpkg_bundle.gh_json")
    def test_release_transport(self, metadata, download):
        asset = dict(id=456, name="bundle-linux.zip", state="uploaded",
                     digest="sha256:" + DIGEST, size=100)
        release = dict(tag_name="workflow-v1.2.3", draft=False, assets=[asset])
        metadata.return_value = release
        self.assertEqual(download_candidate(REPO, REF, "linux", self.root),
                         (self.root / "bundle-linux.zip", DIGEST))
        metadata.assert_called_once_with(f"repos/{REPO}/releases/tags/workflow-v1.2.3")
        download.assert_called_once_with(REPO, 456, self.root / "bundle-linux.zip", 100)
        for bad in (dict(release, draft=True), dict(release, tag_name="workflow-v1.2.4"),
                    dict(release, assets=[]), dict(release, assets=[asset, asset]),
                    dict(release, assets=[dict(asset, digest="bogus")]),
                    dict(release, assets=[dict(asset, size=1024**3)])):
            metadata.return_value = bad
            download.reset_mock()
            with self.assertRaises(ValueError):
                download_candidate(REPO, REF, "linux", self.root)
            download.assert_not_called()

    @unittest.skipUnless(os.environ.get("TEST_REAL_TRANSPORT") == "1", "requires live GitHub release")
    def test_live_binary_transport(self):
        release = gh_json(f"repos/{REPO}/releases/tags/offline-assets-1.5.5")
        asset = next(a for a in release["assets"] if a["id"] == 880273762)
        expected = "e90e5d52c8807b4c6293c78a52479338715e0bf396b1b34802777b8c452e6781"
        download_asset(REPO, asset["id"], self.root / "asset.zip", asset["size"])
        verify_digest(self.root / "asset.zip", expected)
