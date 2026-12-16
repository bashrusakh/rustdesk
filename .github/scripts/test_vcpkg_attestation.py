#!/usr/bin/env python3
"""Real GitHub attestation integration test, without mocks or production inputs."""

import hashlib
import io
import os
from pathlib import Path
import subprocess
import sys
import zipfile

from vcpkg_bundle import restore, verify_attestation, verify_digest


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def create(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    package = io.BytesIO()
    with zipfile.ZipFile(package, "w") as archive:
        archive.writestr("fixture.txt", f"{os.environ['GITHUB_RUN_ID']}:{os.environ['GITHUB_RUN_ATTEMPT']}")
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_STORED) as archive:
        archive.writestr("aa/" + "a" * 64 + ".zip", package.getvalue())
    with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as output:
        output.write(f"sha256={digest(path)}\n")


def rejected(name, error, operation):
    try:
        operation()
    except error:
        print(f"PASS: rejected {name}", flush=True)
    else:
        raise AssertionError(f"unexpected acceptance: {name}")


def verify(path):
    repo = os.environ["GITHUB_REPOSITORY"]
    workflow = repo + "/.github/workflows/vcpkg-attestation-test.yml"
    sha = os.environ["GITHUB_SHA"]
    ref = os.environ["GITHUB_REF"]
    expected = os.environ["FIXTURE_SHA256"]
    destination = path.parent / "verified-cache"
    rejected_destination = path.parent / "rejected-cache"
    wrong_tag = ref + "-wrong" if ref.startswith("refs/tags/") else "refs/tags/vcpkg-bundle-test-unapproved"

    # The digest from a sibling job is acceptable only in this synthetic test.
    # Production must supply the independently approved workflow-owned digest.
    verify_digest(path, expected)
    verify_attestation(path, repo, workflow, sha, ref)
    print("PASS: genuine attestation with exact repository/workflow/SHA/ref", flush=True)

    rejected("different signer workflow", subprocess.CalledProcessError,
             lambda: verify_attestation(path, repo, repo + "/.github/workflows/unapproved.yml", sha, ref))
    rejected("different signer/source SHA", subprocess.CalledProcessError,
             lambda: verify_attestation(path, repo, workflow, "0" * 40, ref))
    rejected("different source ref", subprocess.CalledProcessError,
             lambda: verify_attestation(path, repo, workflow, sha, wrong_tag))

    if ref.startswith("refs/tags/"):
        restore(path, destination, expected, repo, workflow, sha, ref)
        package = destination / ("aa/" + "a" * 64 + ".zip")
        with zipfile.ZipFile(package) as archive:
            assert archive.read("fixture.txt").decode() == f"{os.environ['GITHUB_RUN_ID']}:{os.environ['GITHUB_RUN_ATTEMPT']}"
        print("PASS: full tagged-producer restore", flush=True)
    else:
        # A genuine branch attestation is not an approved production tag.
        rejected("branch ref at production policy gate", ValueError,
                 lambda: restore(path, destination, expected, repo, workflow, sha, ref))
        assert not destination.exists()
    rejected("valid attestation with unapproved tag policy", subprocess.CalledProcessError,
             lambda: restore(path, rejected_destination, expected, repo, workflow, sha, wrong_tag))
    assert not rejected_destination.exists()

    altered = path.parent / "altered.zip"
    altered.write_bytes(path.read_bytes() + b"tampered")
    rejected("altered archive against approved digest", ValueError,
             lambda: verify_digest(altered, expected))
    verify_digest(altered, digest(altered))
    rejected("altered archive even with recomputed digest", subprocess.CalledProcessError,
             lambda: verify_attestation(altered, repo, workflow, sha, ref))
    rejected("missing archive", FileNotFoundError,
             lambda: restore(path.parent / "missing.zip", rejected_destination, expected,
                             repo, workflow, sha, wrong_tag))
    assert not rejected_destination.exists()

    # Recheck the genuine evidence so API/network outages are not accepted
    # as a successful negative-test run.
    verify_attestation(path, repo, workflow, sha, ref)
    print("PASS: genuine attestation still verifies after negative tests", flush=True)


if __name__ == "__main__":
    command, filename = sys.argv[1:]
    if command == "create":
        create(Path(filename))
    elif command == "verify":
        verify(Path(filename))
    else:
        raise SystemExit("expected create or verify")
