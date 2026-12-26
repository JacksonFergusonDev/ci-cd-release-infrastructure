# /// script
# requires-python = ">=3.13"
# ///

"""Version bumps, release notes, and atomic releases for Tauri + Cargo workspaces.

Subcommands:
- `release <version|major|minor|patch>`: verify a clean release branch synced with
  origin and non-empty `CHANGELOG.md` Unreleased notes, run any `--pre-flight`
  commands, bump manifests and `Cargo.lock`, date the changelog, commit, tag, and
  push branch and tag atomically (rolling back on error or Ctrl+C).
- `version`: verify every manifest declares the same version and print it.
- `bump <version|major|minor|patch>`: update manifests and date `CHANGELOG.md`.
- `check <tag>`: verify `<tag>` (`vX.Y.Z`) matches every manifest and has a
  `CHANGELOG.md` section, printing the normalized version.
- `notes <version>`: print the `CHANGELOG.md` section body for `<version>`
  (or `Unreleased`).
"""

from __future__ import annotations

import argparse
import datetime
import json
import re
import subprocess
import sys
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

SEMVER_RE = re.compile(
    r"^(?P<major>\d+)\.(?P<minor>\d+)\.(?P<patch>\d+)"
    r"(?:-(?P<pre>[0-9A-Za-z.-]+))?$"
)
# Matches the workspace or package version line at column 0 in Cargo.toml.
CARGO_VERSION_RE = re.compile(r'^version = "([^"]+)"$', re.MULTILINE)
JSON_VERSION_RE = re.compile(r'^(\s*"version"\s*:\s*)"[^"]+"', re.MULTILINE)
HEADING_RE = re.compile(r"^## (.+)$", re.MULTILINE)
UNRELEASED = "Unreleased"
LOCK_UPDATE: tuple[str, ...] = (
    "cargo",
    "update",
    "--workspace",
    "--offline",
    "--quiet",
)

DEFAULT_CARGO = "Cargo.toml"
DEFAULT_LOCK = "Cargo.lock"
DEFAULT_PACKAGE_JSON = "app/package.json"
DEFAULT_TAURI_CONF = "app/src-tauri/tauri.conf.json"
DEFAULT_CHANGELOG = "CHANGELOG.md"


class ReleaseError(ValueError):
    """A release cannot proceed, with a human-readable explanation."""


@dataclass(frozen=True)
class ReleasePaths:
    """Manifest and changelog locations relative to the repository root."""

    root: Path
    cargo_toml: Path
    cargo_lock: Path
    package_json: Path | None
    tauri_conf: Path | None
    changelog: Path

    @classmethod
    def from_args(
        cls,
        root: Path,
        *,
        cargo_toml: str = DEFAULT_CARGO,
        cargo_lock: str = DEFAULT_LOCK,
        package_json: str = DEFAULT_PACKAGE_JSON,
        tauri_conf: str = DEFAULT_TAURI_CONF,
        changelog: str = DEFAULT_CHANGELOG,
    ) -> ReleasePaths:
        return cls(
            root=root,
            cargo_toml=root / cargo_toml,
            cargo_lock=root / cargo_lock,
            package_json=(root / package_json) if package_json.strip() else None,
            tauri_conf=(root / tauri_conf) if tauri_conf.strip() else None,
            changelog=root / changelog,
        )

    def tracked_files(self) -> list[str]:
        candidates: list[Path] = [self.cargo_toml, self.cargo_lock]
        if self.package_json is not None:
            candidates.append(self.package_json)
        if self.tauri_conf is not None:
            candidates.append(self.tauri_conf)
        candidates.append(self.changelog)
        return [
            path.relative_to(self.root).as_posix()
            for path in candidates
            if path.exists()
        ]


def _read_json_version(path: Path) -> str:
    data = json.loads(path.read_text(encoding="utf-8"))
    version = data.get("version")
    if not isinstance(version, str) or not version:
        raise ReleaseError(f"{path.name} has no string top-level version")
    return version


def _infer_app_name(paths: ReleasePaths) -> str:
    if paths.tauri_conf is not None and paths.tauri_conf.is_file():
        data = json.loads(paths.tauri_conf.read_text(encoding="utf-8"))
        product_name = data.get("productName")
        if isinstance(product_name, str) and product_name.strip():
            return product_name.strip()
    return paths.root.resolve().name


