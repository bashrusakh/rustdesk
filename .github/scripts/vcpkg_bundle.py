#!/usr/bin/env python3
"""Materialize only authenticated, ABI-keyed vcpkg package archives."""

import argparse
import hashlib
from pathlib import Path
import re
import shutil
import stat
import subprocess
import tempfile
import zipfile

PACKAGE = re.compile(r"([0-9a-f]{2})/([0-9a-f]{64})\.zip")
MAX_BYTES = 512 * 1024**2
MAX_PACKAGES = 256
ATTESTATION_TIMEOUT = 120


def package_name(name):
    match = PACKAGE.fullmatch(name)
    return bool(match and match[2].startswith(match[1]))


def verify_digest(archive, expected):
    if not re.fullmatch(r"[0-9a-f]{64}", expected):
        raise ValueError("invalid approved SHA-256")
    with archive.open("rb") as stream:
        actual = hashlib.file_digest(stream, "sha256").hexdigest()
    if actual != expected:
        raise ValueError("bundle digest mismatch")


def verify_attestation(archive, repo, workflow, signer_sha, source_ref):
    """Verify signed provenance for the exact expected workflow and ref."""
    subprocess.run(
        ["gh", "attestation", "verify", str(archive), "--repo", repo,
         "--signer-workflow", workflow, "--signer-digest", signer_sha,
         "--source-digest", signer_sha, "--source-ref", source_ref,
         "--deny-self-hosted-runners"],
        check=True, timeout=ATTESTATION_TIMEOUT,
    )


def restore(archive, destination, expected, repo, workflow, signer_sha, source_ref):
    # All policy values must come from reviewed workflow-owned configuration,
    # never from the archive, its download response, or a customer payload.
    if not re.fullmatch(r"[0-9a-f]{40}", signer_sha):
        raise ValueError("invalid approved producer SHA")
    if not source_ref.startswith("refs/tags/"):
        raise ValueError("producer must be pinned to an approved tag")
    _restore_exact_ref(archive, destination, expected, repo, workflow, signer_sha, source_ref)


def _restore_exact_ref(archive, destination, expected, repo, workflow, signer_sha, source_ref):
    """Internal exact-identity primitive; production callers must use restore()."""
    if destination.exists() or destination.is_symlink():
        raise ValueError("cache destination must not exist")
    # Verify and extract the same private snapshot, not a mutable download path.
    # This is not an isolation boundary against arbitrary code running as us;
    # the caller must use a fresh, trusted runner-temp parent.
    with tempfile.TemporaryDirectory(dir=destination.parent) as tmp:
        snapshot = Path(tmp) / "bundle.zip"
        with archive.open("rb") as source, snapshot.open("xb") as output:
            remaining = MAX_BYTES
            while chunk := source.read(min(1024**2, remaining + 1)):
                remaining -= len(chunk)
                if remaining < 0:
                    raise ValueError("bundle exceeds size limit")
                output.write(chunk)
        verify_digest(snapshot, expected)
        verify_attestation(snapshot, repo, workflow, signer_sha, source_ref)
        staging = Path(tmp) / "packages"
        staging.mkdir()
        extract_verified(snapshot, staging)
        staging.rename(destination)


def extract_verified(archive, staging):
    # The outer archive only transports opaque native vcpkg ZIP files.
    # Do not extract arbitrary paths, links or metadata from it.
    with zipfile.ZipFile(archive) as bundle:
        entries = bundle.infolist()
        names = {entry.filename for entry in entries}
        if not 0 < len(entries) <= MAX_PACKAGES or len(names) != len(entries):
            raise ValueError("invalid package count or duplicate name")
        if sum(entry.file_size for entry in entries) > MAX_BYTES:
            raise ValueError("unpacked bundle exceeds size limit")
        for entry in entries:
            mode = entry.external_attr >> 16
            # ZipInfo.filename may normalize Windows separators or truncate NUL.
            # Require the original archive name itself to be canonical.
            if (entry.orig_filename != entry.filename
                    or not package_name(entry.orig_filename)
                    or stat.S_IFMT(mode) not in (0, stat.S_IFREG)
                    or entry.flag_bits & 1
                    or entry.compress_type != zipfile.ZIP_STORED
                    or entry.file_size <= 0):
                raise ValueError("invalid package archive entry")
        for entry in entries:
            target = staging / entry.filename
            target.parent.mkdir(exist_ok=True)
            with bundle.open(entry) as source, target.open("xb") as output:
                shutil.copyfileobj(source, output)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--archive", required=True, type=Path)
    parser.add_argument("--destination", required=True, type=Path)
    parser.add_argument("--sha256", required=True)
    parser.add_argument("--repo", required=True)
    parser.add_argument("--signer-workflow", required=True)
    parser.add_argument("--signer-sha", required=True)
    parser.add_argument("--source-ref", required=True)
    args = parser.parse_args()
    try:
        restore(args.archive, args.destination, args.sha256, args.repo,
                args.signer_workflow, args.signer_sha, args.source_ref)
    except (OSError, ValueError, zipfile.BadZipFile, subprocess.CalledProcessError, subprocess.TimeoutExpired) as exc:
        parser.exit(1, f"vcpkg bundle rejected: {exc}\n")


if __name__ == "__main__":
    main()
