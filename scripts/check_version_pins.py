#!/usr/bin/env python3
"""Fail when a commit-pinned action's comment names a branch instead of a version.

A pin such as `uses: owner/repo@<sha> # main` passes every check on the day it
is written, because `main` still points at that commit. Once the branch moves,
zizmor's ref-version-mismatch audit fails the workflow, weeks after the change
that caused it. Renovate also reads the comment to update the pin, and only
follows release tags.

This check runs at commit time instead: every `uses:` pinned to a full commit
SHA must carry a version comment, such as `# v1.2.0`, `# v1` or
`# 2026.12.07.1`, naming the release tag that points at that commit. Local
actions (`./` and `$/`), Docker images and refs that are not commit SHAs are
left to other checks.

Pass workflow and composite action files as arguments, as pre-commit does.
Add `# pin: allow` to a `uses:` line to accept one pin on purpose.
It needs only the standard library.
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

ALLOW = "pin: allow"
USES = re.compile(
    r"^\s*(?:-\s+)?uses:\s*['\"]?(?P<action>[^@\s'\"]+)@(?P<ref>[^\s'\"#]+)['\"]?"
    r"\s*(?:#\s*(?P<comment>.*))?$"
)
SHA = re.compile(r"^[0-9a-f]{40}$")
VERSION = re.compile(r"^v?\d+(\.\d+)*([-+][0-9A-Za-z.-]+)?(\s|$)")


def problems(path: Path) -> list[str]:
    """Return one message per commit-pinned action without a version comment."""
    found: list[str] = []
    lines = path.read_text(encoding="utf-8").splitlines()
    for index, line in enumerate(lines):
        match = USES.match(line)
        if not match or ALLOW in line:
            continue
        action = match.group("action")
        if action.startswith(("./", "$/", "docker://")):
            continue
        if not SHA.match(match.group("ref")):
            continue
        comment = (match.group("comment") or "").strip()
        if VERSION.match(comment):
            continue
        what = f"'# {comment}'" if comment else "no version comment"
        found.append(
            f"{path}:{index + 1}: {action} is pinned to a commit with {what}; "
            "name the release tag at that commit, such as '# v1.2.0'"
        )
    return found


def main(argv: list[str] | None = None) -> int:
    paths = [Path(arg) for arg in (sys.argv[1:] if argv is None else argv)]
    found = [message for path in paths for message in problems(path)]
    for message in found:
        print(message)
    if found:
        print(
            "A branch in the comment goes stale when the branch moves, and zizmor's "
            f"ref-version-mismatch audit then fails. Add `# {ALLOW}` to keep a pin."
        )
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main())
