#!/usr/bin/env python3
"""Read only workflow-approved vcpkg bundles; fail closed to a cold install."""

import argparse
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
import zipfile

from vcpkg_bundle import MAX_BYTES, restore

REPO = "bashrusakh/rustdesk"
SIGNER = REPO + "/.github/workflows/vcpkg-dependency-bundles.yml"
PLATFORMS = ("windows", "linux", "android")
SHA = re.compile(r"[0-9a-f]{40}")
DIGEST = re.compile(r"[0-9a-f]{64}")
TAG = re.compile(r"refs/tags/vcpkg-deps-[A-Za-z0-9][A-Za-z0-9._-]*")
DOWNLOAD_TIMEOUT = 120
FIELDS = {"platform", "source_sha", "vcpkg_sha", "producer_sha", "producer_ref",
          "release_id", "asset_id", "sha256"}


def select(policy, platform, source_sha, vcpkg_sha):
    if not isinstance(policy, dict) or set(policy) != {"version", "bundles"} or type(policy["version"]) is not int or policy["version"] != 1:
        raise ValueError("invalid bundle policy schema")
    if not isinstance(policy["bundles"], list):
        raise ValueError("invalid bundle policy entries")
    if platform not in PLATFORMS or not SHA.fullmatch(source_sha) or not SHA.fullmatch(vcpkg_sha):
        raise ValueError("invalid consumer identity")
    seen = set()
    selected = None
    for entry in policy["bundles"]:
        if not isinstance(entry, dict) or set(entry) != FIELDS:
            raise ValueError("invalid bundle policy entry")
        if (entry["platform"] not in PLATFORMS
                or any(not isinstance(entry[k], str) or not SHA.fullmatch(entry[k])
                       for k in ("source_sha", "vcpkg_sha", "producer_sha"))
                or not isinstance(entry["producer_ref"], str) or not TAG.fullmatch(entry["producer_ref"])
                or not isinstance(entry["sha256"], str) or not DIGEST.fullmatch(entry["sha256"])
                or any(type(entry[k]) is not int or entry[k] <= 0 for k in ("release_id", "asset_id"))):
            raise ValueError("invalid approved bundle identity")
        key = (entry["platform"], entry["source_sha"], entry["vcpkg_sha"])
        if key in seen:
            raise ValueError("ambiguous bundle policy")
        seen.add(key)
        if key == (platform, source_sha, vcpkg_sha):
            selected = entry
    return selected


def gh_json(endpoint):
    return json.loads(subprocess.check_output(
        ["gh", "api", "--method", "GET", endpoint], timeout=DOWNLOAD_TIMEOUT))


def download_asset(asset_id, destination, size):
    endpoint = f"repos/{REPO}/releases/assets/{asset_id}"
    with destination.open("xb") as output:
        subprocess.run(["gh", "api", "--method", "GET",
                        "-H", "Accept: application/octet-stream", endpoint],
                       stdout=output, check=True, timeout=DOWNLOAD_TIMEOUT)
    if destination.stat().st_size != size:
        raise ValueError("release asset size mismatch")


def download_candidate(entry, directory):
    tag = entry["producer_ref"].removeprefix("refs/tags/")
    release = gh_json(f"repos/{REPO}/releases/tags/{tag}")
    if (not isinstance(release, dict)
            or release.get("id") != entry["release_id"]
            or release.get("tag_name") != tag
            or release.get("immutable") is not True
            or release.get("draft") is not False
            or not isinstance(release.get("assets"), list)):
        raise ValueError("release is not the approved immutable release")
    name = f"bundle-{entry['platform']}.zip"
    assets = [asset for asset in release["assets"]
              if isinstance(asset, dict) and asset.get("name") == name]
    if len(assets) != 1:
        raise ValueError("missing or ambiguous release asset")
    asset = assets[0]
    size = asset.get("size")
    if (asset.get("id") != entry["asset_id"]
            or asset.get("state") != "uploaded"
            or asset.get("digest") != "sha256:" + entry["sha256"]
            or type(size) is not int or not 0 < size <= MAX_BYTES):
        raise ValueError("release asset identity mismatch")
    # Release metadata gates transport, not trust. The independently pinned
    # digest and exact build provenance are verified again by restore().
    inner = directory / name
    download_asset(entry["asset_id"], inner, size)
    return inner


def prepare(policy_path, platform, source_sha, vcpkg_sha, runner_temp):
    # Unique directory, never restore or reuse an existing writable cache.
    try:
        policy = json.loads(policy_path.read_text(encoding="utf-8"))
        entry = select(policy, platform, source_sha, vcpkg_sha)
        if entry is None:
            print("No approved vcpkg bundle; clean build", flush=True)
            return "clear"
        root = Path(tempfile.mkdtemp(prefix="deskforge-vcpkg-", dir=runner_temp))
        destination = root / "packages"
        with tempfile.TemporaryDirectory(dir=root) as tmp:
            candidate = download_candidate(entry, Path(tmp))
            restore(candidate, destination, entry["sha256"], REPO, SIGNER,
                    entry["producer_sha"], entry["producer_ref"])
        path = destination.as_posix()
        if any(c in path for c in ",;\r\n"):
            raise ValueError("unsupported cache path")
        print("Approved vcpkg bundle verified; read-only cache", flush=True)
        return f"clear;files,{path},read"
    except (OSError, ValueError, zipfile.BadZipFile, subprocess.SubprocessError) as exc:
        # Never pass downloaded data or arbitrary exception contents into
        # workflow commands. Failure cannot authorize a different cache.
        print(f"vcpkg bundle unavailable/rejected ({type(exc).__name__}); clean build", flush=True)
        return "clear"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--platform", required=True, choices=PLATFORMS)
    parser.add_argument("--source-sha", required=True)
    parser.add_argument("--vcpkg-sha", required=True)
    parser.add_argument("--runner-temp", required=True, type=Path)
    args = parser.parse_args()
    policy = Path(__file__).with_name("vcpkg-approved-bundles.json")
    result = prepare(policy, args.platform, args.source_sha, args.vcpkg_sha, args.runner_temp)
    with open(os.environ["GITHUB_ENV"], "a", encoding="utf-8") as output:
        output.write(f"VCPKG_BINARY_SOURCES={result}\n")


if __name__ == "__main__":
    main()
