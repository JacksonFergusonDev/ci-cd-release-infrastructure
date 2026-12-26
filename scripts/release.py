# /// script
# requires-python = ">=3.13"
# dependencies = [
#     "tomlkit>=0.15.1",
# ]
# ///

"""Standalone release orchestration script for uv-based Python and Cargo Rust projects.

Executes a two-phase release workflow:
1. Phase 1 (Pre-Flight): Read-only validations (clean working tree, branch guard,
   remote sync check, dry-run SemVer computation, local & remote tag collision checks).
2. Phase 2 (Transactional Execution): Atomically updates pyproject.toml or Cargo.toml,
   updates the corresponding lockfile (uv.lock or Cargo.lock), creates a release commit,
   creates an annotated tag, and atomically pushes the branch and that tag to remote,
   with automated rollback if any step fails or is interrupted.
"""

import argparse
import os
import re
import shutil
import subprocess
import sys
import tempfile
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal, TextIO

import tomlkit

SEMVER_RE = re.compile(
    r"^(?P<major>\d+)\.(?P<minor>\d+)\.(?P<patch>\d+)"
    r"(?:-(?P<pre>[0-9A-Za-z.-]+))?(?:\+[0-9A-Za-z.-]+)?$"
)


@dataclass(frozen=True)
class ProjectManifest:
    """Metadata describing the version manifest and lockfile for a repository."""

    kind: Literal["python", "cargo"]
    manifest_path: Path
    lock_path: Path
    lock_tool: str
    lock_cmd: tuple[str, ...]
    version_keys: tuple[str, ...]
    prefetch_cmd: tuple[str, ...] | None = None


def _read_nested_str(doc: Any, keys: tuple[str, ...]) -> str | None:
    """Return a string value at a nested TOML key path, or None if missing/non-string."""
    current: Any = doc
    for key in keys:
        if not isinstance(current, dict) or key not in current:
            return None
        current = current[key]
    return str(current) if isinstance(current, str) else None


def detect_project(root: Path = Path()) -> ProjectManifest:
    """Detect whether the working directory is a Python (uv) or Rust (Cargo) project.

    Supports pure Python (`pyproject.toml` with static `[project].version`),
    single-crate Rust (`Cargo.toml` with `[package].version`), Cargo workspaces
    (`Cargo.toml` with `[workspace.package].version`), and hybrid Rust/maturin
    projects that have both `Cargo.toml` and `pyproject.toml` with
    `dynamic = ["version"]`.
    """
    pyproject_path = root / "pyproject.toml"
    cargo_path = root / "Cargo.toml"

    if pyproject_path.exists():
        try:
            doc = tomlkit.parse(pyproject_path.read_text(encoding="utf-8"))
        except Exception:
            doc = None
        if doc is not None and _read_nested_str(doc, ("project", "version")):
            return ProjectManifest(
                kind="python",
                manifest_path=Path("pyproject.toml"),
                lock_path=Path("uv.lock"),
                lock_tool="uv",
                lock_cmd=("uv", "lock"),
                version_keys=("project", "version"),
            )

    if cargo_path.exists():
        version_keys: tuple[str, ...] = ("package", "version")
        try:
            cargo_doc = tomlkit.parse(cargo_path.read_text(encoding="utf-8"))
        except Exception:
            cargo_doc = None
        if (
            cargo_doc is not None
            and _read_nested_str(cargo_doc, ("package", "version")) is None
            and _read_nested_str(cargo_doc, ("workspace", "package", "version"))
            is not None
        ):
            version_keys = ("workspace", "package", "version")
        return ProjectManifest(
            kind="cargo",
            manifest_path=Path("Cargo.toml"),
            lock_path=Path("Cargo.lock"),
            lock_tool="cargo",
            lock_cmd=("cargo", "update", "--workspace", "--offline", "--quiet"),
            version_keys=version_keys,
            prefetch_cmd=("cargo", "fetch", "--locked", "--quiet"),
        )

    if pyproject_path.exists():
        return ProjectManifest(
            kind="python",
            manifest_path=Path("pyproject.toml"),
            lock_path=Path("uv.lock"),
            lock_tool="uv",
            lock_cmd=("uv", "lock"),
            version_keys=("project", "version"),
        )

    raise FileNotFoundError(
        "Neither pyproject.toml nor Cargo.toml found in working directory."
    )


