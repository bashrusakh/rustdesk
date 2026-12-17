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
        archive.writestr("fixture.txt", f"{os.environ['GITHUB_RUN_ID']}:{os.environ['GITHUB_RUN_ATTEMPT']}:{path.name}")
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

    # Exact signed name binds a valid digest to its intended platform/pin.
    verify_attestation(path, repo, workflow, sha, ref, path.name, expected)
    print("PASS: exact signed subject name and digest", flush=True)
    rejected("genuine attestation with wrong signed subject", ValueError,
             lambda: verify_attestation(path, repo, workflow, sha, ref, "wrong-platform.zip", expected))
    rejected("genuine attestation with wrong signed digest", ValueError,
             lambda: verify_attestation(path, repo, workflow, sha, ref, path.name, "0" * 64))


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
            assert archive.read("fixture.txt").decode() == f"{os.environ['GITHUB_RUN_ID']}:{os.environ['GITHUB_RUN_ATTEMPT']}:{path.name}"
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


    # A second genuinely signed bundle from the same authorized signer is
    # not interchangeable with the independently approved bundle.
    alternate = path.parent / "alternate.zip"
    alternate_digest = digest(alternate)
    assert alternate_digest != expected
    verify_attestation(alternate, repo, workflow, sha, ref)
    rejected("different genuinely attested bundle against approved digest", ValueError,
             lambda: verify_digest(alternate, expected))
    rejected("old approved bundle against rotated digest", ValueError,
             lambda: verify_digest(path, alternate_digest))

    # A distinct reusable workflow in the same repository has its own real
    # signing identity, even when the caller commit and source ref match.
    other = path.parent / "other.zip"
    other_workflow = repo + "/.github/workflows/vcpkg-attestation-other-signer.yml"
    verify_attestation(other, repo, other_workflow, sha, ref)
    verify_digest(other, digest(other))
    rejected("genuinely attested bundle from different signer", subprocess.CalledProcessError,
             lambda: verify_attestation(other, repo, workflow, sha, ref))
    verify_attestation(other, repo, other_workflow, sha, ref)
    print("PASS: alternate signer was independently verified, not missing provenance", flush=True)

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
