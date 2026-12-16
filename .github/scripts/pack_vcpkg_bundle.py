#!/usr/bin/env python3
"""Package native vcpkg ABI archives from a fresh write-only cache."""

import argparse
import hashlib
from pathlib import Path
import zipfile

from vcpkg_bundle import MAX_BYTES, MAX_PACKAGES, package_name


def pack(cache, output):
    if not cache.is_dir() or cache.is_symlink() or output.exists():
        raise ValueError("invalid input cache or existing output")
    packages = []
    total = 0
    for parent in sorted(cache.iterdir()):
        if parent.is_symlink() or not parent.is_dir():
            raise ValueError(f"unexpected cache entry: {parent.name}")
        for path in sorted(parent.iterdir()):
            name = path.relative_to(cache).as_posix()
            if path.is_symlink() or not path.is_file() or not package_name(name):
                raise ValueError(f"unexpected native archive: {name}")
            size = path.stat().st_size
            if size <= 0 or not zipfile.is_zipfile(path):
                raise ValueError(f"invalid native ZIP: {name}")
            packages.append((path, name))
            total += size
    if not 0 < len(packages) <= MAX_PACKAGES or total > MAX_BYTES:
        raise ValueError("bundle package count or size outside policy")
    with zipfile.ZipFile(output, "x", compression=zipfile.ZIP_STORED) as archive:
        for path, name in packages:
            archive.write(path, name)
    if output.stat().st_size > MAX_BYTES:
        output.unlink()
        raise ValueError("bundle exceeds size limit")
    with output.open("rb") as stream:
        sha = hashlib.file_digest(stream, "sha256").hexdigest()
    print(f"Packages: {len(packages)}; bytes: {output.stat().st_size}; SHA-256: {sha}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("cache", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    pack(args.cache, args.output)
