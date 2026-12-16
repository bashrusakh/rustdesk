import hashlib
from concurrent.futures import ThreadPoolExecutor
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

    @patch("vcpkg_bundle.subprocess.run", side_effect=subprocess.TimeoutExpired("gh", 120))
    def test_attestation_timeout_leaves_no_cache(self, verify):
        self.write([(self.name, b"fixture")])
        with self.assertRaises(subprocess.TimeoutExpired):
            self.call()
        self.assertFalse(self.destination.exists())

    @patch("vcpkg_bundle.subprocess.run")
    def test_archive_limits_and_compression(self, verify):
        self.write([(self.name, b"fixture")])
        with patch("vcpkg_bundle.MAX_BYTES", 1):
            with self.assertRaises(ValueError):
                self.call()
        verify.assert_not_called()
        self.write([(self.name, b"x"), ("bb/" + "b" * 64 + ".zip", b"y")])
        with patch("vcpkg_bundle.MAX_PACKAGES", 1):
            with self.assertRaises(ValueError):
                self.call()
        with zipfile.ZipFile(self.archive, "w", compression=zipfile.ZIP_DEFLATED) as bundle:
            bundle.writestr(self.name, b"fixture")
        with self.assertRaises(ValueError):
            self.call()
        self.assertFalse(self.destination.exists())

    @patch("vcpkg_bundle.subprocess.run")
    def test_reject_noncanonical_paths(self, verify):
        for name in [
            "/" + self.name, "C:/" + self.name, self.name.replace("/", "\\"),
            "aa/../" + self.name, self.name.upper(), self.name + "/",
            self.name + "\x00suffix",
        ]:
            with self.subTest(name=name):
                # Write exact wire names in both ZIP headers. Python's writer
                # normalizes backslashes on Windows and truncates NUL names.
                # A same-length ASCII placeholder preserves all ZIP offsets.
                wire_name = name.encode("ascii")
                placeholder = b"q" * len(wire_name)
                self.write([(placeholder.decode("ascii"), b"fixture")])
                raw = self.archive.read_bytes()
                self.assertEqual(raw.count(placeholder), 2)
                self.archive.write_bytes(raw.replace(placeholder, wire_name))
                with zipfile.ZipFile(self.archive) as bundle:
                    self.assertEqual(bundle.infolist()[0].orig_filename, name)
                with self.assertRaisesRegex(ValueError, "invalid package archive entry"):
                    self.call()
                self.assertFalse(self.destination.exists())

    @patch("vcpkg_bundle.subprocess.run")
    def test_truncated_archive(self, verify):
        self.write([(self.name, b"fixture")])
        self.archive.write_bytes(self.archive.read_bytes()[:-10])
        with self.assertRaises(zipfile.BadZipFile):
            self.call()
        self.assertFalse(self.destination.exists())

    @patch("vcpkg_bundle.subprocess.run")
    def test_bad_crc_after_first_package(self, verify):
        second = "bb/" + "b" * 64 + ".zip"
        self.write([(self.name, b"first valid fixture"), (second, b"second unique fixture")])
        raw = self.archive.read_bytes()
        self.assertEqual(raw.count(b"second unique fixture"), 1)
        self.archive.write_bytes(raw.replace(b"second unique fixture", b"SECOND unique fixture"))
        with self.assertRaises(zipfile.BadZipFile):
            self.call()
        self.assertFalse(self.destination.exists())
        self.assertEqual(set(self.root.iterdir()), {self.archive})

    @patch("vcpkg_bundle.subprocess.run")
    def test_interrupted_extraction_leaves_no_cache(self, verify):
        self.write([(self.name, b"fixture")])
        with patch("vcpkg_bundle.shutil.copyfileobj", side_effect=OSError("simulated disk failure")):
            with self.assertRaises(OSError):
                self.call()
        self.assertFalse(self.destination.exists())
        self.assertEqual(set(self.root.iterdir()), {self.archive})

    @patch("vcpkg_bundle.subprocess.run")
    def test_parallel_independent_destinations(self, verify):
        self.write([(self.name, b"fixture")])
        expected = hashlib.sha256(self.archive.read_bytes()).hexdigest()
        destinations = [self.root / "consumer-a", self.root / "consumer-b"]

        def consume(destination):
            restore(self.archive, destination, expected, "owner/repo",
                    "owner/repo/.github/workflows/dependencies.yml",
                    "b" * 40, "refs/tags/deps-v1")

        with ThreadPoolExecutor(max_workers=2) as pool:
            list(pool.map(consume, destinations))
        for destination in destinations:
            self.assertEqual((destination / self.name).read_bytes(), b"fixture")
        (destinations[0] / self.name).write_bytes(b"local change")
        self.assertEqual((destinations[1] / self.name).read_bytes(), b"fixture")


    @patch("vcpkg_bundle.subprocess.run")
    def test_download_replacement_after_verification(self, verify):
        self.write([(self.name, b"approved package")])
        expected = hashlib.sha256(self.archive.read_bytes()).hexdigest()

        def replace_download(args, **kwargs):
            verified_path = Path(args[3])
            self.assertNotEqual(verified_path, self.archive)
            self.assertEqual(hashlib.sha256(verified_path.read_bytes()).hexdigest(), expected)
            self.write([(self.name, b"unapproved package")])

        verify.side_effect = replace_download
        self.call(expected)
        self.assertEqual((self.destination / self.name).read_bytes(), b"approved package")


if __name__ == "__main__":
    unittest.main()
