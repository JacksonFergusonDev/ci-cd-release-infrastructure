#!/usr/bin/env python3
"""Give each Git worktree its own Cargo build folder, quickly and for little disk.

    worktree_target.py            # fill this checkout's target/, free disk space
    worktree_target.py --all      # the same, filling every worktree's target/
    worktree_target.py --status   # list the build folders' sizes and last use

A checkout with no target/, or one with few crates in it, gets the compiled
third-party crates of the most complete build folder in this clone, as APFS
clones: they share disk blocks with the original until one side changes, and
take about a second. Workspace crates are never copied, so Cargo always
compiles them from the worktree's own files.

The crates of one build folder are also cloned into a seed in
.git/worktree-seed/, so there is still something to copy after `cargo clean`
or once idle folders are gone.

Worktrees must not share one target/. Cargo gives a workspace crate the same
name in every worktree and only compares file times, so it can run, test, and
lint code that another worktree compiled.

A build folder in a supported agent worktree directory that has been idle for
IDLE_HOURS is removed, or for LOW_DISK_IDLE_HOURS when the disk is nearly full.
The next session there fills it again. The main checkout's target/ is never
removed.

Cargo never deletes old builds, so when workspace builds and incremental data
in any build folder pass BUILD_LIMIT_BYTES, the ones built longest ago are
removed. Third-party crates are kept.

Worktrees belong in the supported agent folders, where they are cleaned up.
Creating one anywhere else makes `git worktree add` report an error; set
WORKTREE_TARGET_ANY_LOCATION=1 to create it anyway.

Extra target folders (such as Android builds under target/android/) can be
managed with their own seed by passing:

    --extra-target target/android:debug,aarch64-linux-android/debug

The Claude Code SessionStart hook, the post-checkout and pre-push Git hooks,
and build recipes run this. It sticks to what the Command Line Tools' Python
3.9 supports. Where files can't be cloned (Linux, Windows, or another volume),
a worktree starts with an empty target/.
"""

from __future__ import annotations

import argparse
import contextlib
import ctypes
import os
import re
import shutil
import subprocess
import sys
import time
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Any

fcntl: Any
if sys.platform != "win32":
    import fcntl
else:  # pragma: no cover - Windows lacks POSIX flock
    fcntl = None

IDLE_HOURS = 12.0
LOW_DISK_IDLE_HOURS = 2.0
LOW_DISK_BYTES = 20 * 1024**3
# How much a build folder may hold of what can be pruned, and on a nearly full
# disk. Pruning goes down to two thirds of it, and spares recent builds.
BUILD_LIMIT_BYTES = 15 * 1024**3
LOW_DISK_BUILD_LIMIT_BYTES = 6 * 1024**3
PRUNE_MIN_AGE_HOURS = 1.0
SEED_FOLDER = "worktree-seed"
# Where agents put worktrees, inside the main checkout.
AGENT_FOLDERS = (".claude", ".codex", ".antigravity")
PROFILES = ("debug", "release")
# Inside the main checkout's target/, so it is on the same volume, ignored by
# Git, and removed by `cargo clean`.
WORK_FOLDER = "worktree-targets"

CACHEDIR_TAG = """Signature: 8a477f597d28d172789f06886806bc55
# This file is a cache directory tag created by worktree_target.py.
# For information about cache directory tags see https://bford.info/cachedir/
"""

# Older setups pointed every worktree at one target/ from .claude/.cargo/config.toml.
# Replacing it with a comment keeps old branches from recreating the setting.
RETIRED_CONFIG = """# Not used any more: each worktree has its own target/.
# Managed by worktree-target from ci-cd-release-infrastructure.
"""


@dataclass(frozen=True)
class ExtraTarget:
    """An extra build folder inside target/ with its own seed and profiles."""

    folder: Path
    profiles: tuple[str, ...]
    seed_name: str