def versions(paths: ReleasePaths) -> dict[str, str]:
    """Return the version declared by each configured manifest."""
    cargo_match = CARGO_VERSION_RE.search(paths.cargo_toml.read_text(encoding="utf-8"))
    if not cargo_match:
        raise ReleaseError(f"{paths.cargo_toml.name} has no version field")
    found: dict[str, str] = {paths.cargo_toml.name: cargo_match[1]}
    if paths.tauri_conf is not None:
        found[paths.tauri_conf.name] = _read_json_version(paths.tauri_conf)
    if paths.package_json is not None:
        found[paths.package_json.name] = _read_json_version(paths.package_json)
    return found


def current_version(paths: ReleasePaths) -> str:
    """Return the shared version declared by every manifest, failing on mismatch."""
    found = versions(paths)
    if len(set(found.values())) != 1:
        listed = ", ".join(f"{name} says {ver}" for name, ver in found.items())
        raise ReleaseError(f"The manifests disagree: {listed}")
    return next(iter(found.values()))


def resolve_version(spec: str, paths: ReleasePaths) -> str:
    """Resolve an explicit SemVer string or a bump part (`major`, `minor`, `patch`)."""
    if spec in {"major", "minor", "patch"}:
        curr = current_version(paths)
        match = SEMVER_RE.match(curr)
        if not match:
            raise ReleaseError(f"Current version '{curr}' is not valid SemVer")
        major = int(match["major"])
        minor = int(match["minor"])
        patch = int(match["patch"])
        # A prerelease precedes its release, so bumping to that release finalizes
        # it (2.0.0-rc.1 -> 2.0.0) rather than skipping it, as in release.py.
        if match["pre"] and (
            spec == "patch"
            or (spec == "minor" and patch == 0)
            or (spec == "major" and minor == 0 and patch == 0)
        ):
            return f"{major}.{minor}.{patch}"
        if spec == "major":
            return f"{major + 1}.0.0"
        if spec == "minor":
            return f"{major}.{minor + 1}.0"
        return f"{major}.{minor}.{patch + 1}"
    if not SEMVER_RE.match(spec):
        raise ReleaseError(f"{spec} isn't a version like 1.2.3 or major/minor/patch")
    return spec


def sections(text: str) -> dict[str, str]:
    """Map each `## ` heading's first token to its stripped body."""
    found: dict[str, str] = {}
    matches = list(HEADING_RE.finditer(text))
    for i, match in enumerate(matches):
        end = matches[i + 1].start() if i + 1 < len(matches) else len(text)
        found[match[1].split()[0]] = text[match.end() : end].strip()
    return found


def notes(version: str, paths: ReleasePaths) -> str | None:
    """Return the changelog body for `version` (without its heading), or None."""
    return sections(paths.changelog.read_text(encoding="utf-8")).get(version)


def check(tag: str, paths: ReleasePaths, *, require_notes: bool = True) -> str:
    """Verify `tag` matches every manifest and, unless told not to, has a changelog section.

    Repositories that generate notes from commits (git-cliff) pass
    `require_notes=False`, since their CHANGELOG.md has no section to look for.
    """
    version = tag.removeprefix("v")
    if not tag.startswith("v") or not SEMVER_RE.match(version):
        raise ReleaseError(f"{tag} isn't a release tag like v1.2.3")
    wrong = {name: ver for name, ver in versions(paths).items() if ver != version}
    if wrong:
        found = ", ".join(f"{name} says {ver}" for name, ver in wrong.items())
        raise ReleaseError(f"{tag} doesn't match the manifests: {found}")
    if require_notes and notes(version, paths) is None:
        raise ReleaseError(f"{paths.changelog.name} has no section for {version}")
    return version


def set_json_version(path: Path, version: str) -> None:
    """Update the first `"version": "..."` line in a JSON manifest in place."""
    text = path.read_text(encoding="utf-8")
    updated, count = JSON_VERSION_RE.subn(rf'\1"{version}"', text, count=1)
    if count != 1:
        raise ReleaseError(f"{path.name} has no top-level version")
    path.write_text(updated, encoding="utf-8")


