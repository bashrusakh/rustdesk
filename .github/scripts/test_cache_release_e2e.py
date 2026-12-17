#!/usr/bin/env python3
"""TEMP test of real tag provenance, release bytes and native ABI restoration."""

import os
from pathlib import Path
import re
import sys
import time
import zipfile

from consume_vcpkg_bundle import download_candidate, prepare, SIGNER_PATH
from vcpkg_bundle import restore


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def restore_test(temp):
    repo, ref, sha = (os.environ[k] for k in ("GITHUB_REPOSITORY", "GITHUB_REF", "GITHUB_SHA"))
    platform, vcpkg = (os.environ[k] for k in ("PLATFORM", "VCPKG_COMMIT_ID"))
    require(ref.startswith("refs/tags/cache-e2e-"), "test-only tag required")
    # Production authorization is not loosened by the experiment.
    require(prepare(repo, ref, sha, False, platform, vcpkg, temp) == "clear",
            "production accepted the disposable tag")
    subject = f"bundle-{platform}-{vcpkg}.zip"
    target = temp / "test-verified-vcpkg"
    start = time.monotonic()
    candidate, digest = download_candidate(repo, ref, platform, temp)
    download = time.monotonic() - start
    restore(candidate, target, digest, repo, repo + SIGNER_PATH, sha, ref, subject=subject)
    verify = time.monotonic() - start - download
    cached = {p.stem for p in target.rglob("*.zip")}
    require(bool(cached), "empty cache")
    print(f"PASS: actual release/tag/subject verified; {len(cached)} packages; download {download:.2f}s; verification/extract {verify:.2f}s")
    try:
        restore(candidate, temp / "wrong-platform", digest, repo, repo + SIGNER_PATH, sha, ref,
                subject=f"bundle-other-{vcpkg}.zip")
    except ValueError as exc:
        require("attested subject" in str(exc), f"unexpected error {exc}")
    else:
        raise RuntimeError("wrong signed subject accepted")
    require(not (temp / "wrong-platform").exists(), "partial rejected restore")
    with candidate.open("ab") as stream:
        stream.write(b"synthetic tamper fixture")
    try:
        restore(candidate, temp / "tampered", digest, repo, repo + SIGNER_PATH, sha, ref, subject=subject)
    except ValueError as exc:
        require("digest mismatch" in str(exc), f"unexpected error {exc}")
    else:
        raise RuntimeError("tampered archive accepted")
    require(not (temp / "tampered").exists(), "partial tampered restore")
    print("PASS: wrong signed subject and tampered bytes rejected; no partial cache")


def check(temp, status):
    log = (temp / "vcpkg-install.log").read_text(encoding="utf-8", errors="replace")
    restored = sum(map(int, re.findall(r"Restored (\d+) package\(s\) from ", log)))
    built = re.findall(r"^Building ([a-z0-9][a-z0-9-]*(?:\[[^\]\r\n]+\])?:[a-z0-9-]+@[^\r\n]+)\.\.\.$", log, re.MULTILINE)
    abis = set(re.findall(r"^Abi: ([0-9a-f]{64})$", status.read_text(encoding="utf-8"), re.MULTILINE))
    cached = {p.stem for p in (temp / "test-verified-vcpkg").rglob("*.zip")}
    require(restored == len(cached) and abis == cached and not built,
            f"restored {restored}, built {len(built)}, installed {len(abis)}, expected {len(cached)}")
    print(f"PASS: {os.environ['PLATFORM']} restored={restored}/{len(cached)}, built=0, installed ABI set exact")


if __name__ == "__main__":
    if sys.argv[1] == "restore":
        restore_test(Path(sys.argv[2]))
    else:
        check(Path(sys.argv[2]), Path(sys.argv[3]))