def parse_extra_target(spec: str) -> ExtraTarget:
    """Parse `FOLDER:PROFILE1,PROFILE2` into an ExtraTarget."""
    if ":" not in spec:
        raise argparse.ArgumentTypeError(
            f"expected FOLDER:PROFILE[,PROFILE...] (got {spec!r})"
        )
    folder_text, profiles_text = spec.split(":", 1)
    folder = Path(folder_text)
    profiles = tuple(p.strip() for p in profiles_text.split(",") if p.strip())
    if not folder_text or not profiles:
        raise argparse.ArgumentTypeError(
            f"expected FOLDER:PROFILE[,PROFILE...] (got {spec!r})"
        )
    return ExtraTarget(
        folder=folder,
        profiles=profiles,
        seed_name=f"{SEED_FOLDER}-{folder.name}",
    )


def third_party(cargo_lock: str) -> set[str]:
    """The packages in a Cargo.lock that come from a registry or Git.

    A package from this repository has no `source`.
    """
    remote: set[str] = set()
    local: set[str] = set()
    for block in cargo_lock.split("[[package]]")[1:]:
        name = re.search(r'^name = "([^"]+)"', block, re.MULTILINE)
        if name:
            has_source = re.search(r'^source = "', block, re.MULTILINE)
            (remote if has_source else local).add(name.group(1))
    return remote - local


def packages(
    target: Path, allowed: set[str], profiles: tuple[str, ...] = PROFILES
) -> list[tuple[Path, int]]:
    """Each allowed package's folder, relative to `target`, and its unit count.

    Cargo keeps a package's compiled units in <profile>/build/<package>/<hash>/.
    Anything laid out another way isn't recognized, and so isn't copied.
    """
    found = []
    for profile in profiles:
        with contextlib.suppress(OSError):
            for entry in os.scandir(target / profile / "build"):
                if entry.name in allowed and entry.is_dir(follow_symlinks=False):
                    units = len(os.listdir(entry.path))
                    found.append((Path(profile, "build", entry.name), units))
    return found


