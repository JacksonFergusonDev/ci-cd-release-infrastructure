"""Unit and git integration tests for scripts/tauri_release.py."""

import datetime
import json
import subprocess
from pathlib import Path

import pytest

from scripts import tauri_release as rel


def _write_repo(
    root: Path,
    *,
    version: str = "0.1.0",
    changelog: str | None = None,
    product_name: str = "Overtone",
) -> rel.ReleasePaths:
    (root / "Cargo.toml").write_text(
        f'[workspace]\n[workspace.package]\nversion = "{version}"\n',
        encoding="utf-8",
    )
    (root / "Cargo.lock").write_text("# lockfile\n", encoding="utf-8")
    pkg = root / "app/package.json"
    pkg.parent.mkdir(parents=True, exist_ok=True)
    pkg.write_text(
        json.dumps({"name": "overtone-app", "version": version}, indent=2) + "\n",
        encoding="utf-8",
    )
    tauri = root / "app/src-tauri/tauri.conf.json"
    tauri.parent.mkdir(parents=True, exist_ok=True)
    tauri.write_text(
        json.dumps({"productName": product_name, "version": version}, indent=2) + "\n",
        encoding="utf-8",
    )
    cl = root / "CHANGELOG.md"
    cl.write_text(
        changelog
        if changelog is not None
        else "# Changelog\n\n## Unreleased\n\n- Added a feature.\n",
        encoding="utf-8",
    )
    return rel.ReleasePaths.from_args(root)


def _init_git_pair(
    tmp_path: Path, **repo_kwargs
) -> tuple[Path, Path, rel.ReleasePaths]:
    remote = tmp_path / "remote.git"
    subprocess.run(["git", "init", "--bare", "-q", str(remote)], check=True)
    work = tmp_path / "work"
    work.mkdir()
    subprocess.run(["git", "init", "-q", "-b", "main"], cwd=work, check=True)
    subprocess.run(["git", "config", "user.name", "Test"], cwd=work, check=True)
    subprocess.run(
        ["git", "config", "user.email", "test@example.com"], cwd=work, check=True
    )
    paths = _write_repo(work, **repo_kwargs)
    subprocess.run(["git", "add", "."], cwd=work, check=True)
    subprocess.run(
        ["git", "commit", "-q", "-m", "chore: initial"], cwd=work, check=True
    )
    subprocess.run(
        ["git", "remote", "add", "origin", str(remote)], cwd=work, check=True
    )
    subprocess.run(["git", "push", "-q", "-u", "origin", "main"], cwd=work, check=True)
    return work, remote, paths


def test_version_and_mismatch_detection(tmp_path: Path) -> None:
    paths = _write_repo(tmp_path, version="0.2.0")
    assert rel.current_version(paths) == "0.2.0"

    assert paths.package_json is not None
    rel.set_json_version(paths.package_json, "0.3.0")
    with pytest.raises(rel.ReleaseError, match="disagree"):
        rel.current_version(paths)


@pytest.mark.parametrize(
    ("current", "spec", "expected"),
    [
        ("0.1.0", "0.2.0", "0.2.0"),
        ("0.1.0", "0.2.0-beta.1", "0.2.0-beta.1"),
        ("0.1.0", "patch", "0.1.1"),
        ("0.1.0", "minor", "0.2.0"),
        ("0.1.0", "major", "1.0.0"),
        ("1.2.3-rc.1", "patch", "1.2.3"),
        ("1.2.3-rc.1", "minor", "1.3.0"),
        ("1.3.0-rc.1", "minor", "1.3.0"),
        ("1.3.0-rc.1", "major", "2.0.0"),
        ("2.0.0-rc.1", "major", "2.0.0"),
        ("2.0.0-rc.1", "minor", "2.0.0"),
    ],
)
def test_resolve_version(
    tmp_path: Path, current: str, spec: str, expected: str
) -> None:
    paths = _write_repo(tmp_path, version=current)
    assert rel.resolve_version(spec, paths) == expected