def _get_version(doc: Any, keys: tuple[str, ...]) -> str:
    """Read a required string version at the given TOML key path."""
    value = _read_nested_str(doc, keys)
    if value is None:
        dotted = ".".join(keys)
        raise KeyError(f"Missing string version at '{dotted}'.")
    return value


def _set_version(doc: Any, keys: tuple[str, ...], version: str) -> None:
    """Update a version field in-place inside a tomlkit document."""
    current: Any = doc
    for key in keys[:-1]:
        current = current[key]
    current[keys[-1]] = version


_OUTPUT_COLORS = {
    "phase": "1;36",
    "info": "36",
    "success": "32",
    "warning": "33",
    "error": "31",
}


def _styled(text: str, code: str, stream: TextIO) -> str:
    """Apply ANSI color only to a capable terminal, respecting NO_COLOR."""
    if (
        not stream.isatty()
        or "NO_COLOR" in os.environ
        or os.environ.get("TERM") == "dumb"
    ):
        return text
    return f"\033[{code}m{text}\033[0m"


def _output(
    message: str,
    *,
    prefix: str = "info",
    stderr: bool = False,
    blank: bool = False,
) -> None:
    """Print a consistent status prefix, with color based on its destination."""
    stream = sys.stderr if stderr else sys.stdout
    label = f"[{prefix}]"
    label = _styled(f"{label:<9}", _OUTPUT_COLORS.get(prefix, "36"), stream)
    message = message.replace("\n", "\n          ")
    print(f"{'\n' if blank else ''}{label} {message}", file=stream, flush=True)


def get_clean_env() -> dict[str, str]:
    """Return an environment stripped of uv's internal script virtualenv variables."""
    env = os.environ.copy()
    env.pop("VIRTUAL_ENV", None)
    env.pop("PYTHONHOME", None)
    return env