def bump(
    version: str,
    paths: ReleasePaths,
    *,
    today: datetime.date | None = None,
) -> None:
    """Set `version` across all manifests and date CHANGELOG.md's Unreleased section."""
    if not SEMVER_RE.match(version):
        raise ReleaseError(f"{version} isn't a version like 1.2.3")
    text = paths.changelog.read_text(encoding="utf-8")
    found = sections(text)
    if version in found:
        raise ReleaseError(
            f"{paths.changelog.name} already has a section for {version}"
        )
    if not found.get(UNRELEASED):
        raise ReleaseError(f"{paths.changelog.name}'s Unreleased section is empty")
    date = (today or datetime.date.today()).isoformat()
    paths.changelog.write_text(
        text.replace(
            f"## {UNRELEASED}\n", f"## {UNRELEASED}\n\n## {version} ({date})\n", 1
        ),
        encoding="utf-8",
    )
    cargo_text = paths.cargo_toml.read_text(encoding="utf-8")
    updated_cargo, count = CARGO_VERSION_RE.subn(
        f'version = "{version}"', cargo_text, count=1
    )
    if count != 1:
        raise ReleaseError(f"{paths.cargo_toml.name} has no version field")
    paths.cargo_toml.write_text(updated_cargo, encoding="utf-8")
    if paths.tauri_conf is not None:
        set_json_version(paths.tauri_conf, version)
    if paths.package_json is not None:
        set_json_version(paths.package_json, version)


def git(root: Path, *args: str, check_exit: bool = True) -> str:
    """Run a git command inside `root` and return stripped stdout."""
    result = subprocess.run(
        ["git", *args], cwd=root, capture_output=True, text=True, check=False
    )
    if check_exit and result.returncode:
        detail = (result.stderr or result.stdout).strip()
        raise ReleaseError(f"git {' '.join(args)} failed: {detail}")
    return result.stdout.strip()


def preflight(version: str, paths: ReleasePaths, branch: str, remote: str) -> str:
    """Verify the repository is ready to release `version` without mutating state."""
    tag = f"v{version}"
    if not SEMVER_RE.match(version):
        raise ReleaseError(f"{version} isn't a version like 1.2.3")
    current_version(paths)
    found = sections(paths.changelog.read_text(encoding="utf-8"))
    if version in found:
        raise ReleaseError(
            f"{paths.changelog.name} already has a section for {version}"
        )
    if not found.get(UNRELEASED):
        raise ReleaseError(f"{paths.changelog.name}'s Unreleased section is empty")
    active_branch = git(paths.root, "rev-parse", "--abbrev-ref", "HEAD")
    if active_branch != branch:
        raise ReleaseError(f"Release from {branch}, not {active_branch}")
    dirty = git(paths.root, "status", "--porcelain")
    if dirty:
        raise ReleaseError(f"Commit or stash these changes first:\n{dirty}")
    git(paths.root, "fetch", "--quiet", remote, branch)
    head = git(paths.root, "rev-parse", "HEAD")
    upstream = git(paths.root, "rev-parse", f"{remote}/{branch}")
    if head != upstream:
        raise ReleaseError(
            f"{branch} ({head[:8]}) doesn't match {remote}/{branch} "
            f"({upstream[:8]}). Pull or push first."
        )
    if git(paths.root, "tag", "--list", tag):
        raise ReleaseError(f"Tag {tag} already exists here")
    if git(paths.root, "ls-remote", "--tags", remote, f"refs/tags/{tag}"):
        raise ReleaseError(f"Tag {tag} already exists on {remote}")
    return head


def say(message: str) -> None:
    print(message, flush=True)


