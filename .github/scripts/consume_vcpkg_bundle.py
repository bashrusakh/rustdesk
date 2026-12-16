#!/usr/bin/env python3
"""Read only workflow-approved vcpkg bundles; fail closed to a cold install."""

import argparse
import base64
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
import zipfile

from vcpkg_bundle import MAX_BYTES, restore
from vcpkg_inputs import SHA, DIGEST, PLATFORMS, TAG, dependency_key, commit

REPO = "bashrusakh/rustdesk"
SIGNER = REPO + "/.github/workflows/vcpkg-dependency-bundles.yml"
POLICY_BRANCH = "rustqs/dependency-cache"
POLICY_PATH = ".github/vcpkg-approved-bundles.json"
MAX_POLICY_BYTES = 256 * 1024
DOWNLOAD_TIMEOUT = 120
FIELDS = {"platform", "source_sha", "vcpkg_sha", "producer_sha", "producer_ref",
          "release_id", "asset_id", "sha256", "dependency_key", "generation"}


def validate_policy(policy):
    if (not isinstance(policy, dict)
            or set(policy) != {"version", "bundles", "blocked_generations"}
            or type(policy["version"]) is not int or policy["version"] != 2
            or not isinstance(policy["bundles"], list)
            or not isinstance(policy["blocked_generations"], list)
            or len(policy["bundles"]) > 64):
        raise ValueError("invalid bundle policy schema")
    blocked = policy["blocked_generations"]
    if any(not isinstance(x, str) or not DIGEST.fullmatch(x) for x in blocked):
        raise ValueError("invalid blocked generation")
    seen = set()
    for entry in policy["bundles"]:
        if not isinstance(entry, dict) or set(entry) != FIELDS:
            raise ValueError("invalid bundle policy entry")
        if (entry["platform"] not in PLATFORMS
                or any(not isinstance(entry[k], str) or not SHA.fullmatch(entry[k])
                       for k in ("source_sha", "vcpkg_sha", "producer_sha"))
                or any(not isinstance(entry[k], str) or not DIGEST.fullmatch(entry[k])
                       for k in ("sha256", "dependency_key", "generation"))
                or entry["producer_ref"] != "refs/tags/vcpkg-deps-" + entry["generation"] + "-" + entry["source_sha"]
                or any(type(entry[k]) is not int or entry[k] <= 0 for k in ("release_id", "asset_id"))):
            raise ValueError("invalid approved bundle identity")
        key = (entry["platform"], entry["dependency_key"], entry["vcpkg_sha"])
        if key in seen:
            raise ValueError("ambiguous bundle policy")
        if entry["generation"] in blocked:
            raise ValueError("blocked generation is still authorized")
        seen.add(key)
    return policy


def select(policy, platform, key, vcpkg_sha):
    validate_policy(policy)
    if platform not in PLATFORMS or not DIGEST.fullmatch(key) or not SHA.fullmatch(vcpkg_sha):
        raise ValueError("invalid consumer identity")
    return next((entry for entry in policy["bundles"]
                 if (entry["platform"], entry["dependency_key"], entry["vcpkg_sha"])
                 == (platform, key, vcpkg_sha)), None)


def gh_json(endpoint):
    return json.loads(subprocess.check_output(
        ["gh", "api", "--method", "GET", "-H", "Cache-Control: no-cache", endpoint],
        timeout=DOWNLOAD_TIMEOUT))


def policy_head():
    branch = gh_json(f"repos/{REPO}/branches/rustqs%2Fdependency-cache")
    if (not isinstance(branch, dict) or branch.get("name") != POLICY_BRANCH
            or branch.get("protected") is not True
            or not isinstance(branch.get("commit"), dict)):
        raise ValueError("protected dependency policy branch unavailable")
    sha = branch["commit"].get("sha")
    if not isinstance(sha, str) or not SHA.fullmatch(sha):
        raise ValueError("invalid policy head")
    return sha


def read_policy():
    # The immutable signed client workflow pins the repository/branch/path,
    # not a stale policy revision. Resolve one live protected head, then read
    # only its exact blob. No fallback to a previous approval on API failure.
    sha = policy_head()
    blob = gh_json(f"repos/{REPO}/contents/{POLICY_PATH}?ref={sha}")
    if (not isinstance(blob, dict) or blob.get("type") != "file"
            or blob.get("encoding") != "base64"
            or type(blob.get("size")) is not int
            or not 0 < blob["size"] <= MAX_POLICY_BYTES
            or not isinstance(blob.get("content"), str)):
        raise ValueError("invalid policy blob")
    raw = base64.b64decode("".join(blob["content"].split()), validate=True)
    if len(raw) != blob["size"]:
        raise ValueError("policy size mismatch")
    return sha, validate_policy(json.loads(raw))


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


def prepare(policy, platform, key, vcpkg_sha, runner_temp):
    # Unique directory, never restore or reuse an existing writable cache.
    try:
        entry = select(policy, platform, key, vcpkg_sha)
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
    parser.add_argument("--toolchain", required=True)
    parser.add_argument("--source-dir", type=Path, default=Path("."))
    parser.add_argument("--vcpkg-sha", required=True)
    parser.add_argument("--runner-temp", required=True, type=Path)
    args = parser.parse_args()
    result = "clear"
    try:
        if commit(args.source_dir) != args.source_sha:
            raise ValueError("source checkout mismatch")
        key = dependency_key(args.source_dir, args.source_sha, args.platform,
                             args.vcpkg_sha, args.toolchain)
        revision, policy = read_policy()
        print(f"Dependency policy revision: {revision}", flush=True)
        result = prepare(policy, args.platform, key, args.vcpkg_sha, args.runner_temp)
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        print(f"Dependency policy unavailable ({type(exc).__name__}); clean build", flush=True)
    with open(os.environ["GITHUB_ENV"], "a", encoding="utf-8") as output:
        output.write(f"VCPKG_BINARY_SOURCES={result}\n")


if __name__ == "__main__":
    main()
