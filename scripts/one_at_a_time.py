#!/usr/bin/env python3
"""Run a heavy command, waiting while another worktree runs one.

    one_at_a_time.py cargo nextest run --locked --workspace

One build or test run of a Cargo workspace uses every core and several GB of
memory, so several pushes at once can freeze a 16 GB machine. Commands started
through this script take turns across all the worktrees of a clone, and run at
a lower priority, so apps stay responsive.

The turn is a lock on .git/heavy-checks.lock. The system releases it when this
process ends, however it ends, so there is never a stale lock to delete. A
command that calls this script again keeps the turn it has.

Pre-push hooks and `just` recipes run this with the system `python3`, so it
sticks to Python 3.9.
"""

from __future__ import annotations

import contextlib
import os
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, TextIO

fcntl: Any
if sys.platform != "win32":
    import fcntl
else:  # pragma: no cover - Windows lacks POSIX flock
    fcntl = None

LOCK_NAME = "heavy-checks.lock"
# Set for the command, so that a nested call doesn't wait for its own parent.
HELD = "HEAVY_CHECKS_HELD"
# How often to say that it's still waiting.
REMIND_SECONDS = 60.0
POLL_SECONDS = 0.5


def lock_path() -> Path | None:
    """The lock that every worktree of this clone shares, or None outside Git."""
    try:
        common = subprocess.run(
            ["git", "rev-parse", "--path-format=absolute", "--git-common-dir"],
            check=True,
            capture_output=True,
            text=True,
        ).stdout.strip()
    except (OSError, subprocess.CalledProcessError):
        return None
    return Path(common) / LOCK_NAME


def low_priority(command: list[str]) -> list[str]:
    """Prefixes a command so that apps get the processor first.

    Not `taskpolicy -c utility` on a Mac: other builds starve it, and everyone
    else waits longer for the turn it holds.
    """
    if shutil.which("nice"):
        return ["nice", "-n", "10", *command]
    return command


def say(message: str) -> None:
    print(message, file=sys.stderr, flush=True)


def wait_for_turn(lock: TextIO) -> None:
    """Takes the lock, saying who has it while it waits."""
    started = time.monotonic()
    reminded: float | None = None
    while True:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            break
        except BlockingIOError:
            now = time.monotonic()
            if reminded is None or now - reminded >= REMIND_SECONDS:
                lock.seek(0)
                holder = lock.read().strip() or "another worktree"
                say(f"Waiting for {holder} ({now - started:.0f} s so far)")
                reminded = now
            time.sleep(POLL_SECONDS)
    if reminded is not None:
        say(f"Waited {time.monotonic() - started:.0f} s for a turn")
    lock.seek(0)
    lock.truncate()


def run(command: list[str], env: dict[str, str]) -> int:
    """Runs the command, passing on signals, and returns its exit status."""
    try:
        # Python doesn't pass the lock's file on, so a process that the command
        # leaves behind can't keep the turn. A new session lets forwarded signals
        # reach grandchildren (such as cargo inside `bash -c`).
        kwargs: dict[str, Any] = {}
        if sys.platform != "win32":
            kwargs["start_new_session"] = True
        child = subprocess.Popen(command, env=env, **kwargs)
    except OSError as error:
        say(f"Couldn't run {command[0]}: {error}")
        return 127

    if sys.platform != "win32":

        def forward(number: int, _frame: object) -> None:
            with contextlib.suppress(ProcessLookupError):
                os.killpg(child.pid, number)

        signal.signal(signal.SIGTERM, forward)
        signal.signal(signal.SIGHUP, forward)
        signal.signal(signal.SIGINT, forward)
    status = child.wait()
    return 128 - status if status < 0 else status


def main(command: list[str]) -> int:
    if not command or command[0] in {"-h", "--help"}:
        say("usage: one_at_a_time.py COMMAND [ARGUMENT...]")
        return 0 if command else 2
    path = None if os.environ.get(HELD) or fcntl is None else lock_path()
    if path is None:
        return run(low_priority(command), dict(os.environ))
    with path.open("a+", encoding="utf-8") as lock:
        try:
            wait_for_turn(lock)
        except KeyboardInterrupt:
            return 128 + signal.SIGINT
        text = " ".join(" ".join(command).split())
        lock.write(f"{Path.cwd()} to finish `{text[:120]}`\n")
        lock.flush()
        return run(low_priority(command), {**os.environ, HELD: "1"})


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
