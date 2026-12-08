import subprocess
import sys
from io import StringIO
from pathlib import Path

import pytest
import tomlkit

from scripts import release


@pytest.mark.parametrize(
    ("stdout_tty", "stderr_tty", "stderr", "no_color", "term", "colored"),
    [
        (True, False, False, None, "xterm-256color", True),
        (False, True, False, None, "xterm-256color", False),
        (False, True, True, None, "xterm-256color", True),
        (True, False, True, None, "xterm-256color", False),
        (True, True, False, "", "xterm-256color", False),
        (True, True, True, "1", "xterm-256color", False),
        (True, True, False, None, "dumb", False),
        (True, True, True, None, "dumb", False),
    ],
)
def test_output_color_uses_destination_and_environment(
    monkeypatch, stdout_tty, stderr_tty, stderr, no_color, term, colored
) -> None:
    stdout = StringIO()
    stderr_stream = StringIO()
    monkeypatch.setattr(stdout, "isatty", lambda: stdout_tty)
    monkeypatch.setattr(stderr_stream, "isatty", lambda: stderr_tty)
    monkeypatch.setattr(sys, "stdout", stdout)
    monkeypatch.setattr(sys, "stderr", stderr_stream)
    monkeypatch.setenv("TERM", term)
    if no_color is None:
        monkeypatch.delenv("NO_COLOR", raising=False)
    else:
        monkeypatch.setenv("NO_COLOR", no_color)

    prefix = "error" if stderr else "success"
    release._output("Release status", prefix=prefix, stderr=stderr)

    destination = stderr_stream if stderr else stdout
    other = stdout if stderr else stderr_stream
    output = destination.getvalue()
    assert ("\033[" in output) is colored
    if colored:
        assert "\033[31m" in output if stderr else "\033[32m" in output
        assert "\033[0m" in output
    assert f"[{prefix}]" in output
    assert output.endswith(" Release status\n")
    assert other.getvalue() == ""


def test_atomic_write_text(tmp_path: Path) -> None:
    target = tmp_path / "test.txt"
    release.atomic_write_text(target, "hello world")
    assert target.exists()
    assert target.read_text(encoding="utf-8") == "hello world"


@pytest.mark.parametrize(
    ("current", "part", "expected"),
    [
        # Bumping to the release a prerelease precedes finalizes it
        ("1.0.0-rc.1", "patch", "1.0.0"),
        ("1.1.0-rc.1", "minor", "1.1.0"),
        ("2.0.0-beta", "major", "2.0.0"),
        # Otherwise the bump moves past it
        ("1.1.1-rc.1", "minor", "1.2.0"),
        ("1.1.0-rc.1", "major", "2.0.0"),
        ("1.0.0+build.5", "patch", "1.0.1"),
    ],
)
def test_compute_bumped_version_prerelease(current, part, expected) -> None:
    assert release.compute_bumped_version(current, part) == expected


def test_compute_bumped_version() -> None:
    assert release.compute_bumped_version("1.2.3", "major") == "2.0.0"
    assert release.compute_bumped_version("1.2.3", "minor") == "1.3.0"
    assert release.compute_bumped_version("1.2.3", "patch") == "1.2.4"
    assert release.compute_bumped_version("1.2.3-alpha.1", "minor") == "1.3.0"

    with pytest.raises(ValueError, match="not valid SemVer"):
        release.compute_bumped_version("invalid", "patch")

    with pytest.raises(ValueError, match="Invalid version part"):
        release.compute_bumped_version("1.0.0", "unknown")


