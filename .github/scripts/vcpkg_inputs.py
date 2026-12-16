#!/usr/bin/env python3
"""Stable dependency identities, independent of application-only commits."""

import hashlib
import json
from pathlib import Path
import re
import subprocess

SHA = re.compile(r"[0-9a-f]{40}")
DIGEST = re.compile(r"[0-9a-f]{64}")
PLATFORMS = ("windows", "linux", "android")
LLVM_VERSION = "15.0.6"
NDK_VERSION = "r28c"
TOOLCHAINS = {
    "windows": f"windows-2022/llvm-{LLVM_VERSION}/x64-windows-static/host=x64-windows-static",
    "linux": "ubuntu-24.04/x64-linux",
    "android": f"ubuntu-24.04/ndk-{NDK_VERSION}/arm64-android",
}
SOURCE_PATHS = ("vcpkg.json", "vcpkg-configuration.json", "res/vcpkg",
                "res/vcpkg-triplets", "flutter/build_android_deps.sh")
RECIPE_PATHS = (
    ".github/workflows/vcpkg-dependency-bundles.yml",
    ".github/workflows/vcpkg-native-dependencies.yml",
    ".github/scripts/vcpkg_inputs.py",
    ".github/scripts/pack_vcpkg_bundle.py",
    ".github/scripts/vcpkg_bundle.py",
)
TAG = re.compile(r"vcpkg-deps-([0-9a-f]{64})-([0-9a-f]{40})")


def git(repo, *args):
    return subprocess.check_output(["git", "-C", str(repo), *args], timeout=30)


def commit(repo):
    value = git(repo, "rev-parse", "HEAD").decode("ascii").strip()
    if not SHA.fullmatch(value):
        raise ValueError("invalid Git commit")
    return value


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def source_inputs(repo, sha):
    if not SHA.fullmatch(sha):
        raise ValueError("invalid source SHA")
    manifest = json.loads(git(repo, "show", f"{sha}:vcpkg.json"))
    entries = git(repo, "ls-tree", "-z", sha, "--", *SOURCE_PATHS).decode("utf-8").split("\0")
    trees = {}
    for entry in filter(None, entries):
        metadata, name = entry.split("\t", 1)
        mode, kind, oid = metadata.split()
        if kind not in ("blob", "tree") or mode not in ("100644", "100755", "040000"):
            raise ValueError("unsupported dependency input type")
        trees[name] = entry
    if "vcpkg-configuration.json" in trees:
        if "vcpkg-configuration" in manifest:
            raise ValueError("ambiguous vcpkg configuration")
        config = json.loads(git(repo, "show", f"{sha}:vcpkg-configuration.json"))
    else:
        config = manifest.get("vcpkg-configuration", {})
    if not isinstance(config, dict) or config.get("registries"):
        raise ValueError("unsupported registry configuration")
    for field, permitted in (("overlay-ports", "./res/vcpkg"),
                             ("overlay-triplets", "./res/vcpkg-triplets")):
        values = config.get(field, [])
        if not isinstance(values, list) or any(v not in (permitted, permitted[2:]) for v in values):
            raise ValueError("unsupported overlay path")
        if values and permitted[2:] not in trees:
            raise ValueError("overlay directory missing")
    registry = config.get("default-registry", {})
    if not isinstance(registry, dict) or registry.get("kind", "builtin") != "builtin":
        raise ValueError("unsupported default registry")
    baseline = registry.get("baseline", manifest.get("builtin-baseline"))
    if not isinstance(baseline, str) or not SHA.fullmatch(baseline):
        raise ValueError("missing pinned vcpkg baseline")
    return baseline, trees


def dependency_key(repo, sha, platform, vcpkg_sha, toolchain):
    if platform not in PLATFORMS or not SHA.fullmatch(vcpkg_sha) or not toolchain:
        raise ValueError("invalid dependency identity")
    _, trees = source_inputs(repo, sha)
    return digest({"schema": 1, "platform": platform, "vcpkg": vcpkg_sha,
                   "toolchain": toolchain, "inputs": trees})


def identify(workflow, source):
    source_sha = commit(source)
    producer_sha = commit(workflow)
    vcpkg_sha, _ = source_inputs(source, source_sha)
    keys = {p: dependency_key(source, source_sha, p, vcpkg_sha, TOOLCHAINS[p])
            for p in PLATFORMS}
    recipe = git(workflow, "ls-tree", "-z", producer_sha, "--", *RECIPE_PATHS).decode("utf-8")
    if len(list(filter(None, recipe.split("\0")))) != len(RECIPE_PATHS):
        raise ValueError("incomplete dependency recipe")
    generation = digest({"keys": keys, "recipe": recipe})
    return dict(source_sha=source_sha, producer_sha=producer_sha, vcpkg_sha=vcpkg_sha,
                generation=generation, keys=keys, llvm_version=LLVM_VERSION,
                ndk_version=NDK_VERSION)


def tag_for(identity):
    return f"vcpkg-deps-{identity['generation']}-{identity['source_sha']}"
