import json
import base64
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch
import zipfile

from consume_vcpkg_bundle import download_asset, download_candidate, gh_json, prepare, read_policy, REPO, SIGNER, POLICY_BRANCH, POLICY_PATH
from vcpkg_bundle import verify_digest

SOURCE = "b1af662d0b43fd238b9379dc3934642d0b970bea"
VCPKG = "9e593bb18ea69cc5095e012465dcd675a822ed0d"
PRODUCER = "1e36801e5b5a5d4216dcb6acb0f8c0b359f6c392"
KEY = "a" * 64
GEN = "b" * 64
TAG = f"vcpkg-deps-{GEN}-{SOURCE}"
ENTRY = dict(platform="linux", source_sha=SOURCE, vcpkg_sha=VCPKG,
             dependency_key=KEY, generation=GEN,
             producer_sha=PRODUCER, producer_ref=f"refs/tags/{TAG}",
             release_id=123, asset_id=456,
             sha256="b6bef028cb117f2f3c42f33d9fa03afcea6179a014174bc9ee66a79f35e86baf")


class ConsumerTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.policy = self.root / "policy.json"

    def write(self, *entries):
        self.policy.write_text(json.dumps({"version": 2, "bundles": entries, "blocked_generations": []}), encoding="utf-8")

    def consume(self, platform="linux", key=KEY, vcpkg=VCPKG):
        return prepare(json.loads(self.policy.read_text()), platform, key, vcpkg, self.root)

    @patch("consume_vcpkg_bundle.download_candidate")
    def test_no_authorization(self, download):
        self.write()
        self.assertEqual(self.consume(), "clear")
        self.write(ENTRY)
        for kwargs in ({"platform": "windows"}, {"key": "c"*64}, {"vcpkg": "b"*40}):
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

    @patch("consume_vcpkg_bundle.download_asset")
    @patch("consume_vcpkg_bundle.gh_json")
    def test_immutable_release_identity(self, metadata, download):
        asset = dict(id=ENTRY["asset_id"], name="bundle-linux.zip", state="uploaded",
                     digest="sha256:" + ENTRY["sha256"], size=100)
        release = dict(id=ENTRY["release_id"], tag_name=TAG,
                       immutable=True, draft=False, assets=[asset])
        metadata.return_value = release
        self.assertEqual(download_candidate(ENTRY, self.root), self.root / "bundle-linux.zip")
        metadata.assert_called_once_with(f"repos/{REPO}/releases/tags/{TAG}")
        download.assert_called_once_with(ENTRY["asset_id"], self.root / "bundle-linux.zip", 100)
        for bad in (
            dict(release, immutable=False), dict(release, immutable=None),
            dict(release, draft=True), dict(release, id=999),
            dict(release, tag_name="vcpkg-deps-other"),
            dict(release, assets=[]), dict(release, assets=[asset, asset]),
            dict(release, assets=[dict(asset, id=999)]),
            dict(release, assets=[dict(asset, digest="sha256:"+"0"*64)]),
            dict(release, assets=[dict(asset, size=0)]),
            dict(release, assets=[dict(asset, size=1024**3)]),
            dict(release, assets=[dict(asset, state="new")]),
        ):
            with self.subTest(bad=bad):
                metadata.return_value = bad
                download.reset_mock()
                with self.assertRaises(ValueError):
                    download_candidate(ENTRY, self.root)
                download.assert_not_called()

    @patch("consume_vcpkg_bundle.subprocess.run")
    def test_asset_size_and_binary_download(self, gh):
        def write(args, stdout, **kwargs):
            self.assertIn("Accept: application/octet-stream", args)
            stdout.write(b"fixture")
        gh.side_effect = write
        dest = self.root / "asset.zip"
        download_asset(456, dest, 7)
        self.assertEqual(dest.read_bytes(), b"fixture")
        with self.assertRaisesRegex(ValueError, "size mismatch"):
            download_asset(456, self.root / "other.zip", 8)

    @unittest.skipUnless(os.environ.get("TEST_REAL_TRANSPORT") == "1", "requires live GitHub release")
    def test_live_release_transport(self):
        # Exercise the actual binary endpoint against an existing public asset.
        # This is not a dependency approval or a positive immutable-release test.
        release = gh_json(f"repos/{REPO}/releases/tags/offline-assets-1.5.5")
        asset = next(a for a in release["assets"] if a["id"] == 880273762)
        expected = "e90e5d52c8807b4c6293c78a52479338715e0bf396b1b34802777b8c452e6781"
        self.assertEqual(asset["digest"], "sha256:" + expected)
        download_asset(asset["id"], self.root / "asset.zip", asset["size"])
        verify_digest(self.root / "asset.zip", expected)
        # Existing offline-assets release must never satisfy dependency policy.
        with self.assertRaises(ValueError):
            download_candidate(dict(ENTRY, release_id=release["id"],
                                    producer_ref="refs/tags/offline-assets-1.5.5",
                                    asset_id=asset["id"]), self.root)


    @patch("consume_vcpkg_bundle.gh_json")
    def test_live_policy_pins_exact_head_and_no_stale_fallback(self, gh):
        data = json.dumps({"version": 2, "bundles": [ENTRY], "blocked_generations": []}).encode()
        branch = {"name": POLICY_BRANCH, "protected": True, "commit": {"sha": SOURCE}}
        blob = {"type": "file", "encoding": "base64", "size": len(data),
                "content": base64.b64encode(data).decode()}
        gh.side_effect = [branch, blob]
        sha, policy = read_policy()
        self.assertEqual(sha, SOURCE)
        self.assertEqual(policy["bundles"], [ENTRY])
        self.assertEqual(gh.call_args.args[0], f"repos/{REPO}/contents/{POLICY_PATH}?ref={SOURCE}")
        gh.reset_mock()
        gh.side_effect = [dict(branch, protected=False)]
        with self.assertRaises(ValueError):
            read_policy()
        gh.reset_mock()
        gh.side_effect = [branch, subprocess.CalledProcessError(1, "gh")]
        with self.assertRaises(subprocess.CalledProcessError):
            read_policy()

    @patch("consume_vcpkg_bundle.download_candidate")
    def test_revoked_generation_not_consumed(self, download):
        self.write(ENTRY)
        policy = json.loads(self.policy.read_text())
        policy["blocked_generations"] = [GEN]
        self.assertEqual(prepare(policy, "linux", KEY, VCPKG, self.root), "clear")
        download.assert_not_called()
