import hashlib
from pathlib import Path
import stat
import subprocess
import tempfile
import unittest
from unittest.mock import patch
import zipfile

from vcpkg_bundle import restore


class BundleTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.archive = self.root / "bundle.zip"
        self.destination = self.root / "cache"
        self.name = "aa/" + "a" * 64 + ".zip"

    def write(self, entries):
        with zipfile.ZipFile(self.archive, "w") as bundle:
            for name, data in entries:
                bundle.writestr(name, data)

    def call(self, digest=None):
        expected = digest or hashlib.sha256(self.archive.read_bytes()).hexdigest()
        restore(self.archive, self.destination, expected, "owner/repo",
                "owner/repo/.github/workflows/dependencies.yml",
                "b" * 40, "refs/tags/deps-v1")

    @patch("vcpkg_bundle.subprocess.run")
    def test_valid(self, verify):
        self.write([(self.name, b"opaque package zip")])
        self.call()
        self.assertEqual((self.destination / self.name).read_bytes(), b"opaque package zip")
        args = verify.call_args.args[0]
        self.assertIn("--signer-digest", args)
        self.assertIn("--source-digest", args)
        self.assertIn("--source-ref", args)
        self.assertIn("--deny-self-hosted-runners", args)
        self.assertTrue(verify.call_args.kwargs["check"])

    @patch("vcpkg_bundle.subprocess.run")
    def test_tampering(self, verify):
        self.write([(self.name, b"tampered")])
        with self.assertRaises(ValueError):
            self.call("0" * 64)
        verify.assert_not_called()
        self.assertFalse(self.destination.exists())

    @patch("vcpkg_bundle.subprocess.run", side_effect=subprocess.CalledProcessError(1, "gh"))
    def test_untrusted_provenance(self, verify):
        self.write([(self.name, b"package")])
        with self.assertRaises(subprocess.CalledProcessError):
            self.call()
        self.assertFalse(self.destination.exists())

    @patch("vcpkg_bundle.subprocess.run")
    def test_reject_paths_and_duplicates(self, verify):
        for entries in [
            [("../escape.zip", b"x")],
            [("bb/" + "a" * 64 + ".zip", b"x")],
            [("config.json", b"x")],
            [(self.name, b"x"), (self.name, b"y")],
            [(self.name, b"")],
        ]:
            with self.subTest(entries=entries):
                self.write(entries)
                with self.assertRaises(ValueError):
                    self.call()
                self.assertFalse(self.destination.exists())

    @patch("vcpkg_bundle.subprocess.run")
    def test_symlink(self, verify):
        entry = zipfile.ZipInfo(self.name)
        entry.create_system = 3
        entry.external_attr = (stat.S_IFLNK | 0o777) << 16
        self.write([(entry, b"outside")])
        with self.assertRaises(ValueError):
            self.call()
        self.assertFalse(self.destination.exists())

    @patch("vcpkg_bundle.subprocess.run")
    def test_existing_destination(self, verify):
        self.write([(self.name, b"x")])
        self.destination.mkdir()
        with self.assertRaises(ValueError):
            self.call()
        verify.assert_not_called()


if __name__ == "__main__":
    unittest.main()
