#!/usr/bin/env python3
"""Delete Cargo build output that a set of commands no longer uses.

CI restores the previous target/, builds, and saves the result, so output for
old dependency versions, features and source piles up in every cache. Cargo has
no command that removes only those, but `--message-format=json` reports each
artifact a build uses, including the ones it reuses. So rerun CI's commands
(already built, so nothing compiles), record every folder they report, and
delete the rest. No file dates are involved.

    cargo test --no-run --message-format=json | prune_cargo_target.py record
    cargo build --message-format=json | prune_cargo_target.py record
    prune_cargo_target.py prune

Record after each command, because each one replaces the binaries the last one
copied to target/debug. Pipe Cargo in rather than starting it from here: Apple's
/usr/bin/python3 sets SDKROOT and CPATH, and crates that compile C rebuild when
those change.

A missed folder could only cost a rebuild, never a wrong build, because Cargo
recompiles whatever is missing. It needs only the standard library.
"""

from __future__ import annotations

import argparse
import filecmp
import json
import os
import re
import shutil
import sys
from collections.abc import Iterable
from pathlib import Path

# Cargo gives each compiled unit a folder: <profile>/build/<package>/<hash>/.
UNIT_HASH = re.compile(r"[0-9a-f]{16}")
STATE_NAME = ".ci-cargo-units-in-use"


class PruneError(Exception):
    """The artifacts in use are not all known, so nothing may be deleted."""


def all_units(target: Path) -> set[Path]:
    """Find every unit folder, with or without a target triple folder."""
    return {
        unit
        for pattern in ("*/build/*/*", "*/*/build/*/*")
        for unit in target.glob(pattern)
        if UNIT_HASH.fullmatch(unit.name) and unit.is_dir()
    }


def unit_of(path: Path, units: set[Path]) -> Path | None:
    return next((parent for parent in path.parents if parent in units), None)


def units_copied_to(path: Path, target: Path, units: set[Path]) -> set[Path]:
    """Find the units whose output Cargo copied or linked to `path`.

    Cargo reports a final binary only where it put it for people to run, such
    as target/debug/my-cli, and not in the unit folder it reuses.
    """
    if not path.is_file():
        return set()
    # Stay in the same profile, so a debug binary can't match a release build.
    profile = next((p for p in path.parents if (p / "build").is_dir()), target)
    stem = path.stem.replace("-", "_")
    return {
        unit
        for unit in units
        if unit.is_relative_to(profile)
        for output in (unit / "out").glob(f"{stem}*")
        if output.is_file() and filecmp.cmp(output, path, shallow=False)
    }


def units_in_use(messages: Iterable[str], target: Path) -> tuple[set[Path], int]:
    """Return the units behind one command's messages, and how many it compiled."""
    units = all_units(target)
    used: set[Path] = set()
    compiled = 0
    succeeded = False
    for line in messages:
        if not line.startswith("{"):
            continue
        message = json.loads(line)
        reason = message.get("reason")
        if reason == "build-finished":
            succeeded = message["success"]
            continue
        if reason == "build-script-executed":
            paths = [Path(message["out_dir"]).resolve()]
        elif reason == "compiler-artifact":
            paths = [Path(name).resolve() for name in message["filenames"]]
            compiled += not message.get("fresh", True)
        else:
            continue
        found = {unit for path in paths if (unit := unit_of(path, units))}
        if not found:
            for path in paths:
                found |= units_copied_to(path, target, units)
        if not found:
            raise PruneError(f"No build folder found for {', '.join(map(str, paths))}")
        used |= found
    if not succeeded:
        raise PruneError("Cargo did not report a finished build")
    return used, compiled


def size_of(directory: Path) -> int:
    return sum(
        path.lstat().st_size for path in directory.rglob("*") if not path.is_dir()
    )


def record(messages: Iterable[str], target: Path) -> str:
    """Add the units one Cargo command uses to the record."""
    used, compiled = units_in_use(messages, target)
    with (target / STATE_NAME).open("a", encoding="utf-8") as state:
        state.writelines(f"{unit.relative_to(target).as_posix()}\n" for unit in used)
    return f"Uses {len(used)} build folders; compiled {compiled} artifacts."


def prune(target: Path) -> str:
    """Delete every unit that no recorded command uses."""
    state = target / STATE_NAME
    if not state.is_file():
        raise PruneError("No build folders were recorded")
    used = {target / name for name in state.read_text(encoding="utf-8").splitlines()}
    state.unlink()
    stale = all_units(target) - used
    freed = sum(size_of(unit) for unit in stale)
    for unit in stale:
        shutil.rmtree(unit)
    return (
        f"Deleted {len(stale)} unused build folders ({freed / 1e6:.0f} MB) "
        f"and kept {len(used)}."
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument(
        "step",
        choices=["record", "prune"],
        help="record the folders in Cargo's JSON on stdin, or delete all others",
    )
    parser.add_argument(
        "--target-dir",
        type=Path,
        default=Path(os.environ.get("CARGO_TARGET_DIR") or "target"),
        help="Cargo target directory path (default: CARGO_TARGET_DIR or target)",
    )
    args = parser.parse_args(argv)
    target = args.target_dir.resolve()
    try:
        print(record(sys.stdin, target) if args.step == "record" else prune(target))
    except PruneError as error:
        print(f"{error}.", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
