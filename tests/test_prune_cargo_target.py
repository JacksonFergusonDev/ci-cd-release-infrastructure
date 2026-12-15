"""Tests for deleting build output that no Cargo command uses."""

from __future__ import annotations

import io
import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

from scripts import prune_cargo_target as pct
from tests.action_harness import run_step

OLD = "0" * 16
NEW = "1" * 16
FINISHED = json.dumps({"reason": "build-finished", "success": True})


@pytest.fixture
def target(tmp_path: Path) -> Path:
    directory = tmp_path.resolve() / "target"
    directory.mkdir()
    return directory


def make_unit(target: Path, package: str, unit_hash: str, content: str = "x") -> Path:
    unit = target / "debug" / "build" / package / unit_hash
    (unit / "out").mkdir(parents=True)
    (unit / "out" / f"{package.replace('-', '_')}-{unit_hash}").write_text(content)
    return unit


def artifact(*paths: Path) -> str:
    names = [str(path) for path in paths]
    return json.dumps({"reason": "compiler-artifact", "filenames": names})


def test_keeps_reported_units_and_build_script_output(target: Path) -> None:
    stale = make_unit(target, "dep", OLD)
    used = make_unit(target, "dep", NEW)
    script = make_unit(target, "sys", NEW)
    executed = json.dumps(
        {"reason": "build-script-executed", "out_dir": str(script / "out")}
    )
    pct.record([artifact(used / "out" / "libdep.rlib"), FINISHED], target)
    pct.record(["warning: not JSON", executed, FINISHED], target)
    assert "Deleted 1 unused build folders" in pct.prune(target)
    assert not stale.exists()
    assert used.is_dir()
    assert script.is_dir()


def test_traces_a_copied_binary_to_the_unit_it_came_from(target: Path) -> None:
    make_unit(target, "my-cli", OLD, "old")
    used = make_unit(target, "my-cli", NEW, "new")
    binary = target / "debug" / "my-cli"
    binary.write_text("new")
    assert pct.units_in_use([artifact(binary), FINISHED], target) == ({used}, 0)


@pytest.mark.parametrize("exists", [True, False])
def test_refuses_when_an_artifact_cannot_be_traced(target: Path, exists: bool) -> None:
    make_unit(target, "my-cli", OLD, "old")
    binary = target / "debug" / "my-cli"
    if exists:
        binary.write_text("unknown")
    with pytest.raises(pct.PruneError, match="No build folder found"):
        pct.units_in_use([artifact(binary), FINISHED], target)


def test_unfinished_build_or_missing_record_deletes_nothing(
    target: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    unit = make_unit(target, "dep", OLD)
    monkeypatch.setattr("sys.stdin", io.StringIO(""))
    assert pct.main(["record", "--target-dir", str(target)]) == 1
    assert pct.main(["prune", "--target-dir", str(target)]) == 1
    assert unit.is_dir()
    assert "finished build" in capsys.readouterr().err


# --- the macos-rust-cache-finish step ---------------------------------------


def _prune_step(project: Path, commands: str) -> str:
    result = run_step(
        "macos-rust-cache-finish",
        "prune",
        project.parent / "run",
        env={
            # Cargo must see the same environment as the builds before it, as in
            # a real job: a missing HOME or CI makes it rebuild.
            **{
                name: value
                for name, value in os.environ.items()
                if not name.startswith(("GITHUB_", "RUNNER_"))
            },
            "COMMANDS": commands,
            "CARGO_TARGET_DIR": str(project / "target"),
        },
        cwd=project,
    )
    assert result.returncode == 0, result.stderr
    return result.stdout + result.stderr


@pytest.mark.skipif(os.name == "nt", reason="the action is for macOS runners")
def test_step_warns_and_deletes_nothing_for_other_commands(target: Path) -> None:
    unit = make_unit(target, "dep", OLD)
    assert "Nothing was deleted" in _prune_step(target.parent, "rm -rf target\n")
    assert unit.is_dir()


@pytest.mark.skipif(
    os.name == "nt" or shutil.which("cargo") is None, reason="needs Cargo and bash"
)
def test_step_prunes_a_real_project_without_causing_rebuilds(tmp_path: Path) -> None:
    project = tmp_path.resolve() / "project"
    (project / "src").mkdir(parents=True)
    (project / "Cargo.toml").write_text(
        '[package]\nname = "my-cli"\nversion = "0.1.0"\nedition = "2021"\n'
        "[features]\nextra = []\n"
    )
    (project / "src" / "main.rs").write_text("fn main() {}\n")
    target = project / "target"
    env = {**os.environ, "CARGO_TARGET_DIR": str(target)}
    commands = ["cargo test --no-run", "cargo build"]
    for command in ["cargo build --features extra", *commands]:
        subprocess.run(command.split(), cwd=project, env=env, check=True)
    before = pct.all_units(target)
    if not before:
        pytest.skip("this Cargo uses an older build folder layout")

    assert "Deleted 1 unused" in _prune_step(project, "\n".join(commands) + "\n")

    assert len(pct.all_units(target)) == len(before) - 1
    for command in commands:
        output = subprocess.run(
            [*command.split(), "--message-format=json"],
            cwd=project,
            env=env,
            check=True,
            capture_output=True,
            text=True,
        ).stdout
        assert pct.units_in_use(output.splitlines(), target)[1] == 0
