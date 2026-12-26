#!/usr/bin/env python3
"""Fail when a workflow caches Rust builds without the shared cache actions.

Repositories that cache Cargo with Swatinem/rust-cache or actions/cache
directly drift apart: one gets a fix, such as saving only from the default
branch, and the others keep the old behaviour. Routing every Rust cache
through rust-cache, macos-rust-cache and macos-rust-cache-finish from this
repository keeps the policy in one place.

Pass workflow and composite action files as arguments, as pre-commit does.
Add `# rust-cache: allow` to a `uses:` line to accept one step on purpose.
It needs only the standard library.
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

ALLOW = "rust-cache: allow"
USES = re.compile(r"^(?P<indent>\s*)(?:-\s+)?uses:\s*['\"]?(?P<action>[^@\s'\"]+)@")
STEP = re.compile(r"^(?P<indent>\s*)-\s")
# Paths that hold Cargo's registry, git checkouts or build output.
CARGO_PATH = re.compile(r"(\.cargo\b|(^|[\s/'\"])target(/|\s*$))")

SHARED = "JacksonFergusonDev/ci-cd-release-infrastructure/.github/actions/rust-cache"


def step_body(lines: list[str], start: int) -> list[str]:
    """Return the lines of the step whose `uses:` is on line `start`."""
    # Find the line that opens this step: the nearest `- ` at or above it.
    opener = start
    while opener >= 0 and not STEP.match(lines[opener]):
        opener -= 1
    if opener < 0:
        return lines[start:]
    indent = len(STEP.match(lines[opener]).group("indent"))  # type: ignore[union-attr]
    end = opener + 1
    while end < len(lines):
        line = lines[end]
        stripped = line.lstrip()
        if stripped and len(line) - len(stripped) <= indent:
            break
        end += 1
    return lines[opener:end]


def problems(path: Path) -> list[str]:
    """Return one message per step that caches Rust outside the shared actions."""
    lines = path.read_text(encoding="utf-8").splitlines()
    found: list[str] = []
    for index, line in enumerate(lines):
        match = USES.match(line)
        if not match or ALLOW in line:
            continue
        action = match.group("action")
        where = f"{path}:{index + 1}"
        if action == "Swatinem/rust-cache":
            found.append(
                f"{where}: use {SHARED} instead of Swatinem/rust-cache, "
                "so every repository saves and prunes Rust caches the same way"
            )
        elif action in {"actions/cache", "actions/cache/restore", "actions/cache/save"}:
            body = step_body(lines, index)
            if any(CARGO_PATH.search(item) for item in body):
                found.append(
                    f"{where}: this {action} step caches Cargo paths; use {SHARED} "
                    "or macos-rust-cache instead"
                )
    return found


def main(argv: list[str] | None = None) -> int:
    paths = [Path(arg) for arg in (sys.argv[1:] if argv is None else argv)]
    found = [message for path in paths for message in problems(path)]
    for message in found:
        print(message)
    if found:
        print(f"Add `# {ALLOW}` to a uses: line to keep a step on purpose.")
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main())
