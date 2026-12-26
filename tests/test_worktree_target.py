"""Tests for scripts/worktree_target.py on small stand-in build folders."""

from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest

from scripts import worktree_target as wt

if sys.platform != "win32":
    import fcntl

LOCK = """version = 4

[[package]]
name = "demo-core"
version = "0.1.0"
dependencies = [
 "serde",
]

[[package]]
name = "serde"
version = "1.0.0"
source = "registry+https://github.com/rust-lang/crates.io-index"
checksum = "00"

[[package]]
name = "forked"
version = "1.0.0"
source = "git+https://example.com/forked#00"
"""
HOUR = 3600.0
ANDROID_EXTRA = wt.parse_extra_target(
    "target/android:debug,aarch64-linux-android/debug"
)

requires_posix = pytest.mark.skipif(
    sys.platform == "win32", reason="requires POSIX fcntl"
)


@pytest.fixture(autouse=True)
def nothing_of_the_real_checkout(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for name in [name for name in os.environ if name.startswith("GIT_")]:
        monkeypatch.delenv(name)
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "codex"))
    monkeypatch.setenv("HOME", str(tmp_path))


@pytest.fixture(autouse=True)
def copy_where_cloning_is_unsupported(monkeypatch: pytest.MonkeyPatch) -> None:
    if sys.platform != "darwin":
        monkeypatch.setattr(wt, "clone", shutil.copytree)
        monkeypatch.setattr(wt, "unshared_bytes", lambda _: None)
        monkeypatch.setattr(sys, "platform", "darwin")


def build(target: Path, *units: str) -> Path:
    """A build folder with `<package>/<hash>` units that finished a minute ago."""
    (target / "debug").mkdir(parents=True, exist_ok=True)
    (target / "debug" / ".cargo-lock").touch()
    (target / "CACHEDIR.TAG").touch()
    for unit in units:
        folder = target / "debug" / "build" / unit
        folder.mkdir(parents=True)
        (folder / "out.rlib").write_text(f"{target} {unit}")
        (folder / "fingerprint").mkdir()
        (folder / "fingerprint" / "lib").write_text("00")
        then = time.time() - 60
        os.utime(folder / "fingerprint" / "lib", (then, then))
    return target


def checkout(root: Path, name: str) -> Path:
    worktree = root / ".claude" / "worktrees" / name
    worktree.mkdir(parents=True)
    (worktree / "Cargo.lock").write_text(LOCK)
    return worktree


def age(folder: Path, hours: float) -> None:
    then = time.time() - hours * HOUR
    for path in [folder, *folder.rglob("*")]:
        os.utime(path, (then, then))


def built(target: Path) -> set[str]:
    return {
        f"{unit.parent.name}/{unit.name}" for unit in target.glob("debug/build/*/*")
    }


def test_parse_extra_target_valid_and_invalid() -> None:
    extra = wt.parse_extra_target("target/android:debug,aarch64-linux-android/debug")
    assert extra.folder == Path("target/android")
    assert extra.profiles == ("debug", "aarch64-linux-android/debug")
    assert extra.seed_name == "worktree-seed-android"

    for bad in ("no-colon", ":debug", "target/android:", "target/android: , "):
        with pytest.raises(argparse.ArgumentTypeError):
            wt.parse_extra_target(bad)


def test_third_party_leaves_out_this_repositorys_packages() -> None:
    assert wt.third_party(LOCK) == {"serde", "forked"}
    clash = LOCK + '\n[[package]]\nname = "serde"\nversion = "9.0.0"\n'
    assert wt.third_party(clash) == {"forked"}


@requires_posix
def test_fill_copies_only_third_party_crates_and_keeps_their_times(
    tmp_path: Path,
) -> None:
    main = build(
        tmp_path / "target", "serde/aa", "forked/bb", "demo-core/cc", "gone/dd"
    )
    age(main, 5)
    worktree = checkout(tmp_path, "one")
    assert wt.fill(worktree, [main], main / wt.WORK_FOLDER) == main
    assert built(worktree / "target") == {"serde/aa", "forked/bb"}
    original = main / "debug/build/serde/aa/out.rlib"
    copy = worktree / "target/debug/build/serde/aa/out.rlib"
    assert copy.read_text() == original.read_text()
    assert copy.stat().st_mtime == pytest.approx(original.stat().st_mtime, abs=1)
    assert not list((main / wt.WORK_FOLDER).iterdir())


