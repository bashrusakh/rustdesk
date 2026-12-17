from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from publish_vcpkg_bundle import publish, TITLE, NOTES

REPO = "bashrusakh/rustdesk"
TAG = "workflow-v1.2.3"
REF = "refs/tags/" + TAG
SHA = "a" * 40
VCPKG = "b" * 40
DIGEST = "c" * 64
NAMES = ["bundle-windows.zip", "bundle-linux.zip", "bundle-android.zip"]


def asset(name, index=1, state="uploaded"):
    return {"name": name, "id": index, "state": state, "size": 100,
            "digest": "sha256:" + DIGEST}


def release(assets=(), draft=True):
    return {"tag_name": TAG, "name": TITLE + TAG, "body": NOTES,
            "draft": draft, "assets": list(assets)}


class PublishTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.directory = Path(temp.name)

    @patch("publish_vcpkg_bundle.download_asset")
    @patch("publish_vcpkg_bundle.authenticate", return_value=DIGEST)
    @patch("publish_vcpkg_bundle.gh")
    @patch("publish_vcpkg_bundle.existing_release")
    def test_create_resume_and_repeat_without_overwriting(self, existing, gh, authenticate, download):
        # New release, partial draft, then a completed release. Same routine.
        existing.side_effect = [None, release()]
        publish(self.directory, REPO, REF, SHA, VCPKG)
        self.assertEqual([x.args[1] for x in gh.call_args_list],
                         ["create", "upload", "upload", "upload", "edit"])
        gh.reset_mock()
        existing.side_effect = None
        existing.return_value = release([asset(NAMES[0]), asset(NAMES[1], 2, "starter")])
        publish(self.directory, REPO, REF, SHA, VCPKG)
        self.assertEqual([x.args[0:2] for x in gh.call_args_list],
                         [("api", "--method"), ("release", "upload"),
                          ("release", "upload"), ("release", "edit")])
        download.assert_called_once()
        gh.reset_mock()
        download.reset_mock()
        existing.return_value = release([asset(n, i) for i, n in enumerate(NAMES, 1)], draft=False)
        publish(self.directory, REPO, REF, SHA, VCPKG)
        gh.assert_not_called()
        self.assertEqual(download.call_count, 3)

    @patch("publish_vcpkg_bundle.authenticate", side_effect=ValueError("wrong signed subject"))
    @patch("publish_vcpkg_bundle.gh")
    @patch("publish_vcpkg_bundle.existing_release")
    def test_reject_unverified_local_before_mutation(self, existing, gh, authenticate):
        with self.assertRaises(ValueError):
            publish(self.directory, REPO, REF, SHA, VCPKG)
        existing.assert_not_called()
        gh.assert_not_called()

    @patch("publish_vcpkg_bundle.authenticate", return_value=DIGEST)
    @patch("publish_vcpkg_bundle.gh")
    @patch("publish_vcpkg_bundle.existing_release")
    def test_never_modify_foreign_or_incomplete_published_release(self, existing, gh, authenticate):
        for value in (dict(release(), name="User release"), release([asset(NAMES[0])], draft=False)):
            existing.return_value = value
            with self.assertRaises(ValueError):
                publish(self.directory, REPO, REF, SHA, VCPKG)
        gh.assert_not_called()
