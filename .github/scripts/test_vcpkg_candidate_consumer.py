#!/usr/bin/env python3
"""Temporary candidate-consumer experiment; never use as production policy."""

import argparse
import hashlib
from pathlib import Path
import subprocess
import zipfile

from vcpkg_bundle import _restore_exact_ref, restore

REPO = "bashrusakh/rustdesk"
SIGNER = REPO + "/.github/workflows/vcpkg-dependency-bundles.yml"
PRODUCER_SHA = "1e36801e5b5a5d4216dcb6acb0f8c0b359f6c392"
PRODUCER_REF = "refs/heads/issue-32/vcpkg-dependency-producer"
SOURCE_SHA = "b1af662d0b43fd238b9379dc3934642d0b970bea"
VCPKG_SHA = "9e593bb18ea69cc5095e012465dcd675a822ed0d"
POLICY = {
    "windows": ("2b29a1293b080a6729b0044d9206b76faaaf2a21469269d4005c93df0535dd29", 16),
    "linux": ("b6bef028cb117f2f3c42f33d9fa03afcea6179a014174bc9ee66a79f35e86baf", 15),
    "android": ("79b34e4ac4b7a5c522ac435a678051c9fe07d4bfa68ff4df66596a2d71e41168", 18),
}


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def rejected(operation, error, reason=None):
    try:
        operation()
    except error as exc:
        require(reason is None or reason in str(exc), f"unexpected rejection: {exc}")
        print(f"PASS: rejected {exc}", flush=True)
    else:
        raise RuntimeError("unapproved candidate was accepted")


def prepare(args):
    expected, count = POLICY[args.platform]
    require(args.source_sha == SOURCE_SHA and args.vcpkg_sha == VCPKG_SHA,
            "source/toolchain pin mismatch")
    archive, dest = args.archive, args.destination

    def consume(path, target, digest=expected):
        _restore_exact_ref(path, target, digest, REPO, SIGNER, PRODUCER_SHA, PRODUCER_REF)

    # Every existing candidate was built on an experimental branch. It must
    # fail the actual production entry point, regardless of valid provenance.
    rejected(lambda: restore(archive, dest, expected, REPO, SIGNER, PRODUCER_SHA, PRODUCER_REF),
             ValueError, "approved tag")
    require(not dest.exists(), "production guard left a cache")

    if args.phase == "fallback":
        # Use the same verifier on a wrong platform, missing file and actual
        # corrupted download. No fake attestation or disabled digest checks.
        foreign_digest = next(d for p, (d, _) in POLICY.items() if p != args.platform)
        rejected(lambda: consume(archive, dest, foreign_digest), ValueError, "digest mismatch")
        rejected(lambda: consume(archive.with_name("missing.zip"), dest), FileNotFoundError)
        with archive.open("ab") as stream:
            stream.write(b"synthetic integrity test")
        rejected(lambda: consume(archive, dest), ValueError, "digest mismatch")
        require(not dest.exists(), "rejected bundle left a cache")
        print("PASS: cold fallback required; no cache materialized", flush=True)
        return

    # Test-only explicit authorization of a branch candidate. The production
    # tag-only guard above is unchanged; do not merge this experiment.
    consume(archive, dest)
    paths = sorted(p.relative_to(dest).as_posix() for p in dest.rglob("*.zip"))
    require(len(paths) == count, f"unexpected native package count: {len(paths)}")
    print(f"PASS: exact candidate verified and extracted: {len(paths)} packages", flush=True)


def check(args):
    import re
    expected, count = POLICY[args.platform]
    log = args.log.read_text(encoding="utf-8", errors="replace")
    matches = re.findall(r"Restored (\d+) package\(s\) from ", log)
    restored = sum(map(int, matches))
    status = args.status.read_text(encoding="utf-8")
    abis = set(re.findall(r"^Abi: ([0-9a-f]{64})$", status, re.MULTILINE))
    require(len(abis) == count, f"installed ABI count {len(abis)}, expected {count}")
    cached = {p.stem for p in args.destination.rglob("*.zip")}
    # vcpkg prints "Installing N/M ..." but "Building <port>:<triplet>@<version>...".
    # Count only actual package-build records, not CMake/FFmpeg progress messages.
    built = re.findall(
        r"^Building ([a-z0-9][a-z0-9-]*(?:\[[^\]\r\n]+\])?:[a-z0-9-]+@[^\r\n]+)\.\.\.$",
        log, re.MULTILINE,
    )
    require(len(set(built)) == len(built), "duplicate package build records")
    require(restored + len(built) == count,
            f"package accounting mismatch: restored={restored}, built={len(built)}, expected={count}")
    if args.phase == "warm":
        require(restored == count and abis == cached, f"warm restore mismatch: {restored}/{count}")
        require(not built, "warm build unexpectedly compiled packages")
    elif args.phase == "fallback":
        require(restored == 0 and not args.destination.exists(), "fallback consumed a cache")
        require(len(built) == count, "not all packages were built from source")
    else:
        require(len(abis & cached) == restored, "restored package count disagrees with ABI matches")
        require(len(abis - cached) == len(built) > 0, "changed ABI did not trigger an actual build")
        require(any(port.startswith(("ffmpeg[", "ffmpeg:")) for port in built),
                "edited ffmpeg overlay was not rebuilt")
    print(f"PASS: {args.platform}/{args.phase}: restored={restored}/{count}, built={len(built)}, installed={len(abis)}")


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("command", choices=["prepare", "check"])
    p.add_argument("--platform", required=True, choices=POLICY)
    p.add_argument("--phase", required=True, choices=["warm", "fallback", "changed-abi"])
    p.add_argument("--archive", type=Path)
    p.add_argument("--destination", required=True, type=Path)
    p.add_argument("--source-sha")
    p.add_argument("--vcpkg-sha")
    p.add_argument("--log", type=Path)
    p.add_argument("--status", type=Path)
    args = p.parse_args()
    (prepare if args.command == "prepare" else check)(args)