@requires_posix
def test_fill_uses_the_most_complete_folder(tmp_path: Path) -> None:
    main = build(tmp_path / "target", "serde/aa", "demo-core/cc")
    other = build(checkout(tmp_path, "other") / "target", "serde/aa", "serde/ab")
    worktree = checkout(tmp_path, "one")
    assert wt.fill(worktree, [main, other], main / wt.WORK_FOLDER) == other


@requires_posix
def test_fill_replaces_a_profile_with_few_crates(tmp_path: Path) -> None:
    main = build(tmp_path / "target", "serde/aa", "serde/ab", "forked/bb")
    worktree = checkout(tmp_path, "one")
    mine = build(worktree / "target", "serde/aa", "demo-core/cc")
    with (mine / "debug" / ".cargo-lock").open() as building:
        fcntl.flock(building, fcntl.LOCK_EX)
        assert wt.fill(worktree, [main], main / wt.WORK_FOLDER) is None
    assert wt.fill(worktree, [main], main / wt.WORK_FOLDER) == main
    assert built(mine) == {"serde/aa", "serde/ab", "forked/bb"}
    assert (mine / "debug/build/serde/aa/out.rlib").read_text() == f"{main} serde/aa"


@requires_posix
def test_fill_leaves_a_folder_with_most_crates_alone(tmp_path: Path) -> None:
    main = build(tmp_path / "target", "serde/aa", "serde/ab", "forked/bb")
    worktree = checkout(tmp_path, "one")
    build(worktree / "target", "serde/aa", "serde/zz")
    assert wt.fill(worktree, [main], main / wt.WORK_FOLDER) is None
    assert built(worktree / "target") == {"serde/aa", "serde/zz"}


@requires_posix
def test_fill_drops_units_a_build_is_still_writing(tmp_path: Path) -> None:
    main = build(tmp_path / "target", "serde/aa", "serde/new", "forked/half")
    now = time.time()
    os.utime(main / "debug/build/serde/new/fingerprint/lib", (now, now))
    shutil.rmtree(main / "debug/build/forked/half/fingerprint")
    worktree = checkout(tmp_path, "one")
    with (main / "debug" / ".cargo-lock").open() as building:
        fcntl.flock(building, fcntl.LOCK_EX)
        assert wt.fill(worktree, [main], main / wt.WORK_FOLDER) == main
    assert built(worktree / "target") == {"serde/aa"}


@requires_posix
def test_remove_idle_spares_recent_busy_kept_and_main_folders(tmp_path: Path) -> None:
    main = build(tmp_path / "target", "serde/aa")
    targets = {
        name: build(checkout(tmp_path, name) / "target", "serde/aa")
        for name in ("idle", "busy", "kept", "recent")
    }
    for target in (main, targets["idle"], targets["busy"], targets["kept"]):
        age(target, 100)
    work = main / wt.WORK_FOLDER
    with (targets["busy"] / "debug" / ".cargo-lock").open() as building:
        fcntl.flock(building, fcntl.LOCK_EX)
        removed = wt.remove_idle(
            tmp_path, targets["kept"].parent, 1 << 50, time.time(), work
        )
    assert removed == [targets["idle"]]
    assert not targets["idle"].exists()
    assert targets["idle"].parent.exists()
    assert len(list(work.glob("*.removed"))) == 1
    for target in (main, targets["busy"], targets["kept"], targets["recent"]):
        assert target.exists()


@requires_posix
def test_a_nearly_full_disk_shortens_the_wait(tmp_path: Path) -> None:
    target = build(checkout(tmp_path, "one") / "target", "serde/aa")
    age(target, (wt.LOW_DISK_IDLE_HOURS + wt.IDLE_HOURS) / 2)
    work = tmp_path / "target" / wt.WORK_FOLDER
    now = time.time()
    assert wt.remove_idle(tmp_path, tmp_path, 1 << 50, now, work) == []
    assert wt.remove_idle(tmp_path, tmp_path, 0, now, work) == [target]


