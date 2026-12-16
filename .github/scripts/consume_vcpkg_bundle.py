#!/usr/bin/env python3
"""Read only workflow-approved vcpkg bundles; fail closed to a cold install."""

import argparse
import json
import os
from pathlib import Path
import re
import stat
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
TRANSPORT_LIMIT = MAX_BYTES + 2 * 1024**2
DOWNLOAD_TIMEOUT = 120
FIELDS = {"platform", "source_sha", "vcpkg_sha", "producer_sha", "producer_ref",
          "artifact_id", "run_id", "sha256"}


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
                or any(type(entry[k]) is not int or entry[k] <= 0 for k in ("artifact_id", "run_id"))):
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


def download_candidate(entry, directory):
    endpoint = f"repos/{REPO}/actions/artifacts/{entry['artifact_id']}"
    meta = gh_json(endpoint)
    if not isinstance(meta, dict) or not isinstance(meta.get("workflow_run"), dict):
        raise ValueError("invalid artifact metadata")
    run = meta["workflow_run"]
    size = meta.get("size_in_bytes")
    if (meta.get("id") != entry["artifact_id"]
            or meta.get("name") != f"candidate-vcpkg-{entry['platform']}"
            or meta.get("expired") is not False
            or run.get("id") != entry["run_id"]
            or run.get("head_sha") != entry["producer_sha"]
            or type(size) is not int or not 0 < size <= TRANSPORT_LIMIT):
        raise ValueError("artifact metadata mismatch")
    transport = directory / "transport.zip"
    # The GitHub archive is only transport; its metadata is not authorization.
    # Bound actual downloaded size as well as advertised size. gh handles auth
    # and signed redirects; do not extract the untrusted transport wholesale.
    with transport.open("xb") as output:
        subprocess.run(["gh", "api", "--method", "GET", endpoint + "/zip"],
                       stdout=output, check=True, timeout=DOWNLOAD_TIMEOUT)
    if not 0 < transport.stat().st_size <= TRANSPORT_LIMIT:
        raise ValueError("artifact transport exceeds size limit")
    inner = directory / f"bundle-{entry['platform']}.zip"
    unpack_transport(transport, inner)
    return inner


def unpack_transport(transport, inner):
    with zipfile.ZipFile(transport) as archive:
        entries = archive.infolist()
        if len(entries) != 1:
            raise ValueError("invalid artifact transport member count")
        item = entries[0]
        if (item.orig_filename != inner.name or item.filename != inner.name
                or stat.S_IFMT(item.external_attr >> 16) not in (0, stat.S_IFREG)
                or item.flag_bits & 1 or not 0 < item.file_size <= MAX_BYTES):
            raise ValueError("invalid artifact transport member")
        with archive.open(item) as source, inner.open("xb") as output:
            remaining = MAX_BYTES
            while chunk := source.read(min(1024**2, remaining + 1)):
                remaining -= len(chunk)
                if remaining < 0:
                    raise ValueError("artifact member exceeds size limit")
                output.write(chunk)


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
