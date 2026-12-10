"""Build the GitHub Actions matrix for release builds of Rust target triples.

Every release workflow builds the same handful of targets, and the runner each
one builds on is where they drift apart: an Intel macOS runner queues for half
an hour or more, so `x86_64-apple-darwin` is cross-compiled on Apple silicon
instead. Choosing runners here keeps that decision in one place.

Usage: `rust_release_matrix.py <targets> [--macos-runner LABEL]`, where
`<targets>` is a comma- or newline-separated list of target triples. Prints a
compact JSON object `{"include": [...]}` for `fromJSON()` in a `matrix:`.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from collections.abc import Sequence
from typing import TypedDict

DEFAULT_MACOS_RUNNER = "macos-15"


class Entry(TypedDict):
    """One matrix row; every field is a string so workflows can compare it."""

    target: str
    os: str
    platform: str
    arch: str
    archive: str
    ext: str
    cross: str


# Runner, platform label, arch label, archive format, executable suffix.
# `None` as the runner means the caller's macOS runner, which is Apple silicon.
_TARGETS: dict[str, tuple[str | None, str, str, str, str]] = {
    "aarch64-apple-darwin": (None, "macOS", "arm64", "tar.gz", ""),
    "x86_64-apple-darwin": (None, "macOS", "x64", "tar.gz", ""),
    "x86_64-unknown-linux-gnu": ("ubuntu-24.04", "Linux", "x64", "tar.gz", ""),
    "aarch64-unknown-linux-gnu": ("ubuntu-24.04-arm", "Linux", "arm64", "tar.gz", ""),
    "x86_64-pc-windows-msvc": ("windows-2025", "Windows", "x64", "zip", ".exe"),
    "aarch64-pc-windows-msvc": ("windows-11-arm", "Windows", "arm64", "zip", ".exe"),
}


class Matrix(TypedDict):
    """The value for a job's `strategy.matrix`."""

    include: list[Entry]


class MatrixError(ValueError):
    """The target list or runner can't produce a release matrix."""


def parse_targets(raw: str) -> list[str]:
    """Split a comma- or newline-separated list, dropping blanks and duplicates."""
    seen: list[str] = []
    for item in re.split(r"[,\s]+", raw):
        if item and item not in seen:
            seen.append(item)
    return seen


def build(targets: Sequence[str], macos_runner: str = DEFAULT_MACOS_RUNNER) -> Matrix:
    """Return the matrix for `targets`, in the order given."""
    if not targets:
        raise MatrixError("no targets given")
    if "intel" in macos_runner:
        raise MatrixError(
            f"{macos_runner} is an Intel runner; pick an Apple silicon one. "
            "x86_64-apple-darwin is cross-compiled there."
        )
    unknown = [target for target in targets if target not in _TARGETS]
    if unknown:
        known = ", ".join(_TARGETS)
        raise MatrixError(f"unknown target(s) {', '.join(unknown)}; known: {known}")
    include: list[Entry] = []
    for target in targets:
        runner, os_label, arch, archive, ext = _TARGETS[target]
        include.append(
            Entry(
                target=target,
                os=runner or macos_runner,
                platform=f"{os_label} {arch}",
                arch=arch,
                archive=archive,
                ext=ext,
                cross="true" if target == "x86_64-apple-darwin" else "false",
            )
        )
    return Matrix(include=include)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("targets", help="Comma- or newline-separated target triples")
    parser.add_argument("--macos-runner", default=DEFAULT_MACOS_RUNNER)
    args = parser.parse_args(argv)
    try:
        matrix = build(parse_targets(args.targets), args.macos_runner)
    except MatrixError as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    print(json.dumps(matrix, separators=(",", ":")))
    return 0


if __name__ == "__main__":
    sys.exit(main())
