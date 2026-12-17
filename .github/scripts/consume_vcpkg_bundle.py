#!/usr/bin/env python3
"""Use native packages attested by the current approved client workflow tag."""

import argparse
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
import zipfile

from vcpkg_bundle import MAX_BYTES, restore

PLATFORMS = ("windows", "linux", "android")
SHA = re.compile(r"[0-9a-f]{40}")
DIGEST = re.compile(r"[0-9a-f]{64}")
TAG = re.compile(r"refs/tags/cache-client-e2e-[0-9]+-[0-9]+")
REPO = re.compile(r"[A-Za-z0-9][A-Za-z0-9-]*/(?!\.{1,2}$)[A-Za-z0-9_.-]+")
SIGNER_PATH = "/.github/workflows/vcpkg-dependency-bundles.yml"
DOWNLOAD_TIMEOUT = 120


def gh_json(endpoint):
    return json.loads(subprocess.check_output(
        ["gh", "api", "--method", "GET", endpoint], timeout=DOWNLOAD_TIMEOUT))


def download_asset(repo, asset_id, destination, size):
    with destination.open("xb") as output:
        subprocess.run(["gh", "api", "--method", "GET",
                        "-H", "Accept: application/octet-stream",
                        f"repos/{repo}/releases/assets/{asset_id}"],
                       stdout=output, check=True, timeout=DOWNLOAD_TIMEOUT)
    if destination.stat().st_size != size:
        raise ValueError("release asset size mismatch")


def download_candidate(repo, ref, platform, directory):
    tag = ref.removeprefix("refs/tags/")
    release = gh_json(f"repos/{repo}/releases/tags/{tag}")
    if (not isinstance(release, dict) or release.get("tag_name") != tag
            or release.get("draft") is not False
            or not isinstance(release.get("assets"), list)):
        raise ValueError("workflow cache release unavailable")
    name = f"bundle-{platform}.zip"
    assets = [asset for asset in release["assets"]
              if isinstance(asset, dict) and asset.get("name") == name]
    if len(assets) != 1:
        raise ValueError("missing or ambiguous release asset")
    asset = assets[0]
    size, asset_id, digest = asset.get("size"), asset.get("id"), asset.get("digest")
    if (asset.get("state") != "uploaded"
            or type(asset_id) is not int or asset_id <= 0
            or not isinstance(digest, str) or not digest.startswith("sha256:")
            or not DIGEST.fullmatch(digest[7:])
            or type(size) is not int or not 0 < size <= MAX_BYTES):
        raise ValueError("invalid cache asset metadata")
    inner = directory / name
    download_asset(repo, asset_id, inner, size)
    return inner, digest[7:]


def prepare(repo, ref, sha, protected, platform, vcpkg_sha, runner_temp):
    try:
        # The approved client workflow identity is already established by
        # DeskForge. Never select a release/identity from DFP1 or source files.
        if (not protected or not REPO.fullmatch(repo) or not TAG.fullmatch(ref)
                or not SHA.fullmatch(sha) or platform not in PLATFORMS
                or not SHA.fullmatch(vcpkg_sha)):
            raise ValueError("not a protected client workflow tag")
        with tempfile.TemporaryDirectory(dir=runner_temp) as tmp:
            candidate, digest = download_candidate(repo, ref, platform, Path(tmp))
            root = Path(tempfile.mkdtemp(prefix="deskforge-vcpkg-", dir=runner_temp))
            destination = root / "packages"
            path = destination.as_posix()
            if any(c in path for c in ",;\r\n"):
                raise ValueError("unsupported cache path")
            # Metadata digest is only a transport check. The signed subject
            # independently authenticates the bytes and platform/vcpkg pin.
            subject = f"bundle-{platform}-{vcpkg_sha}.zip"
            restore(candidate, destination, digest, repo, repo + SIGNER_PATH, sha, ref,
                    subject=subject)
        print("Workflow-attested vcpkg bundle verified; read-only cache", flush=True)
        return f"clear;files,{path},read"
    except (OSError, ValueError, zipfile.BadZipFile, subprocess.SubprocessError) as exc:
        print(f"vcpkg cache unavailable/rejected ({type(exc).__name__}); clean build", flush=True)
        return "clear"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--platform", required=True, choices=PLATFORMS)
    parser.add_argument("--vcpkg-sha", required=True)
    parser.add_argument("--runner-temp", required=True, type=Path)
    args = parser.parse_args()
    result = prepare(os.environ.get("GITHUB_REPOSITORY", ""),
                     os.environ.get("GITHUB_REF", ""),
                     os.environ.get("GITHUB_SHA", ""),
                     # TEMP ONLY: authorize exactly the disposable namespace in this test tree.
                     os.environ.get("GITHUB_REPOSITORY") == "bashrusakh/rustdesk",
                     args.platform, args.vcpkg_sha, args.runner_temp)
    with open(os.environ["GITHUB_ENV"], "a", encoding="utf-8") as output:
        output.write(f"VCPKG_BINARY_SOURCES={result}\n")


if __name__ == "__main__":
    main()
