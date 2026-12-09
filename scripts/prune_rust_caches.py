#!/usr/bin/env python3
"""Delete superseded Rust caches so a repository stays under GitHub's 10 GB limit.

Every push to the default branch saves Rust caches under new keys: the
Swatinem/rust-cache key ends in hashes of the Rust environment and lockfiles,
and the macos-rust-cache key ends in the toolchain, runner image, lockfile and
source tree. Nothing deletes the old entries, so GitHub evicts least recently
used caches once a repository passes 10 GB, which can push out the newest
caches that pull requests restore from.

This keeps only the newest cache in each group on one ref and deletes the rest.
A group is one cache stream: the same key prefix, job, OS and architecture for
Swatinem caches, and the same target and job for macos-rust-cache. Caches with
any other key are left alone.

It needs only the standard library and the gh CLI, so it runs on any GitHub
hosted runner without installing anything.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
from dataclasses import dataclass

# v0-rust-<key>-<job>-<OS>-<arch>-<environment hash>-<lockfile hash>
SWATINEM = re.compile(r"^(v\d+-rust-.+)-[0-9a-f]{8}-[0-9a-f]{8}$")
# macos-target-v2-<target>-<job>-<toolchain>-<image version>-<lockfile>-<tree>
# (v1 had the image before the toolchain). Both start with 8 date digits.
MACOS = re.compile(r"^(macos-target-v\d+-.+?)-\d{8}")


@dataclass(frozen=True)
class Cache:
    """One entry from the GitHub Actions cache API."""

    id: int
    key: str
    created_at: str
    size_in_bytes: int


def group_of(key: str) -> str | None:
    """Return the cache stream a key belongs to, or None to leave it alone."""
    for pattern in (SWATINEM, MACOS):
        match = pattern.match(key)
        if match:
            return match.group(1)
    return None


def superseded(caches: list[Cache]) -> list[Cache]:
    """Return every cache that a newer cache in the same group replaces."""
    groups: dict[str, list[Cache]] = {}
    for cache in caches:
        group = group_of(cache.key)
        if group is not None:
            groups.setdefault(group, []).append(cache)
    stale: list[Cache] = []
    for members in groups.values():
        # ISO 8601 timestamps sort chronologically; the id breaks ties.
        members.sort(key=lambda c: (c.created_at, c.id), reverse=True)
        stale.extend(members[1:])
    return sorted(stale, key=lambda c: c.key)


def gh(*args: str) -> str:
    """Run the gh CLI and return its standard output."""
    result = subprocess.run(["gh", *args], check=True, capture_output=True, text=True)
    return result.stdout


def default_ref(repo: str) -> str:
    """Return the full ref of the repository's default branch."""
    branch = gh("api", f"repos/{repo}", "--jq", ".default_branch").strip()
    return f"refs/heads/{branch}"


def list_caches(repo: str, ref: str) -> list[Cache]:
    """List every cache saved from one ref."""
    output = gh(
        "api",
        "--paginate",
        f"repos/{repo}/actions/caches?ref={ref}&per_page=100",
        "--jq",
        ".actions_caches[] | {id, key, created_at, size_in_bytes}",
    )
    return [Cache(**json.loads(line)) for line in output.splitlines() if line]


def delete_cache(repo: str, cache: Cache) -> bool:
    """Delete one cache, returning False if GitHub had already removed it."""
    try:
        gh("api", "-X", "DELETE", f"repos/{repo}/actions/caches/{cache.id}")
    except subprocess.CalledProcessError as error:
        if "404" in (error.stderr or "") or "Not Found" in (error.stderr or ""):
            return False
        raise
    return True


def megabytes(size: int) -> str:
    return f"{size / 1_000_000:,.0f} MB"


def write_summary(lines: list[str]) -> None:
    path = os.environ.get("GITHUB_STEP_SUMMARY")
    if path:
        with open(path, "a", encoding="utf-8") as summary:
            summary.write("\n".join(lines) + "\n")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--repo",
        default=os.environ.get("GITHUB_REPOSITORY", ""),
        help="owner/name (default: $GITHUB_REPOSITORY)",
    )
    parser.add_argument(
        "--ref", default="", help="ref to prune (default: the default branch)"
    )
    parser.add_argument(
        "--dry-run", action="store_true", help="list what would be deleted"
    )
    args = parser.parse_args(argv)
    if not args.repo:
        parser.error("--repo is required outside GitHub Actions")

    ref = args.ref or default_ref(args.repo)
    caches = list_caches(args.repo, ref)
    stale = superseded(caches)
    verb = "Would delete" if args.dry_run else "Deleted"

    freed = 0
    for cache in stale:
        if args.dry_run or delete_cache(args.repo, cache):
            freed += cache.size_in_bytes
            print(f"{verb} {cache.key} ({megabytes(cache.size_in_bytes)})")
        else:
            print(f"Already gone: {cache.key}")

    total = sum(c.size_in_bytes for c in caches)
    message = (
        f"{verb} {len(stale)} superseded Rust caches on {ref}, "
        f"{megabytes(freed)} of {megabytes(total)}."
    )
    print(message)
    write_summary(["### Rust cache pruning", "", message])
    return 0


if __name__ == "__main__":
    sys.exit(main())
