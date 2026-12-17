#!/usr/bin/env python3
"""Publish or resume the cache release belonging to the current workflow tag."""

import hashlib
import json
import os
from pathlib import Path
import subprocess
import tempfile

from consume_vcpkg_bundle import download_asset, gh_json, PLATFORMS, SIGNER_PATH, SHA
from vcpkg_bundle import MAX_BYTES, verify_attestation, verify_digest

TITLE = "vcpkg dependencies "
NOTES = "Native dependency cache for this reviewed workflow tag."


def gh(*args):
    subprocess.run(["gh", *args], check=True, timeout=300)


def existing_release(repo, tag):
    result = subprocess.run(
        ["gh", "release", "view", tag, "--repo", repo, "--json", "databaseId"],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, timeout=120)
    if result.returncode:
        # gh's release lookup handles drafts as well as published releases.
        if result.stderr.strip().lower() == "release not found":
            return None
        raise RuntimeError("release lookup failed: " + result.stderr.strip())
    release_id = json.loads(result.stdout)["databaseId"]
    return gh_json(f"repos/{repo}/releases/{release_id}")


def digest_file(path):
    if not 0 < path.stat().st_size <= MAX_BYTES:
        raise ValueError("invalid bundle size")
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def authenticate(path, repo, sha, ref, platform, vcpkg_sha):
    digest = digest_file(path)
    verify_attestation(path, repo, repo + SIGNER_PATH, sha, ref,
                       f"bundle-{platform}-{vcpkg_sha}.zip", digest)
    return digest


def publish(directory, repo, ref, sha, vcpkg_sha):
    if not ref.startswith("refs/tags/") or not SHA.fullmatch(sha) or not SHA.fullmatch(vcpkg_sha):
        raise ValueError("invalid publication identity")
    tag = ref.removeprefix("refs/tags/")
    title = TITLE + tag
    files = {f"bundle-{p}.zip": p for p in PLATFORMS}
    # Authenticate all three local candidates before making any remote changes.
    for name, platform in files.items():
        authenticate(directory / name, repo, sha, ref, platform, vcpkg_sha)

    release = existing_release(repo, tag)
    if release is None:
        gh("release", "create", tag, "--repo", repo, "--verify-tag", "--draft",
           "--latest=false", "--title", title, "--notes", NOTES)
        release = existing_release(repo, tag)
    if (not isinstance(release, dict) or release.get("tag_name") != tag
            or release.get("name") != title or release.get("body") != NOTES
            or type(release.get("draft")) is not bool
            or not isinstance(release.get("assets"), list)):
        raise ValueError("refusing to modify a release not owned by the cache producer")
    assets = {asset["name"]: asset for asset in release["assets"]}
    if len(assets) != len(release["assets"]) or set(assets) - set(files):
        raise ValueError("unexpected cache release assets")
    if not release["draft"] and set(assets) != set(files):
        raise ValueError("published cache release is incomplete; never overwrite it")

    # A rerun resumes a partial draft or verifies an already published release.
    # Never replace an uploaded asset, including on a rerun with new bytes.
    for name, platform in files.items():
        asset = assets.get(name)
        if asset is not None and asset.get("state") == "starter" and release["draft"]:
            gh("api", "--method", "DELETE", f"repos/{repo}/releases/assets/{asset['id']}")
            asset = None
        if asset is None:
            gh("release", "upload", tag, str(directory / name), "--repo", repo)
        else:
            if (asset.get("state") != "uploaded" or type(asset.get("size")) is not int
                    or not 0 < asset["size"] <= MAX_BYTES):
                raise ValueError("invalid existing cache asset")
            with tempfile.TemporaryDirectory() as tmp:
                path = Path(tmp) / name
                download_asset(repo, asset["id"], path, asset["size"])
                digest = authenticate(path, repo, sha, ref, platform, vcpkg_sha)
                if asset.get("digest") != "sha256:" + digest:
                    raise ValueError("existing release digest mismatch")
    if release["draft"]:
        gh("release", "edit", tag, "--repo", repo, "--draft=false", "--latest=false")
    print(f"Dependency cache published and verified for {tag}", flush=True)


if __name__ == "__main__":
    import sys
    publish(Path(sys.argv[1]), os.environ["GITHUB_REPOSITORY"], os.environ["GITHUB_REF"],
            os.environ["GITHUB_SHA"], os.environ["VCPKG_COMMIT_ID"])