@contextlib.contextmanager
def unused(target: Path) -> Iterator[bool]:
    """Holds Cargo's own locks on `target`, or yields False if it's building."""
    if fcntl is None:  # pragma: no cover - Windows lacks POSIX flock
        yield False
        return
    files = []
    try:
        # The second pattern is for --target builds, such as Android's.
        # The third is for nested target folders such as target/android/.
        locks = [
            lock
            for depth in ("*", "*/*", "*/*/*")
            for lock in target.glob(f"{depth}/.cargo*lock")
        ]
        for path in sorted(locks):
            try:
                file = path.open()
                files.append(file)
                fcntl.flock(file, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError:
                yield False
                return
        yield True
    finally:
        for file in files:
            file.close()


def clone(source: Path, destination: Path) -> None:
    """Clones a folder with one APFS call, keeping its file times."""
    libc = ctypes.CDLL(None, use_errno=True)
    if libc.clonefile(os.fsencode(source), os.fsencode(destination), 0) != 0:
        code = ctypes.get_errno()
        raise OSError(code, os.strerror(code), str(source))


def drop_unfinished(copy: Path, started: float) -> None:
    """Removes units that a build was writing while they were copied.

    Cargo empties a unit's fingerprint when it starts compiling it and writes
    it again at the end, so a unit whose fingerprint is older than the copy was
    complete, or Cargo will see that it wasn't and compile it.
    """
    for unit in [*copy.glob("*/build/*/*"), *copy.glob("*/*/build/*/*")]:
        try:
            times = [f.stat().st_mtime for f in (unit / "fingerprint").iterdir()]
        except OSError:
            times = []
        # A second covers file systems and clocks that round.
        if not times or max(times) >= started - 1:
            shutil.rmtree(unit)


def units_of(
    target: Path, allowed: set[str], profiles: tuple[str, ...] = PROFILES
) -> list[Path]:
    """The allowed packages' units in `target`, relative to it."""
    units = []
    for package, _ in packages(target, allowed, profiles):
        # Another session can remove the folder while we look.
        with contextlib.suppress(OSError):
            units += [package / name for name in os.listdir(target / package)]
    return units


def profile_of(unit: Path) -> str:
    """The profile folder of <profile>/build/<package>/<hash>."""
    return unit.parents[2].as_posix()


def lock_of(folder: Path) -> Path | None:
    """The Cargo.lock of the checkout that a build folder is in."""
    for parent in folder.parents:
        if (parent / "Cargo.lock").is_file():
            return parent / "Cargo.lock"
    return None


def most_complete(
    candidates: list[Path],
    profiles: tuple[str, ...],
    allowed: set[str] | None = None,
    *,
    require_last_profile: bool = False,
) -> tuple[Path | None, list[Path]]:
    """The candidate with the most third-party units, and those units.

    With `allowed` unset, each candidate's own Cargo.lock says what those are.
    A --target build needs its host and target units from the same folder, so
    when `require_last_profile` is True a folder without units for the last of
    `profiles` doesn't count.
    """
    best: Path | None = None
    units: list[Path] = []
    for candidate in candidates:
        if candidate.is_symlink():
            continue
        names = allowed
        if names is None:
            cargo_lock = lock_of(candidate)
            if cargo_lock is None:
                continue
            names = third_party(cargo_lock.read_text())
        found = units_of(candidate, names, profiles)
        if require_last_profile and not any(
            profile_of(u) == profiles[-1] for u in found
        ):
            continue
        if len(found) > len(units):
            best, units = candidate, found
    return best, units


def clone_units(source: Path, units: list[Path], partial: Path) -> None:
    """Clones `units` from `source` into `partial`, keeping only finished ones.

    Units must come from a single build folder. Two builds of a crate can have
    the same name and different contents, and Cargo can't link a mix of them.
    """
    started = time.time()

    def copy(unit: Path) -> None:
        # A unit can vanish while we look, to a `cargo clean` for example.
        with contextlib.suppress(FileNotFoundError):
            clone(source / unit, partial / unit)

    for parent in {unit.parent for unit in units}:
        (partial / parent).mkdir(parents=True, exist_ok=True)
    with ThreadPoolExecutor(4) as pool:
        list(pool.map(copy, units))
    drop_unfinished(partial, started)


def fill(
    worktree: Path,
    sources: list[Path],
    work: Path,
    folder: Path = Path("target"),
    profiles: tuple[str, ...] = PROFILES,
    *,
    coupled_profiles: bool = False,
) -> Path | None:
    """Gives `worktree`'s `folder` the most complete of `sources`' crates.

    A profile that already has at least half as many is left alone. One with
    fewer is replaced, not added to, unless Cargo is building there. When
    `coupled_profiles` is True (for cross-target builds), all profiles are
    replaced together and the last profile must be present. Returns the folder
    it copied from, or None if nothing was copied.
    """
    destination = worktree / folder
    cargo_lock = worktree / "Cargo.lock"
    if sys.platform != "darwin" or destination.is_symlink():
        return None
    if not cargo_lock.is_file():
        return None
    allowed = third_party(cargo_lock.read_text())
    others = [source for source in sources if source != destination]
    source, theirs = most_complete(
        others, profiles, allowed, require_last_profile=coupled_profiles
    )
    if source is None:
        return None

    mine = units_of(destination, allowed, profiles)
    cold = [
        profile
        for profile in profiles
        if sum(profile_of(u) == profile for u in mine) * 2
        < sum(profile_of(u) == profile for u in theirs)
    ]
    if cold and coupled_profiles:
        cold = [p for p in profiles if any(profile_of(u) == p for u in theirs)]
    wanted = [unit for unit in theirs if profile_of(unit) in cold]
    if not wanted:
        return None

    work.mkdir(parents=True, exist_ok=True)
    partial = work / f"{worktree.name}-{folder.name}-{os.getpid()}.partial"
    try:
        clone_units(source, wanted, partial)
        (partial / "CACHEDIR.TAG").write_text(CACHEDIR_TAG)
        if not os.path.lexists(destination):
            destination.parent.mkdir(exist_ok=True)
            # Cargo may create it meanwhile; then this fails and that one
            # stays.
            partial.rename(destination)
            return source
        with unused(destination) as free:
            if not free:
                return None
            for profile in cold:
                if (destination / profile).exists():
                    name = f"{Path(profile).name}-{time.time_ns()}.removed"
                    (destination / profile).rename(work / name)
                (destination / profile).parent.mkdir(parents=True, exist_ok=True)
                (partial / profile).rename(destination / profile)
    except OSError as error:
        print(f"Couldn't copy {source}: {error}", file=sys.stderr)
        return None
    finally:
        shutil.rmtree(partial, ignore_errors=True)
    return source


def files_in(folder: Path, seen: set[int]) -> Iterator[tuple[str, os.stat_result]]:
    """Each of `folder`'s files that isn't in `seen`, and adds it.

    Cargo hard-links object files between incremental/ and build/, so `seen`
    carries the files already counted from one folder to the next.
    """
    pending = [os.fspath(folder)]
    while pending:
        with contextlib.suppress(OSError), os.scandir(pending.pop()) as entries:
            for entry in entries:
                if entry.is_dir(follow_symlinks=False):
                    pending.append(entry.path)
                    continue
                info = entry.stat(follow_symlinks=False)
                if info.st_ino not in seen:
                    seen.add(info.st_ino)
                    yield entry.path, info


def disk_bytes(folder: Path, seen: set[int]) -> int:
    """The disk space of `folder`'s files, counting each file once."""
    return sum(info.st_blocks * 512 for _, info in files_in(folder, seen))


class AttributeList(ctypes.Structure):
    """getattrlist(2)'s `struct attrlist`."""

    _fields_ = [
        ("bitmapcount", ctypes.c_ushort),
        ("reserved", ctypes.c_ushort),
        ("commonattr", ctypes.c_uint32),
        ("volattr", ctypes.c_uint32),
        ("dirattr", ctypes.c_uint32),
        ("fileattr", ctypes.c_uint32),
        ("forkattr", ctypes.c_uint32),
    ]


def unshared_bytes(folder: Path) -> int | None:
    """The disk space of `folder`'s files that no clone shares, from APFS.

    None where that can't be asked. Deleting the folder frees at least this.
    """
    if sys.platform != "darwin":
        return None
    libc = ctypes.CDLL(None, use_errno=True)
    # Five attribute groups, of which only ATTR_CMNEXT_PRIVATESIZE.
    wanted = AttributeList(5, 0, 0, 0, 0, 0, 0x8)
    reply = ctypes.create_string_buffer(12)  # a u32 length, then an i64
    total = 0
    for path, _ in files_in(folder, set()):
        # FSOPT_NOFOLLOW and FSOPT_ATTR_CMN_EXTENDED.
        failed = libc.getattrlist(
            os.fsencode(path), ctypes.byref(wanted), reply, len(reply), 0x21
        )
        if not failed:
            total += int.from_bytes(reply.raw[4:12], sys.byteorder)
    return total


def describe_size(folder: Path) -> str:
    size = f"{disk_bytes(folder, set()) / 1024**3:.1f} GB"
    unshared = unshared_bytes(folder)
    if unshared is None:
        return size
    return f"{size}, {unshared / 1024**3:.1f} GB not shared"


def print_status(main: Path, seeds: list[Path], now: float) -> None:
    for target in [main / "target", *worktree_targets(main)]:
        if target.is_dir():
            name = "main checkout" if target.parent == main else target.parent.name
            idle = (now - last_used(target)) / 3600
            print(f"{name}: {describe_size(target)}, last used {idle:.1f} h ago")
    for seed in seeds:
        if seed.is_dir():
            print(f"{seed.name}: {describe_size(seed)}")


def built_at(folder: Path) -> float:
    """When a unit or an incremental folder was last compiled.

    A unit's fingerprint files keep their times when cloned; folders don't.
    """
    for places in (folder.glob("fingerprint/*"), [folder]):
        times = []
        for place in places:
            with contextlib.suppress(OSError):
                times.append(place.stat().st_mtime)
        if times:
            return max(times)
    return 0.0


def prunable(target: Path, third: set[str]) -> list[Path]:
    """Builds of anything that isn't a third-party crate, and incremental data."""
    found: list[Path] = []
    # A --target build has one more folder level than a native one.
    for depth in ("*", "*/*", "*/*/*"):
        found += target.glob(f"{depth}/incremental/*")
        found += [
            unit
            for unit in target.glob(f"{depth}/build/*/*")
            if unit.parent.name not in third
        ]
    return found


def prune(target: Path, limit: int, now: float, work: Path) -> int:
    """Moves a build folder's oldest builds into `work` once they pass `limit`.

    Returns the bytes moved. Does nothing while Cargo is building there.
    """
    cargo_lock = target.parent / "Cargo.lock"
    if target.is_symlink() or not target.is_dir() or not cargo_lock.is_file():
        return 0
    with unused(target) as free:
        if not free:
            return 0
        seen: set[int] = set()
        newest_first = sorted(
            (
                (built_at(path), path)
                for path in prunable(target, third_party(cargo_lock.read_text()))
            ),
            reverse=True,
        )
        sized = [(when, path, disk_bytes(path, seen)) for when, path in newest_first]
        if sum(size for _, _, size in sized) <= limit:
            return 0
        kept = moved = 0
        for when, path, size in sized:
            recent = now - when < PRUNE_MIN_AGE_HOURS * 3600
            if recent or kept + size <= limit * 2 // 3:
                kept += size
                continue
            work.mkdir(parents=True, exist_ok=True)
            with contextlib.suppress(OSError):
                path.rename(work / f"{path.name}-{time.time_ns()}.removed")
                moved += size
    return moved


def update_seed(
    seed: Path,
    sources: list[Path],
    toolchain: str,
    work: Path,
    profiles: tuple[str, ...] = PROFILES,
    *,
    coupled_profiles: bool = False,
) -> None:
    """Keeps `seed` a copy of one build folder's third-party crates.

    It is replaced by the most complete folder when that one was built more
    recently and has at least half as many crates.
    """
    if sys.platform != "darwin":
        return
    best, units = most_complete(
        sources, profiles, require_last_profile=coupled_profiles
    )

    # A new compiler can't use any of it. Another session may move it first.
    stamp = seed / "toolchain"
    with contextlib.suppress(FileNotFoundError):
        if stamp.read_text() != toolchain:
            work.mkdir(parents=True, exist_ok=True)
            seed.rename(work / f"seed-{time.time_ns()}.removed")
    if best is None:
        return
    kept = [
        unit
        for profile in profiles
        for unit in seed.glob(f"{profile}/build/*/*")
        if unit.is_dir()
    ]
    if kept and (
        len(units) * 2 < len(kept)
        or max(built_at(best / u) for u in units) <= max(map(built_at, kept))
    ):
        return

    work.mkdir(parents=True, exist_ok=True)
    partial = work / f"{seed.name}-{os.getpid()}.partial"
    try:
        clone_units(best, units, partial)
        (partial / "toolchain").write_text(toolchain)
        if seed.exists():
            seed.rename(work / f"seed-{time.time_ns()}.removed")
        partial.rename(seed)
    except OSError as error:
        print(f"Couldn't update {seed}: {error}", file=sys.stderr)
    finally:
        shutil.rmtree(partial, ignore_errors=True)


def codex_home() -> Path:
    """Where the Codex app keeps its worktrees, outside the repository."""
    return Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex") / "worktrees"


def external_worktree_folders() -> list[Path]:
    return [codex_home(), Path.home() / ".gemini" / "antigravity" / "worktrees"]


def expected_location(worktree: Path, main: Path) -> bool:
    folders = [main / name for name in AGENT_FOLDERS] + external_worktree_folders()
    return any(worktree.resolve().is_relative_to(f.resolve()) for f in folders)


def registered_worktrees(main: Path) -> list[Path]:
    try:
        listing = git("-C", str(main), "worktree", "list", "--porcelain")
    except (OSError, subprocess.CalledProcessError):
        return []
    return [
        Path(line[len("worktree ") :])
        for line in listing.splitlines()
        if line.startswith("worktree ")
    ]


def last_used(target: Path) -> float:
    """When something last built in `target` or used its worktree."""
    places = [target, *target.glob("*"), *target.glob("*/*"), *target.glob("*/*/*")]
    places += target.glob("*/incremental/*")
    worktree = target.parent
    with contextlib.suppress(OSError):
        pointer = (worktree / ".git").read_text().strip()
        git_dir = worktree / pointer[len("gitdir: ") :]
        places += [git_dir / "index", git_dir / "HEAD", git_dir / "logs" / "HEAD"]
    times = [0.0]
    for place in places:
        with contextlib.suppress(OSError):
            times.append(place.stat().st_mtime)
    return max(times)


def worktree_targets(main: Path) -> list[Path]:
    """The build folders of agents' worktrees, Cargo's and not links."""
    found = {
        target
        for name in AGENT_FOLDERS
        for target in (main / name / "worktrees").glob("*/target")
    }
    external = [folder.resolve() for folder in external_worktree_folders()]
    found |= {
        worktree / "target"
        for worktree in registered_worktrees(main)
        if any(worktree.resolve().is_relative_to(folder) for folder in external)
    }
    return [
        target
        for target in sorted(found)
        if not target.is_symlink() and (target / "CACHEDIR.TAG").is_file()
    ]


def remove_idle(
    main: Path, keep: Path, free_bytes: int, now: float, work: Path
) -> list[Path]:
    """Moves idle worktrees' build folders into `work`. Never `keep`'s."""
    hours = LOW_DISK_IDLE_HOURS if free_bytes < LOW_DISK_BYTES else IDLE_HOURS
    removed = []
    for target in worktree_targets(main):
        if target.parent == keep or now - last_used(target) < hours * 3600:
            continue
        with unused(target) as free:
            if not free:
                continue
            work.mkdir(parents=True, exist_ok=True)
            name = f"{target.parent.name}-{time.time_ns()}.removed"
            with contextlib.suppress(OSError):
                target.rename(work / name)
                removed.append(target)
    return removed


def empty_trash(work: Path) -> None:
    """Deletes removed folders in the background: that takes seconds each."""
    trash = [str(path) for path in work.glob("*.removed")]
    # A copy that was interrupted leaves a .partial behind.
    for path in work.glob("*.partial"):
        with contextlib.suppress(OSError):
            if time.time() - path.stat().st_mtime > 3600:
                trash.append(str(path))
    if trash:
        subprocess.Popen(
            ["nice", "rm", "-rf", *trash],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )


def git(*args: str) -> str:
    env = dict(os.environ)
    # Hooks set GIT_DIR, which would override -C.
    if args[0] == "-C":
        env.pop("GIT_DIR", None)
        env.pop("GIT_WORK_TREE", None)
    return subprocess.run(
        ["git", *args], check=True, capture_output=True, text=True, env=env
    ).stdout.strip()


def allow_any_worktree() -> bool:
    return bool(
        os.environ.get("WORKTREE_TARGET_ANY_LOCATION")
        or os.environ.get("OVERTONE_ANY_WORKTREE")
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n")[0])
    parser.add_argument(
        "--all", action="store_true", help="fill every worktree's target/"
    )
    parser.add_argument(
        "--status",
        action="store_true",
        help="list the build folders, their sizes and use, and change nothing",
    )
    parser.add_argument(
        "--extra-target",
        dest="extra_targets",
        action="append",
        default=[],
        type=parse_extra_target,
        metavar="FOLDER:PROFILES",
        help=(
            "also manage an extra build folder with its own seed, e.g. "
            "target/android:debug,aarch64-linux-android/debug"
        ),
    )
    options = parser.parse_args(argv)
    try:
        common = Path(git("rev-parse", "--path-format=absolute", "--git-common-dir"))
        here = Path(git("rev-parse", "--path-format=absolute", "--show-toplevel"))
    except (OSError, subprocess.CalledProcessError):
        return 0
    # A bare repository or a submodule has no main checkout.
    if common.name != ".git":
        return 0
    root = common.parent
    # prek sets this to all zeros for the checkout that creates a worktree.
    previous = os.environ.get("PRE_COMMIT_FROM_REF", "")
    if (
        here != root
        and previous
        and not previous.strip("0")
        and not options.status
        and not allow_any_worktree()
        and not expected_location(here, root)
    ):
        print(
            f"Don't create worktrees here: {here}\n"
            "Put them in .claude/worktrees/, .codex/worktrees/ or "
            ".antigravity/worktrees/, the Codex app worktrees folder, or "
            "~/.gemini/antigravity/worktrees/, where their build folders are cleaned up.\n"
            f"Remove this one with `git worktree remove {here}` and create it "
            "again there. To keep it, ignore this message.",
            file=sys.stderr,
        )
        return 1
    work = root / "target" / WORK_FOLDER
    now = time.time()
    extras: list[ExtraTarget] = options.extra_targets

    if options.status:
        seeds = [common / SEED_FOLDER, *(common / e.seed_name for e in extras)]
        print_status(root, seeds, now)
        return 0

    # Before anything is removed, so the seed keeps what it can.
    seed = common / SEED_FOLDER
    toolchain_file = root / "rust-toolchain.toml"
    toolchain = toolchain_file.read_text() if toolchain_file.is_file() else ""
    targets = [root / "target", *worktree_targets(root)]
    update_seed(seed, targets, toolchain, work)
    for extra in extras:
        extra_sources = [target.parent / extra.folder for target in targets]
        update_seed(
            common / extra.seed_name,
            extra_sources,
            toolchain,
            work,
            extra.profiles,
            coupled_profiles=True,
        )

    # Before filling, so a nearly full disk has room for what comes next.
    free = shutil.disk_usage(root).free
    for target in remove_idle(root, here, free, now, work):
        print(f"Removed the idle build folder {target}")
    limit = LOW_DISK_BUILD_LIMIT_BYTES if free < LOW_DISK_BYTES else BUILD_LIMIT_BYTES
    for target in [root / "target", *worktree_targets(root)]:
        moved = prune(target, limit, now, work)
        if moved:
            print(f"Removed {moved / 1024**3:.1f} GB of old builds from {target}")
    empty_trash(work)

    retired = root / ".claude" / ".cargo" / "config.toml"
    sharing = retired.is_file() and "target-dir" in retired.read_text()

    worktrees = [here]
    # Worktrees that were sharing have no target/ yet; fill them all before
    # they stop, so none has to compile everything.
    if options.all or sharing:
        worktrees = registered_worktrees(root)
    for worktree in worktrees:
        targets = [root / "target", *worktree_targets(root)]
        source = fill(worktree, [seed, *targets], work)
        if source:
            print(f"Filled {worktree / 'target'} from {source}")
        for extra in extras:
            extra_sources = [
                common / extra.seed_name,
                *(target.parent / extra.folder for target in targets),
            ]
            source = fill(
                worktree,
                extra_sources,
                work,
                extra.folder,
                extra.profiles,
                coupled_profiles=True,
            )
            if source:
                print(f"Filled {worktree / extra.folder} from {source}")

    if sharing:
        retired.write_text(RETIRED_CONFIG)
    return 0


if __name__ == "__main__":
    sys.exit(main())