def test_resolve_version_rejects_invalid(tmp_path: Path) -> None:
    paths = _write_repo(tmp_path, version="0.1.0")
    with pytest.raises(rel.ReleaseError, match="isn't a version"):
        rel.resolve_version("not-a-version", paths)


def test_bump_check_and_notes(tmp_path: Path) -> None:
    paths = _write_repo(tmp_path, version="0.1.0")
    rel.bump("0.2.0", paths, today=datetime.date(2026, 11, 29))

    assert rel.current_version(paths) == "0.2.0"
    assert rel.check("v0.2.0", paths) == "0.2.0"
    assert rel.notes("0.2.0", paths) == "- Added a feature."
    assert "## 0.2.0 (2026-11-29)" in paths.changelog.read_text(encoding="utf-8")

    with pytest.raises(rel.ReleaseError, match="already has a section"):
        rel.bump("0.2.0", paths)


def test_bump_rejects_empty_unreleased(tmp_path: Path) -> None:
    paths = _write_repo(
        tmp_path,
        changelog="# Changelog\n\n## Unreleased\n\n## 0.1.0 (2026-11-01)\n\n- Init.\n",
    )
    with pytest.raises(rel.ReleaseError, match="Unreleased section is empty"):
        rel.bump("0.2.0", paths)


def test_check_errors(tmp_path: Path) -> None:
    paths = _write_repo(tmp_path, version="0.1.0")
    with pytest.raises(rel.ReleaseError, match="isn't a release tag"):
        rel.check("0.1.0", paths)
    with pytest.raises(rel.ReleaseError, match="doesn't match"):
        rel.check("v0.2.0", paths)
    with pytest.raises(rel.ReleaseError, match="has no section"):
        rel.check("v0.1.0", paths)


def test_check_skip_notes_needs_only_manifests(tmp_path: Path) -> None:
    paths = rel.ReleasePaths.from_args(
        _write_repo(tmp_path, version="0.1.0").root,
        package_json="",
        tauri_conf="",
    )
    paths.changelog.unlink()
    assert rel.check("v0.1.0", paths, require_notes=False) == "0.1.0"
    with pytest.raises(rel.ReleaseError, match="doesn't match"):
        rel.check("v0.2.0", paths, require_notes=False)
    assert (
        rel.main(
            [
                "--root",
                str(tmp_path),
                "--package-json",
                "",
                "--tauri-conf",
                "",
                "check",
                "--skip-notes",
                "v0.1.0",
            ]
        )
        == 0
    )


def test_missing_manifest_version_fields(tmp_path: Path) -> None:
    paths = _write_repo(tmp_path)
    paths.cargo_toml.write_text("[workspace]\n", encoding="utf-8")
    with pytest.raises(rel.ReleaseError, match=r"Cargo\.toml has no version"):
        rel.versions(paths)

    paths = _write_repo(tmp_path)
    assert paths.package_json is not None
    paths.package_json.write_text('{"name": "x"}\n', encoding="utf-8")
    with pytest.raises(rel.ReleaseError, match="no string top-level version"):
        rel.versions(paths)
    with pytest.raises(rel.ReleaseError, match="no top-level version"):
        rel.set_json_version(paths.package_json, "1.0.0")


def test_release_end_to_end_and_dry_run(tmp_path: Path) -> None:
    work, remote, paths = _init_git_pair(tmp_path, version="0.1.0")
    head_before = rel.git(work, "rev-parse", "HEAD")

    rel.release("0.2.0", paths, dry_run=True, lock_update=())
    assert rel.git(work, "rev-parse", "HEAD") == head_before
    assert rel.current_version(paths) == "0.1.0"

    released = rel.release(
        "0.2.0",
        paths,
        pre_flight=["true"],
        lock_update=(),
    )
    assert released == "0.2.0"
    assert rel.current_version(paths) == "0.2.0"
    assert rel.git(work, "tag", "--list", "v0.2.0") == "v0.2.0"
    assert "v0.2.0" in rel.git(work, "ls-remote", "--tags", str(remote), "v0.2.0")
    assert "Overtone 0.2.0" in rel.git(work, "tag", "-n", "v0.2.0")


