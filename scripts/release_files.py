"""Collect and check the files for a draft GitHub release.

Run by the create-draft-release action from its working directory. Each line
of `--files` is a path or glob (`*`, `?` and `[...]`, matched within one
directory level) that must match at least one non-empty regular file. A
GitHub release names each asset by its file name, so two files that share a
name in different directories are refused rather than silently replacing each
other.

Writes the files to upload, one per line, to `--list`; the absolute paths to
attest to `--subjects` (everything except `.sha256` and `.sig` files and
`latest.json`); and a Markdown list to `--summary`. Exits 1 with `::error::`
annotations for every problem found.
"""

from __future__ import annotations

import argparse
import glob
import sys
from collections.abc import Sequence
from pathlib import Path

_NOT_ATTESTED_SUFFIXES = (".sha256", ".sig")
_NOT_ATTESTED_NAMES = frozenset({"latest.json"})


class ReleaseFilesError(ValueError):
    """The release files can't be uploaded as given; carries every problem."""

    def __init__(self, problems: Sequence[str]) -> None:
        super().__init__("; ".join(problems))
        self.problems = list(problems)


def parse_patterns(raw: str) -> list[str]:
    """Split newline-separated patterns, trimming blanks; spaces inside a pattern stay."""
    return [line.strip() for line in raw.splitlines() if line.strip()]


def collect(patterns: Sequence[str], notes_file: str, root: Path) -> list[str]:
    """Return the sorted, unique files the patterns match under `root`."""
    problems: list[str] = []
    notes = root / notes_file
    if not notes.is_file() or notes.stat().st_size == 0:
        problems.append(f"The notes file {notes_file} is missing or empty")
    if not patterns:
        problems.append("No release files given")
    found: set[str] = set()
    for pattern in patterns:
        matches = sorted(
            match
            for match in glob.glob(pattern, root_dir=root)
            if (root / match).is_file()
        )
        if not matches:
            problems.append(f"No release file matches {pattern}")
        for match in matches:
            if (root / match).stat().st_size == 0:
                problems.append(f"Release file {match} is empty")
            found.add(Path(match).as_posix())
    by_name: dict[str, list[str]] = {}
    for file in sorted(found):
        by_name.setdefault(Path(file).name, []).append(file)
    for name, files in by_name.items():
        if len(files) > 1:
            problems.append(
                f"Release files {', '.join(files)} would all upload as {name}"
            )
    if problems:
        raise ReleaseFilesError(problems)
    return sorted(found)


def is_attested(file: str) -> bool:
    """Whether a release file gets a build provenance attestation."""
    name = Path(file).name
    return name not in _NOT_ATTESTED_NAMES and not name.endswith(_NOT_ATTESTED_SUFFIXES)


def summary(files: Sequence[str], root: Path) -> str:
    """Markdown listing each file and its size, for the job summary."""
    lines = ["### Release files", ""]
    lines += [f"- `{file}` ({(root / file).stat().st_size} bytes)" for file in files]
    return "\n".join(lines) + "\n"


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--files", required=True, help="Newline-separated paths or globs"
    )
    parser.add_argument("--notes-file", required=True)
    parser.add_argument(
        "--list", required=True, type=Path, help="Where to write the files to upload"
    )
    parser.add_argument(
        "--subjects",
        required=True,
        type=Path,
        help="Where to write the paths to attest",
    )
    parser.add_argument(
        "--summary", type=Path, help="Markdown file to append the list to"
    )
    args = parser.parse_args(argv)
    root = Path.cwd()
    try:
        files = collect(parse_patterns(args.files), args.notes_file, root)
    except ReleaseFilesError as error:
        for problem in error.problems:
            print(f"::error::{problem}", file=sys.stderr)
        return 1
    args.list.write_text("".join(f"{file}\n" for file in files), encoding="utf-8")
    args.subjects.write_text(
        "".join(f"{(root / file).resolve()}\n" for file in files if is_attested(file)),
        encoding="utf-8",
    )
    text = summary(files, root)
    print(text, end="")
    if args.summary:
        with args.summary.open("a", encoding="utf-8") as handle:
            handle.write(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
