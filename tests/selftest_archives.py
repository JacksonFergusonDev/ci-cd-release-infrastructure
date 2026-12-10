"""Check the archives the self-test workflow built with build-rust-binary.

Run from the repository root after downloading every `bin-*` artifact into one
directory: `python3 -m tests.selftest_archives DIR --binary NAME --version X.Y.Z
--targets T1,T2 --extra LICENSE --extra readme.txt`. Each target must have
exactly one archive in the format its platform uses, holding exactly the
binary and the extra files (no AppleDouble or directory entries, executable
bit kept in tarballs), and a `.sha256` that matches it.
"""

from __future__ import annotations

import argparse
import hashlib
import stat
import sys
import tarfile
import zipfile
from collections.abc import Sequence
from pathlib import Path

from scripts.rust_release_matrix import build, parse_targets


def check_archive(
    directory: Path,
    *,
    binary: str,
    version: str,
    target: str,
    ext: str,
    archive_format: str,
    extras: Sequence[str],
) -> list[str]:
    """Return the problems with one target's archive and checksum."""
    name = f"{binary}-v{version}-{target}.{archive_format}"
    archive = directory / name
    if not archive.is_file():
        return [f"{target}: {name} is missing"]
    problems: list[str] = []
    expected = sorted([f"{binary}{ext}", *extras])
    if archive_format == "zip":
        with zipfile.ZipFile(archive) as bundle:
            names = sorted(bundle.namelist())
            broken = bundle.testzip()
            if broken:
                problems.append(f"{target}: {broken} is corrupt in {name}")
    else:
        with tarfile.open(archive) as bundle:
            members = bundle.getmembers()
            names = sorted(member.name for member in members)
            for member in members:
                if member.name == binary and not member.mode & stat.S_IXUSR:
                    problems.append(f"{target}: {binary} isn't executable in {name}")
    if names != expected:
        problems.append(f"{target}: {name} holds {names}, expected {expected}")
    checksum = directory / f"{name}.sha256"
    if not checksum.is_file():
        problems.append(f"{target}: {checksum.name} is missing")
    else:
        digest = hashlib.sha256(archive.read_bytes()).hexdigest()
        if checksum.read_text(encoding="utf-8") != f"{digest}  {name}\n":
            problems.append(f"{target}: {checksum.name} doesn't match {name}")
    return problems


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("directory", type=Path)
    parser.add_argument("--binary", required=True)
    parser.add_argument("--version", required=True)
    parser.add_argument("--targets", required=True)
    parser.add_argument("--extra", action="append", default=[])
    args = parser.parse_args(argv)
    problems: list[str] = []
    rows = build(parse_targets(args.targets))["include"]
    for row in rows:
        problems += check_archive(
            args.directory,
            binary=args.binary,
            version=args.version,
            target=row["target"],
            ext=row["ext"],
            archive_format=row["archive"],
            extras=args.extra,
        )
    for problem in problems:
        print(f"::error::{problem}", file=sys.stderr)
    if not problems:
        print(
            f"All {len(rows)} archives hold {args.binary} and {', '.join(args.extra)}, with matching checksums."
        )
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