@pytest.fixture
def mock_release_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Sets up a temporary working directory with pyproject.toml."""
    pyproject = tmp_path / "pyproject.toml"
    pyproject.write_text(
        '[project]\nname = "demo-pkg"\nversion = "1.0.0"\n', encoding="utf-8"
    )
    monkeypatch.chdir(tmp_path)
    return pyproject


def test_main_missing_tool(mock_release_env: Path, mocker, capsys) -> None:
    mocker.patch("shutil.which", return_value=None)
    with pytest.raises(SystemExit) as exc:
        release.main(["minor"])
    assert exc.value.code == 1
    assert "Required tool 'git' not found" in capsys.readouterr().err


def test_main_wrong_branch(mock_release_env: Path, mocker, capsys) -> None:
    mocker.patch("shutil.which", return_value="/usr/bin/git")
    mocker.patch(
        "scripts.release.run_cmd",
        return_value=subprocess.CompletedProcess([], 0, stdout="feature-branch\n"),
    )
    with pytest.raises(SystemExit) as exc:
        release.main(["minor"])
    assert exc.value.code == 1
    assert "Releases must be cut from 'main' branch" in capsys.readouterr().err


def test_main_dirty_tree(mock_release_env: Path, mocker, capsys) -> None:
    mocker.patch("shutil.which", return_value="/usr/bin/git")

    def fake_run(cmd, **kwargs):
        if cmd == ["git", "rev-parse", "--abbrev-ref", "HEAD"]:
            return subprocess.CompletedProcess(cmd, 0, stdout="main\n")
        if cmd == ["git", "status", "--porcelain"]:
            return subprocess.CompletedProcess(cmd, 0, stdout=" M file.py\n")
        return subprocess.CompletedProcess(cmd, 0, stdout="")

    mocker.patch("scripts.release.run_cmd", side_effect=fake_run)
    with pytest.raises(SystemExit) as exc:
        release.main(["minor"])
    assert exc.value.code == 1
    assert "Working directory is dirty" in capsys.readouterr().err


def test_main_remote_sync_mismatch(mock_release_env: Path, mocker, capsys) -> None:
    mocker.patch("shutil.which", return_value="/usr/bin/git")

    def fake_run(cmd, **kwargs):
        if cmd == ["git", "rev-parse", "--abbrev-ref", "HEAD"]:
            return subprocess.CompletedProcess(cmd, 0, stdout="main\n")
        if cmd == ["git", "status", "--porcelain"]:
            return subprocess.CompletedProcess(cmd, 0, stdout="")
        if cmd == ["git", "fetch", "origin", "main", "--tags", "--quiet"]:
            return subprocess.CompletedProcess(cmd, 0, stdout="")
        if cmd == ["git", "rev-parse", "HEAD"]:
            return subprocess.CompletedProcess(cmd, 0, stdout="aaaa1111\n")
        if cmd == ["git", "rev-parse", "origin/main"]:
            return subprocess.CompletedProcess(cmd, 0, stdout="bbbb2222\n")
        return subprocess.CompletedProcess(cmd, 0, stdout="")

    mocker.patch("scripts.release.run_cmd", side_effect=fake_run)
    with pytest.raises(SystemExit) as exc:
        release.main(["minor"])
    assert exc.value.code == 1
    assert "does not match 'origin/main'" in capsys.readouterr().err


def test_main_tag_collision_local(mock_release_env: Path, mocker, capsys) -> None:
    mocker.patch("shutil.which", return_value="/usr/bin/git")

    def fake_run(cmd, **kwargs):
        if cmd == ["git", "rev-parse", "--abbrev-ref", "HEAD"]:
            return subprocess.CompletedProcess(cmd, 0, stdout="main\n")
        if cmd == ["git", "status", "--porcelain"]:
            return subprocess.CompletedProcess(cmd, 0, stdout="")
        if cmd == ["git", "fetch", "origin", "main", "--tags", "--quiet"]:
            return subprocess.CompletedProcess(cmd, 0, stdout="")
        if cmd in (["git", "rev-parse", "HEAD"], ["git", "rev-parse", "origin/main"]):
            return subprocess.CompletedProcess(cmd, 0, stdout="aaaa1111\n")
        if cmd == ["git", "tag", "-l", "v1.1.0"]:
            return subprocess.CompletedProcess(cmd, 0, stdout="v1.1.0\n")
        return subprocess.CompletedProcess(cmd, 0, stdout="")

    mocker.patch("scripts.release.run_cmd", side_effect=fake_run)
    with pytest.raises(SystemExit) as exc:
        release.main(["minor"])
    assert exc.value.code == 1
    assert "Tag 'v1.1.0' already exists locally" in capsys.readouterr().err


def test_main_tag_collision_remote(mock_release_env: Path, mocker, capsys) -> None:
    mocker.patch("shutil.which", return_value="/usr/bin/git")

    def fake_run(cmd, **kwargs):
        if cmd == ["git", "rev-parse", "--abbrev-ref", "HEAD"]:
            return subprocess.CompletedProcess(cmd, 0, stdout="main\n")
        if cmd == ["git", "status", "--porcelain"]:
            return subprocess.CompletedProcess(cmd, 0, stdout="")
        if cmd == ["git", "fetch", "origin", "main", "--tags", "--quiet"]:
            return subprocess.CompletedProcess(cmd, 0, stdout="")
        if cmd in (["git", "rev-parse", "HEAD"], ["git", "rev-parse", "origin/main"]):
            return subprocess.CompletedProcess(cmd, 0, stdout="aaaa1111\n")
        if cmd == ["git", "tag", "-l", "v1.1.0"]:
            return subprocess.CompletedProcess(cmd, 0, stdout="")
        if cmd == ["git", "ls-remote", "--tags", "origin", "v1.1.0"]:
            return subprocess.CompletedProcess(cmd, 0, stdout="hash refs/tags/v1.1.0\n")
        return subprocess.CompletedProcess(cmd, 0, stdout="")

    mocker.patch("scripts.release.run_cmd", side_effect=fake_run)
    with pytest.raises(SystemExit) as exc:
        release.main(["minor"])
    assert exc.value.code == 1
    assert "Tag 'v1.1.0' already exists on remote 'origin'" in capsys.readouterr().err


def test_main_dry_run_success(mock_release_env: Path, mocker, capsys) -> None:
    mocker.patch("shutil.which", return_value="/usr/bin/git")

    def fake_run(cmd, **kwargs):
        if cmd == ["git", "rev-parse", "--abbrev-ref", "HEAD"]:
            return subprocess.CompletedProcess(cmd, 0, stdout="main\n")
        if cmd == ["git", "status", "--porcelain"]:
            return subprocess.CompletedProcess(cmd, 0, stdout="")
        if cmd == ["git", "fetch", "origin", "main", "--tags", "--quiet"]:
            return subprocess.CompletedProcess(cmd, 0, stdout="")
        if cmd in (["git", "rev-parse", "HEAD"], ["git", "rev-parse", "origin/main"]):
            return subprocess.CompletedProcess(cmd, 0, stdout="aaaa1111\n")
        return subprocess.CompletedProcess(cmd, 0, stdout="")

    mocker.patch("scripts.release.run_cmd", side_effect=fake_run)
    release.main(["minor", "--dry-run"])

    out = capsys.readouterr().out
    assert "Candidate release version: 1.1.0 (tag: v1.1.0)" in out
    assert "Pre-flight checks passed successfully" in out
    assert "[phase]   Pre-flight checks\n" in out
    assert "[1/6]     Checking tool prerequisites\n" in out
    assert "\n\n[success]" in out
    assert "\033[" not in out

    # Verify no file mutations
    doc = tomlkit.parse(mock_release_env.read_text(encoding="utf-8"))
    assert doc["project"]["version"] == "1.0.0"


def test_main_full_release_no_push(mock_release_env: Path, mocker, capsys) -> None:
    mocker.patch("shutil.which", return_value="/usr/bin/git")
    executed_cmds = []

    def fake_run(cmd, **kwargs):
        executed_cmds.append(cmd)
        if cmd == ["git", "rev-parse", "--abbrev-ref", "HEAD"]:
            return subprocess.CompletedProcess(cmd, 0, stdout="main\n")
        if cmd == ["git", "status", "--porcelain"]:
            return subprocess.CompletedProcess(cmd, 0, stdout="")
        if cmd == ["git", "fetch", "origin", "main", "--tags", "--quiet"]:
            return subprocess.CompletedProcess(cmd, 0, stdout="")
        if cmd in (["git", "rev-parse", "HEAD"], ["git", "rev-parse", "origin/main"]):
            return subprocess.CompletedProcess(cmd, 0, stdout="aaaa1111\n")
        return subprocess.CompletedProcess(cmd, 0, stdout="")

    mocker.patch("scripts.release.run_cmd", side_effect=fake_run)

    release.main(["minor", "--no-push"])

    # Verify pyproject.toml was mutated
    doc = tomlkit.parse(mock_release_env.read_text(encoding="utf-8"))
    assert doc["project"]["version"] == "1.1.0"

    # Verify git actions
    assert ["uv", "lock"] in executed_cmds
    # No uv.lock exists in this fixture, so only pyproject.toml is staged
    assert ["git", "add", "pyproject.toml"] in executed_cmds
    assert ["git", "commit", "-m", "chore: bump version to 1.1.0"] in executed_cmds
    assert [
        "git",
        "tag",
        "-a",
        "v1.1.0",
        "-m",
        "Bump version to v1.1.0",
    ] in executed_cmds
    assert not any("push" in cmd for cmd in executed_cmds)
    out = capsys.readouterr().out
    assert "\n\n[phase]   Executing release v1.1.0\n" in out
    assert "[5/5]     Skipping push" in out
    assert "[success] Release v1.1.0 created locally; push skipped." in out
    assert "\033[" not in out


def test_main_rollback_on_failure(mock_release_env: Path, mocker, capsys) -> None:
    mocker.patch("shutil.which", return_value="/usr/bin/git")
    executed_cmds = []

    def fake_run(cmd, **kwargs):
        executed_cmds.append(cmd)
        if cmd == ["git", "rev-parse", "--abbrev-ref", "HEAD"]:
            return subprocess.CompletedProcess(cmd, 0, stdout="main\n")
        if cmd == ["git", "status", "--porcelain"]:
            return subprocess.CompletedProcess(cmd, 0, stdout="")
        if cmd == ["git", "fetch", "origin", "main", "--tags", "--quiet"]:
            return subprocess.CompletedProcess(cmd, 0, stdout="")
        if cmd in (["git", "rev-parse", "HEAD"], ["git", "rev-parse", "origin/main"]):
            return subprocess.CompletedProcess(cmd, 0, stdout="aaaa1111\n")
        if cmd == ["git", "commit", "-m", "chore: bump version to 1.1.0"]:
            raise subprocess.CalledProcessError(1, cmd, stderr="Pre-commit hook failed")
        return subprocess.CompletedProcess(cmd, 0, stdout="")

    mocker.patch("scripts.release.run_cmd", side_effect=fake_run)

    with pytest.raises(SystemExit) as exc:
        release.main(["minor"])

    assert exc.value.code == 1
    err = capsys.readouterr().err
    assert "Rolling back local mutations" in err
    assert ["git", "reset", "--hard", "--quiet", "aaaa1111"] in executed_cmds
    assert "Rollback complete" in err
    doc = tomlkit.parse(mock_release_env.read_text(encoding="utf-8"))
    assert doc["project"]["version"] == "1.0.0"


def test_main_rollback_reports_failures(mock_release_env: Path, mocker, capsys) -> None:
    mocker.patch("shutil.which", return_value="/usr/bin/git")

    def fake_run(cmd, **kwargs):
        if cmd == ["git", "rev-parse", "--abbrev-ref", "HEAD"]:
            return subprocess.CompletedProcess(cmd, 0, stdout="main\n")
        if cmd in (["git", "rev-parse", "HEAD"], ["git", "rev-parse", "origin/main"]):
            return subprocess.CompletedProcess(cmd, 0, stdout="aaaa1111\n")
        if cmd[:2] == ["git", "push"]:
            raise subprocess.CalledProcessError(1, cmd)
        if cmd[:3] in (["git", "tag", "-d"], ["git", "reset", "--hard"]):
            return subprocess.CompletedProcess(cmd, 1, stdout="")
        return subprocess.CompletedProcess(cmd, 0, stdout="")

    mocker.patch("scripts.release.run_cmd", side_effect=fake_run)

    with pytest.raises(SystemExit):
        release.main(["minor"])

    err = capsys.readouterr().err
    assert "Rollback incomplete. Could not: delete tag v1.1.0; reset to aaaa1111" in err
    assert "Rollback complete" not in err


def test_detect_project_single_crate_cargo(tmp_path: Path) -> None:
    (tmp_path / "Cargo.toml").write_text(
        '[package]\nname = "demo"\nversion = "0.1.4"\n', encoding="utf-8"
    )
    manifest = release.detect_project(tmp_path)
    assert manifest.kind == "cargo"
    assert manifest.manifest_path == Path("Cargo.toml")
    assert manifest.lock_path == Path("Cargo.lock")
    assert manifest.lock_tool == "cargo"
    assert manifest.version_keys == ("package", "version")


def test_detect_project_cargo_workspace(tmp_path: Path) -> None:
    (tmp_path / "Cargo.toml").write_text(
        '[workspace]\nmembers = ["crates/*"]\n\n[workspace.package]\nversion = "0.3.0"\n',
        encoding="utf-8",
    )
    manifest = release.detect_project(tmp_path)
    assert manifest.kind == "cargo"
    assert manifest.version_keys == ("workspace", "package", "version")


def test_detect_project_hybrid_maturin_uses_cargo(tmp_path: Path) -> None:
    (tmp_path / "pyproject.toml").write_text(
        '[project]\nname = "dark-matter-cli"\ndynamic = ["version"]\n',
        encoding="utf-8",
    )
    (tmp_path / "Cargo.toml").write_text(
        '[package]\nname = "dark-matter"\nversion = "0.1.4"\n', encoding="utf-8"
    )
    manifest = release.detect_project(tmp_path)
    assert manifest.kind == "cargo"
    assert manifest.manifest_path == Path("Cargo.toml")
    assert manifest.version_keys == ("package", "version")


def test_detect_project_missing_manifest_exits(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    monkeypatch.chdir(tmp_path)
    with pytest.raises(SystemExit) as exc:
        release.main(["patch"])
    assert exc.value.code == 1
    assert "Neither pyproject.toml nor Cargo.toml found" in capsys.readouterr().err


def test_detect_project_pyproject_without_version_falls_back(tmp_path: Path) -> None:
    (tmp_path / "pyproject.toml").write_text(
        '[project]\nname = "broken"\n', encoding="utf-8"
    )
    manifest = release.detect_project(tmp_path)
    assert manifest.kind == "python"
    assert manifest.manifest_path == Path("pyproject.toml")


def test_main_cargo_release_no_push(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mocker, capsys
) -> None:
    cargo = tmp_path / "Cargo.toml"
    cargo.write_text('[package]\nname = "demo"\nversion = "0.1.4"\n', encoding="utf-8")
    cargo_lock = tmp_path / "Cargo.lock"
    cargo_lock.write_text("# lock\n", encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    mocker.patch("shutil.which", return_value="/usr/bin/tool")
    executed_cmds = []

    def fake_run(cmd, **kwargs):
        executed_cmds.append(cmd)
        if cmd == ["git", "rev-parse", "--abbrev-ref", "HEAD"]:
            return subprocess.CompletedProcess(cmd, 0, stdout="main\n")
        if cmd in (["git", "rev-parse", "HEAD"], ["git", "rev-parse", "origin/main"]):
            return subprocess.CompletedProcess(cmd, 0, stdout="aaaa1111\n")
        if cmd == ["git", "check-ignore", "-q", "Cargo.lock"]:
            return subprocess.CompletedProcess(cmd, 1, stdout="")
        return subprocess.CompletedProcess(cmd, 0, stdout="")

    mocker.patch("scripts.release.run_cmd", side_effect=fake_run)

    release.main(["minor", "--no-push"])

    doc = tomlkit.parse(cargo.read_text(encoding="utf-8"))
    assert doc["package"]["version"] == "0.2.0"
    fetch_cmd = ["cargo", "fetch", "--locked", "--quiet"]
    update_cmd = ["cargo", "update", "--workspace", "--offline", "--quiet"]
    assert fetch_cmd in executed_cmds
    assert update_cmd in executed_cmds
    assert executed_cmds.index(fetch_cmd) < executed_cmds.index(update_cmd)
    assert ["git", "add", "Cargo.toml", "Cargo.lock"] in executed_cmds
    assert ["git", "commit", "-m", "chore: bump version to 0.2.0"] in executed_cmds
    assert "Release v0.2.0 created locally; push skipped." in capsys.readouterr().out


def test_main_cargo_prefetch_failure_exits_before_mutation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mocker, capsys
) -> None:
    cargo = tmp_path / "Cargo.toml"
    cargo.write_text('[package]\nname = "demo"\nversion = "0.1.4"\n', encoding="utf-8")
    (tmp_path / "Cargo.lock").write_text("# lock\n", encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    mocker.patch("shutil.which", return_value="/usr/bin/tool")

    def fake_run(cmd, **kwargs):
        if cmd == ["git", "rev-parse", "--abbrev-ref", "HEAD"]:
            return subprocess.CompletedProcess(cmd, 0, stdout="main\n")
        if cmd in (["git", "rev-parse", "HEAD"], ["git", "rev-parse", "origin/main"]):
            return subprocess.CompletedProcess(cmd, 0, stdout="aaaa1111\n")
        if cmd == ["cargo", "fetch", "--locked", "--quiet"]:
            raise subprocess.CalledProcessError(101, cmd)
        return subprocess.CompletedProcess(cmd, 0, stdout="")

    mocker.patch("scripts.release.run_cmd", side_effect=fake_run)

    with pytest.raises(SystemExit) as exc:
        release.main(["patch", "--no-push"])

    assert exc.value.code == 1
    assert "Failed to fetch locked dependencies" in capsys.readouterr().err
    doc = tomlkit.parse(cargo.read_text(encoding="utf-8"))
    assert doc["package"]["version"] == "0.1.4"


def test_main_cargo_workspace_release_no_push(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mocker
) -> None:
    cargo = tmp_path / "Cargo.toml"
    cargo.write_text(
        '[workspace]\nmembers = []\n\n[workspace.package]\nversion = "1.2.3"\n',
        encoding="utf-8",
    )
    monkeypatch.chdir(tmp_path)
    mocker.patch("shutil.which", return_value="/usr/bin/tool")
    executed_cmds = []

    def fake_run(cmd, **kwargs):
        executed_cmds.append(cmd)
        if cmd == ["git", "rev-parse", "--abbrev-ref", "HEAD"]:
            return subprocess.CompletedProcess(cmd, 0, stdout="main\n")
        if cmd in (["git", "rev-parse", "HEAD"], ["git", "rev-parse", "origin/main"]):
            return subprocess.CompletedProcess(cmd, 0, stdout="aaaa1111\n")
        return subprocess.CompletedProcess(cmd, 0, stdout="")

    mocker.patch("scripts.release.run_cmd", side_effect=fake_run)

    release.main(["patch", "--no-push"])

    assert ["cargo", "fetch", "--locked", "--quiet"] not in executed_cmds
    doc = tomlkit.parse(cargo.read_text(encoding="utf-8"))
    assert doc["workspace"]["package"]["version"] == "1.2.4"