def test_release_no_push_and_rollback(tmp_path: Path) -> None:
    work, _remote, paths = _init_git_pair(tmp_path, version="0.1.0")
    head_before = rel.git(work, "rev-parse", "HEAD")

    with pytest.raises(subprocess.CalledProcessError):
        rel.release("0.2.0", paths, lock_update=("false",))
    assert rel.git(work, "rev-parse", "HEAD") == head_before
    assert rel.current_version(paths) == "0.1.0"
    assert rel.git(work, "tag", "--list", "v0.2.0") == ""

    rel.release("0.2.0", paths, push=False, lock_update=())
    assert rel.git(work, "tag", "--list", "v0.2.0") == "v0.2.0"
    assert rel.git(work, "ls-remote", "--tags", "origin", "v0.2.0") == ""


def test_preflight_guards(tmp_path: Path) -> None:
    work, _remote, paths = _init_git_pair(tmp_path, version="0.1.0")

    # Dirty tree
    (work / "dirty.txt").write_text("x", encoding="utf-8")
    with pytest.raises(rel.ReleaseError, match="Commit or stash"):
        rel.preflight("0.2.0", paths, "main", "origin")
    (work / "dirty.txt").unlink()

    # Wrong branch
    rel.git(work, "checkout", "-q", "-b", "feature")
    with pytest.raises(rel.ReleaseError, match="Release from main"):
        rel.preflight("0.2.0", paths, "main", "origin")
    rel.git(work, "checkout", "-q", "main")

    # Local tag collision
    rel.git(work, "tag", "v0.2.0")
    with pytest.raises(rel.ReleaseError, match="already exists here"):
        rel.preflight("0.2.0", paths, "main", "origin")
    rel.git(work, "tag", "-d", "v0.2.0")

    # Ahead of origin
    (work / "extra.txt").write_text("x", encoding="utf-8")
    rel.git(work, "add", "extra.txt")
    rel.git(work, "commit", "-q", "-m", "chore: extra")
    with pytest.raises(rel.ReleaseError, match="doesn't match origin/main"):
        rel.preflight("0.2.0", paths, "main", "origin")


def test_preflight_command_failure(tmp_path: Path) -> None:
    _work, _remote, paths = _init_git_pair(tmp_path, version="0.1.0")
    with pytest.raises(rel.ReleaseError, match="false failed"):
        rel.release("0.2.0", paths, pre_flight=["false"], lock_update=())


@pytest.mark.parametrize(
    "command",
    ["echo edited >> CHANGELOG.md", "git commit -q --allow-empty -m 'chore: x'"],
)
def test_release_stops_if_the_repository_changes_during_preflight(
    tmp_path: Path, command: str
) -> None:
    work, _remote, paths = _init_git_pair(tmp_path, version="0.1.0")
    with pytest.raises(rel.ReleaseError, match="repository changed"):
        rel.release("0.2.0", paths, pre_flight=[command], lock_update=())
    # Nothing was rolled back, so the change is still there.
    if "CHANGELOG" in command:
        assert "edited" in paths.changelog.read_text(encoding="utf-8")
    assert rel.git(work, "tag", "--list", "v0.2.0") == ""


def test_cli_subcommands(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    _write_repo(tmp_path, version="0.1.0")
    root = str(tmp_path)

    assert rel.main(["--root", root, "version"]) == 0
    assert capsys.readouterr().out.strip() == "0.1.0"

    assert rel.main(["--root", root, "notes", "Unreleased"]) == 0
    assert "Added a feature." in capsys.readouterr().out

    assert rel.main(["--root", root, "bump", "0.2.0"]) == 0
    assert rel.main(["--root", root, "check", "v0.2.0"]) == 0
    assert capsys.readouterr().out.strip() == "0.2.0"

    assert rel.main(["--root", root, "notes", "v9.9.9"]) == 1
    assert "no section" in capsys.readouterr().err