def run_cmd(
    cmd: list[str],
    *,
    capture: bool = True,
    check: bool = True,
    env: dict[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    """Execute a system command and return the completed process."""
    if env is None:
        env = get_clean_env()
    try:
        return subprocess.run(
            cmd,
            capture_output=capture,
            text=True,
            check=check,
            env=env,
        )
    except subprocess.CalledProcessError as e:
        if capture:
            if e.stdout:
                sys.stdout.write(e.stdout)
            if e.stderr:
                sys.stderr.write(e.stderr)
        raise


def atomic_write_text(path: Path, content: str, encoding: str = "utf-8") -> None:
    """Atomically writes text content to a file via a temporary file swap."""
    file_descriptor, temp_name = tempfile.mkstemp(
        dir=path.parent, prefix=f".{path.name}.", suffix=".tmp"
    )
    temp_path = Path(temp_name)

    try:
        with os.fdopen(file_descriptor, "w", encoding=encoding) as temp_file:
            temp_file.write(content)
            temp_file.flush()
            os.fsync(temp_file.fileno())
        # mkstemp creates 0600 files; keep the permissions of the one it replaces.
        if path.exists():
            shutil.copymode(path, temp_path)
        os.replace(temp_path, path)
    except Exception:
        with suppress(OSError):
            temp_path.unlink()
        raise


def compute_bumped_version(current_version: str, part: str) -> str:
    """Computes the incremented semantic version."""
    match = SEMVER_RE.match(str(current_version))
    if not match:
        raise ValueError(f"Current version '{current_version}' is not valid SemVer.")

    major = int(match["major"])
    minor = int(match["minor"])
    patch = int(match["patch"])

    # A prerelease precedes its release, so bumping to that release finalizes it
    # (1.0.0-rc.1 -> 1.0.0) rather than skipping it (SemVer / npm semantics).
    if match["pre"]:
        if part == "patch":
            return f"{major}.{minor}.{patch}"
        if part == "minor" and patch == 0:
            return f"{major}.{minor}.0"
        if part == "major" and minor == 0 and patch == 0:
            return f"{major}.0.0"

    if part == "major":
        return f"{major + 1}.0.0"
    if part == "minor":
        return f"{major}.{minor + 1}.0"
    if part == "patch":
        return f"{major}.{minor}.{patch + 1}"

    raise ValueError(f"Invalid version part: '{part}'. Choose major, minor, or patch.")


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    """Parse release command-line arguments."""
    parser = argparse.ArgumentParser(
        description="Safely cuts an atomic release for uv Python or Cargo Rust projects."
    )
    parser.add_argument(
        "part", choices=["major", "minor", "patch"], help="The version part to bump"
    )
    parser.add_argument(
        "--branch",
        default="main",
        help="The expected release branch (default: main).",
    )
    parser.add_argument(
        "--remote",
        default="origin",
        help="The git remote name (default: origin).",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Validate pre-flight checks and preview the candidate version without making changes.",
    )
    parser.add_argument(
        "--no-push",
        action="store_true",
        help="Commit and tag locally without pushing to remote.",
    )
    parser.add_argument(
        "--pre-flight",
        action="append",
        default=[],
        dest="pre_flight_cmds",
        help="Optional shell command to execute during pre-flight checks (can be specified multiple times).",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> None:
    """Main release orchestration routine."""
    args = parse_args(argv)

    # --------------------------------------------------
    # Phase 1: Pre-Flight Checks (Strictly Read-Only)
    # --------------------------------------------------
    _output("Pre-flight checks", prefix="phase", blank=True)
    _output(f"Branch: {args.branch} | Remote: {args.remote}")
    try:
        manifest = detect_project()
    except FileNotFoundError as e:
        _output(str(e), prefix="error", stderr=True)
        sys.exit(1)

    needs_prefetch = manifest.prefetch_cmd is not None and manifest.lock_path.exists()
    total_steps = 7 if needs_prefetch else 6

    _output("Checking tool prerequisites", prefix=f"1/{total_steps}")
    for tool in ("git", manifest.lock_tool):
        if not shutil.which(tool):
            _output(
                f"Required tool '{tool}' not found in PATH.",
                prefix="error",
                stderr=True,
            )
            sys.exit(1)

    _output("Verifying release branch", prefix=f"2/{total_steps}")
    try:
        branch_res = run_cmd(["git", "rev-parse", "--abbrev-ref", "HEAD"])
        current_branch = branch_res.stdout.strip()
    except subprocess.CalledProcessError:
        _output("Failed to determine current git branch.", prefix="error", stderr=True)
        sys.exit(1)

    if current_branch != args.branch:
        _output(
            f"Releases must be cut from '{args.branch}' branch (currently on '{current_branch}').",
            prefix="error",
            stderr=True,
        )
        sys.exit(1)

    _output("Checking for uncommitted or untracked changes", prefix=f"3/{total_steps}")
    status_res = run_cmd(["git", "status", "--porcelain"])
    if status_res.stdout.strip():
        _output(
            "Working directory is dirty. Please commit, stash, or clean all changes first:",
            prefix="error",
            stderr=True,
        )
        sys.stderr.write(status_res.stdout)
        sys.exit(1)

    _output("Checking synchronization with remote", prefix=f"4/{total_steps}")
    try:
        run_cmd(["git", "fetch", args.remote, args.branch, "--tags", "--quiet"])
        local_hash = run_cmd(["git", "rev-parse", "HEAD"]).stdout.strip()
        remote_hash = run_cmd(
            ["git", "rev-parse", f"{args.remote}/{args.branch}"]
        ).stdout.strip()
    except subprocess.CalledProcessError as e:
        _output(
            f"Failed to check remote synchronization with '{args.remote}/{args.branch}': {e}",
            prefix="error",
            stderr=True,
        )
        sys.exit(1)

    if local_hash != remote_hash:
        _output(
            f"Local branch '{args.branch}' ({local_hash[:8]}) does not match "
            f"'{args.remote}/{args.branch}' ({remote_hash[:8]}).\n"
            "Please pull or push changes before releasing.",
            prefix="error",
            stderr=True,
        )
        sys.exit(1)

    _output(f"Validating {manifest.manifest_path} & SemVer", prefix=f"5/{total_steps}")
    manifest_path = manifest.manifest_path
    try:
        raw_text = manifest_path.read_text(encoding="utf-8")
        doc = tomlkit.parse(raw_text)
        current_version = _get_version(doc, manifest.version_keys)
        new_version = compute_bumped_version(current_version, args.part)
    except Exception as e:
        _output(
            f"Failed to read or calculate version from {manifest_path}: {e}",
            prefix="error",
            stderr=True,
        )
        sys.exit(1)

    new_tag = f"v{new_version}"
    _output(f"Current version: {current_version}")
    _output(f"Candidate release version: {new_version} (tag: {new_tag})")

    _output("Checking for tag collisions", prefix=f"6/{total_steps}")
    local_tag_check = run_cmd(["git", "tag", "-l", new_tag]).stdout.strip()
    if local_tag_check:
        _output(f"Tag '{new_tag}' already exists locally.", prefix="error", stderr=True)
        sys.exit(1)

    remote_tag_check = run_cmd(
        ["git", "ls-remote", "--tags", args.remote, new_tag]
    ).stdout.strip()
    if remote_tag_check:
        _output(
            f"Tag '{new_tag}' already exists on remote '{args.remote}'.",
            prefix="error",
            stderr=True,
        )
        sys.exit(1)

    if needs_prefetch and manifest.prefetch_cmd is not None:
        prefetch_cmd_str = " ".join(manifest.prefetch_cmd)
        _output(
            f"Verifying lockfile & fetching dependencies via {prefetch_cmd_str}",
            prefix=f"7/{total_steps}",
        )
        try:
            run_cmd(list(manifest.prefetch_cmd), capture=False)
        except subprocess.CalledProcessError as e:
            _output(
                f"Failed to fetch locked dependencies via '{prefetch_cmd_str}': {e}",
                prefix="error",
                stderr=True,
            )
            sys.exit(1)

    # Run optional custom pre-flight commands
    for cmd in args.pre_flight_cmds:
        _output(f"Running pre-flight command: {cmd}")
        try:
            subprocess.run(cmd, shell=True, check=True, env=get_clean_env())
        except subprocess.CalledProcessError as e:
            _output(
                f"Pre-flight command '{cmd}' failed with code {e.returncode}.",
                prefix="error",
                stderr=True,
            )
            sys.exit(1)

    # Those commands can take minutes. Anything they, or the user meanwhile,
    # changed would be missing from the release and lost in a rollback.
    if args.pre_flight_cmds:
        changes = run_cmd(["git", "status", "--porcelain"]).stdout
        if (
            changes.strip()
            or run_cmd(["git", "rev-parse", "HEAD"]).stdout.strip() != local_hash
        ):
            _output(
                "The repository changed while the pre-flight commands ran. "
                "Commit, stash, or undo the changes and release again:",
                prefix="error",
                stderr=True,
            )
            sys.stderr.write(changes)
            sys.exit(1)

    if args.dry_run:
        _output(
            f"Pre-flight checks passed successfully. Candidate version is {new_version} (dry-run).",
            prefix="success",
            blank=True,
        )
        return

    # --------------------------------------------------
    # Phase 2: Transactional Execution & Rollback Guard
    # --------------------------------------------------
    _output("Pre-flight checks passed successfully.", prefix="success")
    _output(f"Executing release {new_tag}", prefix="phase", blank=True)
    _output(f"Version: {current_version} -> {new_version}")
    initial_rev = local_hash

    # Snapshot what Phase 2 may touch so rollback restores it exactly, including
    # a lockfile that is new or gitignored (git alone can't restore those).
    lock_path = manifest.lock_path
    snapshots = {
        path: path.read_bytes() if path.exists() else None
        for path in (manifest_path, lock_path)
    }
    lock_ignored = run_cmd(["git", "check-ignore", "-q", lock_path.name], check=False)

    tag_created = False
    files_mutated = False

    def rollback() -> None:
        _output(
            "Release failed mid-flight! Rolling back local mutations...",
            prefix="warning",
            stderr=True,
            blank=True,
        )
        failures: list[str] = []
        if (
            tag_created
            and run_cmd(["git", "tag", "-d", new_tag], check=False).returncode
        ):
            failures.append(f"delete tag {new_tag}")
        # The tree was verified clean, so a hard reset discards only release changes
        # and also undoes the release commit if one was created.
        if (
            files_mutated
            and run_cmd(
                ["git", "reset", "--hard", "--quiet", initial_rev], check=False
            ).returncode
        ):
            failures.append(f"reset to {initial_rev[:8]}")
        if files_mutated:
            for path, content in snapshots.items():
                try:
                    if content is None:
                        path.unlink(missing_ok=True)
                    else:
                        path.write_bytes(content)
                except OSError as e:
                    failures.append(f"restore {path} ({e})")

        if failures:
            _output(
                "Rollback incomplete. Could not: "
                + "; ".join(failures)
                + f".\nRestore manually to {initial_rev[:8]} before retrying.",
                prefix="error",
                stderr=True,
            )
        else:
            _output(
                f"Rollback complete. Repository cleanly restored to {initial_rev[:8]}.",
                prefix="success",
                stderr=True,
            )

    try:
        # 1. Mutate manifest
        _output(f"Updating {manifest_path} to version {new_version}", prefix="1/5")
        _set_version(doc, manifest.version_keys, new_version)
        files_mutated = True
        atomic_write_text(manifest_path, tomlkit.dumps(doc))

        # 2. Synchronize lockfile
        lock_cmd_str = " ".join(manifest.lock_cmd)
        _output(f"Updating lockfile via {lock_cmd_str}", prefix="2/5")
        run_cmd(list(manifest.lock_cmd), capture=False)

        # 3. Stage and commit
        _output(f"Creating release commit for {new_version}", prefix="3/5")
        release_files = [manifest_path.name]
        if lock_path.exists() and lock_ignored.returncode != 0:
            release_files.append(lock_path.name)
        run_cmd(["git", "add", *release_files])
        run_cmd(["git", "commit", "-m", f"chore: bump version to {new_version}"])

        # 4. Create annotated tag
        _output(f"Creating annotated tag {new_tag}", prefix="4/5")
        run_cmd(["git", "tag", "-a", new_tag, "-m", f"Bump version to {new_tag}"])
        tag_created = True

        # 5. Push atomically to remote
        if not args.no_push:
            _output(
                f"Atomically pushing {args.branch} and {new_tag} to {args.remote}",
                prefix="5/5",
            )
            # Push only the release branch and the new tag, never other local tags.
            run_cmd(
                [
                    "git",
                    "push",
                    "--atomic",
                    args.remote,
                    f"HEAD:refs/heads/{args.branch}",
                    f"refs/tags/{new_tag}",
                ],
                capture=False,
            )
        else:
            _output(
                f"Skipping push (--no-push). Local tag {new_tag} created.",
                prefix="5/5",
            )

        if args.no_push:
            _output(
                f"Release {new_tag} created locally; push skipped.",
                prefix="success",
                blank=True,
            )
        else:
            _output(f"Successfully released {new_tag}!", prefix="success", blank=True)

    except (KeyboardInterrupt, Exception) as e:
        rollback()
        if isinstance(e, KeyboardInterrupt):
            _output("Release aborted by user.", prefix="error", stderr=True)
            sys.exit(130)
        _output(f"Release failed: {e}", prefix="error", stderr=True)
        sys.exit(1)


if __name__ == "__main__":
    main()
