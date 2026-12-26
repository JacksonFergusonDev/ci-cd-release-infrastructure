"""Tests for scripts/one_at_a_time.py, with real processes in a temporary repository."""

from __future__ import annotations

import os
import selectors
import signal
import subprocess
import sys
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import IO

import pytest

from scripts import one_at_a_time

SCRIPT = Path(one_at_a_time.__file__)
DEADLINE = 60.0

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="requires POSIX fcntl")


@pytest.fixture(autouse=True)
def repo(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Iterator[Path]:
    for name in [name for name in os.environ if name.startswith("GIT_")]:
        monkeypatch.delenv(name)
    monkeypatch.delenv(one_at_a_time.HELD, raising=False)
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    monkeypatch.chdir(tmp_path)
    yield tmp_path
    (tmp_path / "go").touch()


def start(code: str, *args: str) -> subprocess.Popen[str]:
    return subprocess.Popen(
        [sys.executable, str(SCRIPT), sys.executable, "-c", code, *args],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )


def wait_for(what: str, ready: Callable[[], bool]) -> None:
    deadline = time.monotonic() + DEADLINE
    while not ready():
        assert time.monotonic() < deadline, f"timed out waiting for {what}"
        time.sleep(0.02)


def read_line(stream: IO[str], what: str) -> str:
    selector = selectors.DefaultSelector()
    try:
        selector.register(stream, selectors.EVENT_READ)
        assert selector.select(DEADLINE), f"timed out waiting for {what}"
    finally:
        selector.close()
    return stream.readline()


HOLD = """
import pathlib, sys, time
pathlib.Path(sys.argv[1]).touch()
while not pathlib.Path("go").exists():
    time.sleep(0.02)
"""


def test_a_second_command_waits_for_the_first(repo: Path) -> None:
    first = start(HOLD, "first")
    wait_for("the first command", (repo / "first").exists)
    second = start(HOLD, "second")
    assert second.stderr is not None
    waiting = read_line(second.stderr, "waiting message")
    assert "Waiting for" in waiting, waiting
    assert str(repo.resolve()) in waiting, waiting
    assert not (repo / "second").exists()
    (repo / "go").touch()
    assert first.wait(DEADLINE) == 0
    _, err = second.communicate(timeout=DEADLINE)
    assert second.returncode == 0, err
    assert (repo / "second").exists()


def test_killing_the_holder_frees_the_turn(repo: Path) -> None:
    first = start(HOLD, "first")
    wait_for("the first command", (repo / "first").exists)
    first.kill()
    first.wait(DEADLINE)
    second = start("print('ran')")
    out, err = second.communicate(timeout=DEADLINE)
    (repo / "go").touch()
    assert out == "ran\n", err


def test_stopping_it_stops_the_command(repo: Path) -> None:
    held = start(HOLD, "first")
    wait_for("the command", (repo / "first").exists)
    held.terminate()
    assert held.wait(DEADLINE) == 128 + signal.SIGTERM


def test_stopping_it_stops_a_shell_commands_child(repo: Path) -> None:
    record_pid = """
import os, pathlib, time
tmp = pathlib.Path("child.pid.tmp")
tmp.write_text(str(os.getpid()))
tmp.replace("child.pid")
while not pathlib.Path("go").exists():
    time.sleep(0.02)
"""
    held = subprocess.Popen(
        [
            sys.executable,
            str(SCRIPT),
            "bash",
            "-c",
            f'"{sys.executable}" -c "$1" && true',
            "_",
            record_pid,
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    pid_file = repo / "child.pid"
    wait_for("the inner child", pid_file.exists)
    child_pid = int(pid_file.read_text())
    held.terminate()
    assert held.wait(DEADLINE) == 128 + signal.SIGTERM

    def child_gone() -> bool:
        try:
            os.kill(child_pid, 0)
        except ProcessLookupError:
            return True
        return False

    wait_for("the inner child to exit", child_gone)


def test_interrupting_a_waiter_exits_quietly(repo: Path) -> None:
    first = start(HOLD, "first")
    wait_for("the first command", (repo / "first").exists)
    second = start(HOLD, "second")
    assert second.stderr is not None
    waiting = read_line(second.stderr, "waiting message")
    assert "Waiting for" in waiting, waiting
    second.send_signal(signal.SIGINT)
    _, err = second.communicate(timeout=DEADLINE)
    (repo / "go").touch()
    assert first.wait(DEADLINE) == 0
    assert second.returncode == 128 + signal.SIGINT, err
    assert "Traceback" not in err, err


def test_a_nested_call_keeps_the_turn() -> None:
    nested = f"""
import subprocess, sys
sys.exit(subprocess.call([sys.executable, {str(SCRIPT)!r}, sys.executable, "-c", "print('in')"]))
"""
    out, err = start(nested).communicate(timeout=DEADLINE)
    assert out == "in\n", err


def test_worktrees_share_one_lock(
    monkeypatch: pytest.MonkeyPatch,
    repo: Path,
    tmp_path_factory: pytest.TempPathFactory,
) -> None:
    here = one_at_a_time.lock_path()
    identity = ["-c", "user.name=T", "-c", "user.email=t@example.com"]
    subprocess.run(
        ["git", *identity, "commit", "-q", "--allow-empty", "-m", "x"], check=True
    )
    other = tmp_path_factory.mktemp("other") / "tree"
    subprocess.run(["git", "worktree", "add", "-q", str(other)], check=True)
    monkeypatch.chdir(other)
    assert here is not None
    assert one_at_a_time.lock_path() == here


@pytest.mark.parametrize("status", [0, 3])
def test_returns_the_commands_exit_status(status: int) -> None:
    process = start(f"raise SystemExit({status})")
    _, err = process.communicate(timeout=DEADLINE)
    assert process.returncode == status, err


def test_a_missing_command_is_an_error() -> None:
    result = subprocess.run(
        [sys.executable, str(SCRIPT), "no-such-command-here"],
        capture_output=True,
        text=True,
    )
    assert result.returncode != 0, result.stderr


def test_without_a_command_it_prints_its_usage(
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert one_at_a_time.main([]) == 2
    assert "usage" in capsys.readouterr().err
    assert one_at_a_time.main(["--help"]) == 0
    assert "usage" in capsys.readouterr().err


def test_runs_outside_a_repository(
    monkeypatch: pytest.MonkeyPatch, tmp_path_factory: pytest.TempPathFactory
) -> None:
    monkeypatch.chdir(tmp_path_factory.mktemp("plain"))
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path_factory.getbasetemp()))
    process = start("print('ran')")
    out, err = process.communicate(timeout=DEADLINE)
    assert out == "ran\n", err


def test_low_priority_without_nice(monkeypatch: pytest.MonkeyPatch) -> None:
    import shutil

    monkeypatch.setattr(shutil, "which", lambda _: None)
    assert one_at_a_time.low_priority(["echo", "hi"]) == ["echo", "hi"]