def release(
    version_spec: str,
    paths: ReleasePaths,
    *,
    name: str | None = None,
    branch: str = "main",
    remote: str = "origin",
    pre_flight: Sequence[str] = (),
    push: bool = True,
    dry_run: bool = False,
    lock_update: Sequence[str] = LOCK_UPDATE,
) -> str:
    """Check, bump, commit, tag, and atomically push a release (with rollback)."""
    version = resolve_version(version_spec, paths)
    tag = f"v{version}"
    app_name = name or _infer_app_name(paths)
    say(f"Checking {app_name} can release {tag}")
    start = preflight(version, paths, branch, remote)
    for command in pre_flight:
        say(f"Running {command}")
        if subprocess.run(command, shell=True, cwd=paths.root, check=False).returncode:
            raise ReleaseError(f"{command} failed")
    # Those commands can take minutes. Anything they, or the user meanwhile,
    # changed would be missing from the release and lost in a rollback.
    if pre_flight:
        changes = git(paths.root, "status", "--porcelain")
        if changes or git(paths.root, "rev-parse", "HEAD") != start:
            raise ReleaseError(
                "The repository changed while the pre-flight commands ran. "
                f"Commit, stash, or undo the changes and release again:\n{changes}"
            )
    if dry_run:
        say(f"Ready to release {tag}. Nothing changed (--dry-run).")
        return version

    tagged = False
    try:
        say(f"Setting the version to {version}")
        bump(version, paths)
        if lock_update:
            subprocess.run(list(lock_update), cwd=paths.root, check=True)
        check(tag, paths)
        git(paths.root, "add", "--", *paths.tracked_files())
        git(paths.root, "commit", "--quiet", "-m", f"chore(release): {tag}")
        git(paths.root, "tag", "-a", tag, "-m", f"{app_name} {version}")
        tagged = True
        if push:
            say(f"Pushing {branch} and {tag} to {remote} together")
            git(
                paths.root,
                "push",
                "--atomic",
                remote,
                f"HEAD:refs/heads/{branch}",
                f"refs/tags/{tag}",
            )
    except (Exception, KeyboardInterrupt):
        print(f"Rolling back to {start[:8]}", file=sys.stderr)
        if tagged:
            git(paths.root, "tag", "-d", tag, check_exit=False)
        git(paths.root, "reset", "--hard", "--quiet", start, check_exit=False)
        raise

    if push:
        say(f"Released {tag}. The release workflow builds and publishes it.")
    else:
        say(
            f"Tagged {tag} without pushing. Push both: "
            f"git push --atomic {remote} HEAD:refs/heads/{branch} refs/tags/{tag}"
        )
    return version


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Manage versions, release notes, and atomic releases for Tauri + Cargo apps."
    )
    parser.add_argument(
        "--root",
        default=".",
        help="Repository root directory (default: current directory).",
    )
    parser.add_argument("--cargo-toml", default=DEFAULT_CARGO)
    parser.add_argument("--cargo-lock", default=DEFAULT_LOCK)
    parser.add_argument("--package-json", default=DEFAULT_PACKAGE_JSON)
    parser.add_argument("--tauri-conf", default=DEFAULT_TAURI_CONF)
    parser.add_argument("--changelog", default=DEFAULT_CHANGELOG)

    commands = parser.add_subparsers(dest="command", required=True)

    cut = commands.add_parser("release", help="check, bump, commit, tag, and push")
    cut.add_argument("version", help="SemVer version (e.g. 0.2.0) or major/minor/patch")
    cut.add_argument("--name", default=None, help="App display name for tag message")
    cut.add_argument("--branch", default="main")
    cut.add_argument("--remote", default="origin")
    cut.add_argument(
        "--pre-flight",
        action="append",
        default=[],
        metavar="COMMAND",
        help="Command that must pass before any file changes (repeatable)",
    )
    cut.add_argument("--no-push", action="store_true", help="Commit and tag only")
    cut.add_argument(
        "--dry-run", action="store_true", help="Run preflight checks without mutating"
    )

    commands.add_parser("version", help="print the manifests' shared version")

    bump_cmd = commands.add_parser("bump", help="bump manifests and date CHANGELOG.md")
    bump_cmd.add_argument("version", help="SemVer version or major/minor/patch")

    check_cmd = commands.add_parser("check", help="verify tag matches manifests")
    check_cmd.add_argument("tag")
    check_cmd.add_argument(
        "--skip-notes",
        action="store_true",
        help="Don't require a CHANGELOG.md section (notes come from elsewhere)",
    )

    notes_cmd = commands.add_parser("notes", help="print release notes from CHANGELOG")
    notes_cmd.add_argument("version")

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    paths = ReleasePaths.from_args(
        Path(args.root),
        cargo_toml=args.cargo_toml,
        cargo_lock=args.cargo_lock,
        package_json=args.package_json,
        tauri_conf=args.tauri_conf,
        changelog=args.changelog,
    )
    try:
        if args.command == "release":
            release(
                args.version,
                paths,
                name=args.name,
                branch=args.branch,
                remote=args.remote,
                pre_flight=args.pre_flight,
                push=not args.no_push,
                dry_run=args.dry_run,
            )
        elif args.command == "version":
            print(current_version(paths))
        elif args.command == "bump":
            bump(resolve_version(args.version, paths), paths)
        elif args.command == "check":
            print(check(args.tag, paths, require_notes=not args.skip_notes))
        else:
            key = args.version.removeprefix("v")
            text = notes(key, paths)
            if text is None:
                raise ReleaseError(
                    f"{paths.changelog.name} has no section for {args.version}"
                )
            print(text)
    except (OSError, ValueError, subprocess.CalledProcessError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("error: release interrupted", file=sys.stderr)
        return 130
    return 0


if __name__ == "__main__":
    sys.exit(main())