@requires_posix
def test_using_the_worktree_counts_as_using_its_build_folder(tmp_path: Path) -> None:
    worktree = checkout(tmp_path, "one")
    target = build(worktree / "target", "serde/aa")
    age(target, 100)
    git_dir = tmp_path / ".git" / "worktrees" / "one"
    git_dir.mkdir(parents=True)
    (git_dir / "index").touch()
    (worktree / ".git").write_text(f"gitdir: {git_dir}\n")
    assert time.time() - wt.last_used(target) < HOUR


@requires_posix
def test_worktrees_that_shared_a_folder_are_filled_before_they_stop(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    root = tmp_path / "repo"
    root.mkdir()

    def git(*args: str) -> None:
        identity = ["-c", "user.name=t", "-c", "user.email=t@example.com"]
        subprocess.run(
            ["git", "-c", "core.hooksPath=/dev/null", *identity, *args],
            cwd=root,
            check=True,
            capture_output=True,
        )

    git("init", "-q")
    (root / "Cargo.lock").write_text(LOCK)
    git("add", "Cargo.lock")
    git("commit", "-qm", "test")
    for name in ("one", "two"):
        git("worktree", "add", "-q", "--detach", f".claude/worktrees/{name}")
    build(root / "target", "serde/aa", "demo-core/cc")
    config = root / ".claude" / ".cargo" / "config.toml"
    config.parent.mkdir()
    config.write_text('[build]\ntarget-dir = "../target"\n')

    monkeypatch.chdir(root)
    assert wt.main([]) == 0
    for name in ("one", "two"):
        target = root / ".claude" / "worktrees" / name / "target"
        assert built(target) == {"serde/aa"}
    assert config.read_text() == wt.RETIRED_CONFIG

    # --status prints sizes for main, worktrees, and seed without changing anything.
    capsys.readouterr()
    assert wt.main(["--status"]) == 0
    out = capsys.readouterr().out
    assert "main checkout:" in out
    assert "worktree-seed:" in out


@requires_posix
def test_the_seed_is_one_folders_crates_and_outlives_it(tmp_path: Path) -> None:
    main = build(tmp_path / "target", "serde/aa", "demo-core/cc")
    other = build(checkout(tmp_path, "other") / "target", "serde/ab", "forked/bb")
    (tmp_path / "Cargo.lock").write_text(LOCK)
    seed, work = tmp_path / "seed", tmp_path / "work"
    wt.update_seed(seed, [main, other], "1.0", work)
    assert built(seed) == {"serde/ab", "forked/bb"}
    shutil.rmtree(main)
    shutil.rmtree(other)
    worktree = checkout(tmp_path, "one")
    assert wt.fill(worktree, [seed, main], work) == seed
    assert built(worktree / "target") == {"serde/ab", "forked/bb"}


@requires_posix
def test_the_seed_follows_newer_builds_and_a_new_compiler(tmp_path: Path) -> None:
    main = build(tmp_path / "target", "serde/aa", "serde/ab")
    age(main, 5)
    (tmp_path / "Cargo.lock").write_text(LOCK)
    seed, work = tmp_path / "seed", tmp_path / "work"
    wt.update_seed(seed, [main], "1.0", work)

    other = build(checkout(tmp_path, "other") / "target", "forked/bb", "serde/ac")
    age(other, 9)
    wt.update_seed(seed, [other], "1.0", work)
    assert built(seed) == {"serde/aa", "serde/ab"}
    age(other, 1)
    wt.update_seed(seed, [other], "1.0", work)
    assert built(seed) == {"forked/bb", "serde/ac"}

    wt.update_seed(seed, [], "2.0", work)
    assert not seed.exists()


@requires_posix
def test_a_package_folder_that_vanishes_has_no_units(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    gone = Path("debug", "build", "serde")
    monkeypatch.setattr(wt, "packages", lambda *_: [(gone, 1)])
    assert wt.units_of(tmp_path / "target", {"serde"}) == []


@requires_posix
def test_another_session_can_move_an_old_seed_first(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    main = build(tmp_path / "target", "serde/aa")
    (tmp_path / "Cargo.lock").write_text(LOCK)
    seed, work = tmp_path / "seed", tmp_path / "work"
    wt.update_seed(seed, [main], "1.0", work)

    rename = Path.rename

    def raced(self: Path, target: Path) -> Path:
        if self == seed:
            shutil.rmtree(seed)
        return rename(self, target)

    monkeypatch.setattr(Path, "rename", raced)
    wt.update_seed(seed, [main], "2.0", work)
    assert (seed / "toolchain").read_text() == "2.0"


def big_build(target: Path, unit: str, hours_old: float) -> Path:
    folder = build(target, unit) / "debug" / "build" / unit
    (folder / "out.rlib").write_bytes(b"x" * 1_000_000)
    age(folder, hours_old)
    return folder


@requires_posix
def test_prune_removes_the_oldest_builds_of_this_repository(tmp_path: Path) -> None:
    (tmp_path / "Cargo.lock").write_text(LOCK)
    target, work = tmp_path / "target", tmp_path / "work"
    third = big_build(target, "serde/aa", 90)
    oldest = big_build(target, "demo-core/a", 30)
    older = big_build(target, "demo-core/b", 20)
    newest = big_build(target, "demo-core/c", 10)
    cross = big_build(target / "aarch64-linux-android", "demo-core/d", 40)
    data = target / "debug" / "incremental" / "demo_core-x"
    data.mkdir(parents=True)
    (data / "o.o").write_bytes(b"x" * 1_000_000)
    age(data, 50)
    os.link(newest / "out.rlib", newest / "again.rlib")

    now = time.time()
    assert wt.prune(target, 10_000_000, now, work) == 0
    assert wt.prune(target, 3_500_000, now, work) > 0
    assert newest.exists()
    assert older.exists()
    assert third.exists()
    assert not oldest.exists()
    assert not data.exists()
    assert not cross.exists()


@requires_posix
def test_prune_spares_recent_builds_and_busy_folders(tmp_path: Path) -> None:
    (tmp_path / "Cargo.lock").write_text(LOCK)
    target, work = tmp_path / "target", tmp_path / "work"
    recent = big_build(target, "demo-core/a", 0.1)
    old = big_build(target, "demo-core/b", 5)
    with (target / "debug" / ".cargo-lock").open() as building:
        fcntl.flock(building, fcntl.LOCK_EX)
        assert wt.prune(target, 0, time.time(), work) == 0
    assert wt.prune(target, 0, time.time(), work) > 0
    assert recent.exists()
    assert not old.exists()


@requires_posix
@pytest.mark.parametrize(
    ("folder", "previous", "status"),
    [
        ("elsewhere", "0" * 40, 1),
        ("elsewhere", "1" * 40, 0),
        ("repo/.claude/worktrees/one", "0" * 40, 0),
        ("repo/.codex/worktrees/one", "0" * 40, 0),
        ("repo/.antigravity/worktrees/one", "0" * 40, 0),
        ("codex/worktrees/ab/repo", "0" * 40, 0),
        (".gemini/antigravity/worktrees/repo/one", "0" * 40, 0),
        (".gemini/antigravity/elsewhere/one", "0" * 40, 1),
    ],
)
def test_only_creating_a_worktree_in_an_unexpected_place_fails(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    folder: str,
    previous: str,
    status: int,
) -> None:
    root = tmp_path / "repo"
    root.mkdir()
    identity = ["-c", "user.name=t", "-c", "user.email=t@example.com"]
    git = ["git", "-c", "core.hooksPath=/dev/null", *identity]
    for args in (
        ["init", "-q"],
        ["commit", "-qm", "test", "--allow-empty"],
        ["worktree", "add", "-q", "--detach", str(tmp_path / folder)],
    ):
        subprocess.run([*git, *args], cwd=root, check=True, capture_output=True)
    monkeypatch.setenv("PRE_COMMIT_FROM_REF", previous)
    monkeypatch.delenv("WORKTREE_TARGET_ANY_LOCATION", raising=False)
    monkeypatch.delenv("OVERTONE_ANY_WORKTREE", raising=False)
    monkeypatch.chdir(tmp_path / folder)
    assert wt.main([]) == status


@pytest.mark.skipif(sys.platform != "darwin", reason="APFS clones are macOS only")
def test_cloned_files_dont_count_as_unshared(tmp_path: Path) -> None:
    original = tmp_path / "original"
    original.mkdir()
    (original / "big").write_bytes(os.urandom(4_000_000))
    os.sync()
    before = wt.unshared_bytes(original)
    assert before is not None
    assert before >= 4_000_000
    wt.clone(original, tmp_path / "copy")
    os.sync()
    assert wt.unshared_bytes(original) == 0


def android_build(target: Path, *units: str) -> Path:
    folder = target / "android"
    build(folder, *units)
    build(folder / "aarch64-linux-android", *units)
    return folder


def fill_android(worktree: Path, sources: list[Path], work: Path) -> Path | None:
    return wt.fill(
        worktree,
        sources,
        work,
        ANDROID_EXTRA.folder,
        ANDROID_EXTRA.profiles,
        coupled_profiles=True,
    )


@requires_posix
def test_extra_target_crates_come_from_one_folder_and_leave_target_alone(
    tmp_path: Path,
) -> None:
    (tmp_path / "Cargo.lock").write_text(LOCK)
    main = android_build(tmp_path / "target", "serde/aa", "serde/ab", "demo-core/c")
    host_only = build(tmp_path / "other", "serde/x", "serde/y", "serde/z", "serde/w")
    seed, work = tmp_path / "seed", tmp_path / "work"
    wt.update_seed(
        seed,
        [host_only, main],
        "1.0",
        work,
        ANDROID_EXTRA.profiles,
        coupled_profiles=True,
    )
    phone = "aarch64-linux-android"
    assert built(seed) == built(seed / phone) == {"serde/aa", "serde/ab"}

    worktree = checkout(tmp_path, "one")
    mine = build(worktree / "target", "forked/bb")
    build(mine / "android", "serde/zz")
    assert fill_android(worktree, [host_only, seed], work) == seed
    android = mine / "android"
    assert built(android) == built(android / phone) == {"serde/aa", "serde/ab"}
    assert built(mine) == {"forked/bb"}
    assert fill_android(worktree, [seed], work) is None


@requires_posix
def test_extra_target_folder_is_created_without_a_target_folder(tmp_path: Path) -> None:
    main = android_build(tmp_path / "target", "serde/aa")
    worktree = checkout(tmp_path, "one")
    assert fill_android(worktree, [main], tmp_path / "work") == main
    assert built(worktree / "target" / "android") == {"serde/aa"}


@requires_posix
def test_prune_reaches_extra_target_builds_and_waits_for_them(tmp_path: Path) -> None:
    (tmp_path / "Cargo.lock").write_text(LOCK)
    target, work = tmp_path / "target", tmp_path / "work"
    deep = target / "android" / "aarch64-linux-android"
    old = big_build(deep, "demo-core/a", 5)
    with (deep / "debug" / ".cargo-lock").open() as building:
        fcntl.flock(building, fcntl.LOCK_EX)
        assert wt.prune(target, 0, time.time(), work) == 0
    assert wt.prune(target, 0, time.time(), work) > 0
    assert not old.exists()


@requires_posix
def test_discovers_registered_antigravity_build_folders(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "repo"
    worktree = tmp_path / ".gemini" / "antigravity" / "worktrees" / "repo" / "one"
    target = build(worktree / "target")
    other = build(tmp_path / ".gemini" / "elsewhere" / "target")
    monkeypatch.setattr(wt, "registered_worktrees", lambda _: [worktree, other.parent])

    assert wt.worktree_targets(root) == [target]


@requires_posix
def test_main_handles_extra_target_flag_and_non_git_dir(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    plain = tmp_path / "plain"
    plain.mkdir()
    monkeypatch.chdir(plain)
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path))
    assert wt.main([]) == 0

    root = tmp_path / "repo"
    root.mkdir()
    identity = ["-c", "user.name=t", "-c", "user.email=t@example.com"]
    git = ["git", "-c", "core.hooksPath=/dev/null", *identity]
    subprocess.run([*git, "init", "-q"], cwd=root, check=True)
    (root / "Cargo.lock").write_text(LOCK)
    subprocess.run([*git, "add", "Cargo.lock"], cwd=root, check=True)
    subprocess.run([*git, "commit", "-qm", "test"], cwd=root, check=True)
    subprocess.run(
        [*git, "worktree", "add", "-q", "--detach", ".claude/worktrees/one"],
        cwd=root,
        check=True,
    )
    android_build(root / "target", "serde/aa")
    monkeypatch.chdir(root / ".claude" / "worktrees" / "one")
    assert (
        wt.main(["--extra-target", "target/android:debug,aarch64-linux-android/debug"])
        == 0
    )
    assert built(root / ".claude" / "worktrees" / "one" / "target" / "android") == {
        "serde/aa"
    }
