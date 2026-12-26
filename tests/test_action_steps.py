"""Run the composite actions' inline bash steps with stubbed tools."""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

from scripts import prune_rust_caches as prune
from tests.action_harness import ACTIONS_DIR, StepResult, parse_outputs, run_step

pytestmark = pytest.mark.skipif(
    os.name == "nt", reason="runs action steps under a POSIX bash"
)


def test_parse_outputs_reads_single_and_multiline_values() -> None:
    text = "a=1\nlist<<__X__\n/x/one\n/x/two\n__X__\nempty=\nb=has=equals\n"
    assert parse_outputs(text) == {
        "a": "1",
        "list": "/x/one\n/x/two",
        "empty": "",
        "b": "has=equals",
    }


def test_no_action_script_expands_expressions_inline() -> None:
    """Inputs reach scripts through env:, which keeps them injection-safe and runnable here."""
    offenders = []
    for path in sorted(ACTIONS_DIR.glob("*/action.yml")):
        for step in yaml.safe_load(path.read_text(encoding="utf-8"))["runs"]["steps"]:
            if "${{" in step.get("run", ""):
                offenders.append(f"{path.parent.name}: {step.get('name')}")
    assert offenders == []


# --- build-rust-binary: toolchain choice -----------------------------------


@pytest.mark.parametrize(
    ("machine", "target", "toolchain", "cross"),
    [
        ("arm64", "x86_64-apple-darwin", "1.100.0", "true"),
        ("arm64", "aarch64-apple-darwin", "1.100.0-aarch64-apple-darwin", "false"),
        ("x86_64", "x86_64-apple-darwin", "1.100.0-x86_64-apple-darwin", "false"),
        (
            "aarch64",
            "aarch64-pc-windows-msvc",
            "1.100.0-aarch64-pc-windows-msvc",
            "false",
        ),
    ],
)
def test_build_rust_binary_cross_compiles_only_intel_mac_on_apple_silicon(
    tmp_path: Path, machine: str, target: str, toolchain: str, cross: str
) -> None:
    result = run_step(
        "build-rust-binary",
        "toolchain",
        tmp_path,
        env={"TARGET": target, "TOOLCHAIN": "1.100.0"},
        stubs={"uname": f"echo {machine}"},
    )
    assert result.returncode == 0, result.stderr
    assert result.outputs == {"toolchain": toolchain, "cross": cross}


# --- build-python-dist: maturin target -------------------------------------


@pytest.mark.parametrize(
    ("target", "maturin_target", "manylinux"),
    [
        ("x86_64-unknown-linux-gnu", "x86_64", "auto"),
        ("aarch64-unknown-linux-gnu", "aarch64", "auto"),
        ("aarch64-apple-darwin", "aarch64-apple-darwin", "off"),
        ("x86_64-pc-windows-msvc", "x86_64-pc-windows-msvc", "off"),
        ("x86_64-unknown-linux-musl", "x86_64-unknown-linux-musl", "off"),
    ],
)
def test_build_python_dist_maps_targets_for_maturin(
    tmp_path: Path, target: str, maturin_target: str, manylinux: str
) -> None:
    result = run_step(
        "build-python-dist",
        "target",
        tmp_path,
        env={"TARGET": target, "TOOLCHAIN": "1.100.0"},
    )
    assert result.returncode == 0, result.stderr
    assert result.outputs == {"target": maturin_target, "manylinux": manylinux}


def test_build_python_dist_needs_a_toolchain_for_wheels_only(tmp_path: Path) -> None:
    wheel = run_step(
        "build-python-dist",
        "target",
        tmp_path / "wheel",
        env={"TARGET": "aarch64-apple-darwin"},
    )
    assert wheel.returncode == 1
    assert "Set toolchain" in wheel.stdout
    sdist = run_step(
        "build-python-dist", "target", tmp_path / "sdist", env={"TARGET": "sdist"}
    )
    assert sdist.returncode == 0, sdist.stderr


# --- rust-cache: save policy -----------------------------------------------


@pytest.mark.parametrize(
    ("save", "ref", "expected"),
    [
        ("true", "refs/pull/7/merge", "true"),
        ("false", "refs/heads/main", "false"),
        ("auto", "refs/heads/main", "true"),
        ("auto", "refs/heads/feature", "false"),
        ("auto", "refs/pull/7/merge", "false"),
    ],
)
def test_rust_cache_saves_only_on_the_default_branch_by_default(
    tmp_path: Path, save: str, ref: str, expected: str
) -> None:
    result = run_step(
        "rust-cache",
        "policy",
        tmp_path,
        env={"SAVE": save, "DEFAULT_BRANCH": "main", "GITHUB_REF": ref},
        stubs={"gh": "exit 99"},
    )
    assert result.returncode == 0, result.stderr
    assert result.outputs == {"save": expected}
    assert "gh" not in result.calls


def test_rust_cache_asks_the_api_for_the_default_branch_on_scheduled_runs(
    tmp_path: Path,
) -> None:
    result = run_step(
        "rust-cache",
        "policy",
        tmp_path,
        env={"SAVE": "auto", "GITHUB_REF": "refs/heads/trunk"},
        stubs={"gh": "echo trunk"},
    )
    assert result.returncode == 0, result.stderr
    assert result.outputs == {"save": "true"}
    assert result.calls["gh"] == ["api repos/owner/repo --jq .default_branch"]


def test_rust_cache_rejects_an_unknown_save_value(tmp_path: Path) -> None:
    result = run_step("rust-cache", "policy", tmp_path, env={"SAVE": "yes"})
    assert result.returncode == 1
    assert "save must be auto, true or false, not 'yes'" in result.stdout


# --- macos-rust-cache-finish: save policy ----------------------------------


@pytest.mark.parametrize(
    ("env", "expected"),
    [
        ({"SAVE": "auto", "DEFAULT_BRANCH": "main"}, "true"),
        ({"SAVE": "auto"}, "true"),  # a scheduled run asks the API
        ({"SAVE": "auto", "GITHUB_REF": "refs/pull/7/merge"}, "false"),
        ({"SAVE": "true", "GITHUB_REF": "refs/pull/7/merge"}, "true"),
        ({"SAVE": "false"}, "false"),
        ({"SAVE": "true", "CACHE_HIT": "true"}, "false"),
        ({"SAVE": "true", "KEY": ""}, "false"),
    ],
)
def test_macos_cache_finish_save_policy(
    tmp_path: Path, env: dict[str, str], expected: str
) -> None:
    result = run_step(
        "macos-rust-cache-finish",
        "policy",
        tmp_path,
        env={"KEY": "k", "CACHE_HIT": "false", **env},
        stubs={"gh": "echo main"},
    )
    assert result.returncode == 0, result.stderr
    assert result.outputs == {"save": expected}


def test_macos_cache_finish_rejects_an_unknown_save_value(tmp_path: Path) -> None:
    result = run_step("macos-rust-cache-finish", "policy", tmp_path, env={"SAVE": "y"})
    assert result.returncode == 1
    assert "save must be auto, true or false, not 'y'" in result.stdout


# --- verify-release: version, notes and prerelease -------------------------

# Stands in for `uv run --no-project tauri_release.py ... <command> [args]`.
_UV_STUB = """
args=("$@")
for ((i = 0; i < ${#args[@]}; i++)); do
  case "${args[i]}" in
    version) echo "$STUB_VERSION"; exit 0 ;;
    check) echo "$STUB_VERSION"; exit 0 ;;
    notes) echo "notes for ${args[i+1]}"; exit 0 ;;
  esac
done
exit 2
"""

_UVX_STUB = """
out=""
args=("$@")
for ((i = 0; i < ${#args[@]}; i++)); do
  if [[ "${args[i]}" == "--output" ]]; then out="${args[i+1]}"; fi
done
echo "cliff notes" > "$out"
"""


def _verify(
    tmp_path: Path, *, dry_run: str, notes_source: str, version: str = "1.4.0"
) -> tuple[StepResult, Path]:
    notes = tmp_path / "notes.md"
    result = run_step(
        "verify-release",
        "verify",
        tmp_path,
        env={
            "DRY_RUN": dry_run,
            "TAG": f"v{version}",
            "NOTES_PATH": str(notes),
            "CARGO_TOML": "Cargo.toml",
            "CHANGELOG": "CHANGELOG.md",
            "NOTES_SOURCE": notes_source,
            "STUB_VERSION": version,
        },
        stubs={"uv": _UV_STUB, "uvx": _UVX_STUB},
    )
    return result, notes


def test_verify_release_checks_the_tag_and_takes_changelog_notes(
    tmp_path: Path,
) -> None:
    result, notes = _verify(tmp_path, dry_run="false", notes_source="changelog")
    assert result.returncode == 0, result.stderr
    assert result.outputs == {"version": "1.4.0", "prerelease": "false"}
    uv_calls = result.calls["uv"]
    assert uv_calls[0].endswith("check v1.4.0")
    assert "--skip-notes" not in uv_calls[0]
    assert uv_calls[1].endswith("notes 1.4.0")
    assert notes.read_text() == "notes for 1.4.0\n"
    assert "scripts/tauri_release.py" in uv_calls[0]


def test_verify_release_dry_run_takes_unreleased_notes(tmp_path: Path) -> None:
    result, notes = _verify(tmp_path, dry_run="true", notes_source="changelog")
    assert result.returncode == 0, result.stderr
    assert result.calls["uv"][0].endswith(" version")
    assert notes.read_text() == "notes for Unreleased\n"
    assert "Dry run of 1.4.0" in result.stdout


@pytest.mark.parametrize(
    ("dry_run", "flag"),
    [("false", "--latest --use-branch-tags"), ("true", "--unreleased")],
)
def test_verify_release_git_cliff_skips_changelog_notes(
    tmp_path: Path, dry_run: str, flag: str
) -> None:
    result, notes = _verify(tmp_path, dry_run=dry_run, notes_source="git-cliff")
    assert result.returncode == 0, result.stderr
    if dry_run == "false":
        assert result.calls["uv"][0].endswith("check --skip-notes v1.4.0")
    assert len(result.calls["uv"]) == 1
    (cliff,) = result.calls["uvx"]
    assert cliff.startswith("git-cliff@")
    assert cliff.endswith(flag)
    assert notes.read_text() == "cliff notes\n"


@pytest.mark.parametrize(
    ("version", "prerelease"),
    [("2.0.0-rc.1", "true"), ("2.0.0", "false"), ("0.1.0-beta", "true")],
)
def test_verify_release_flags_prereleases(
    tmp_path: Path, version: str, prerelease: str
) -> None:
    result, _ = _verify(
        tmp_path, dry_run="false", notes_source="changelog", version=version
    )
    assert result.outputs["prerelease"] == prerelease


def test_verify_release_rejects_an_unknown_notes_source(tmp_path: Path) -> None:
    result, _ = _verify(tmp_path, dry_run="false", notes_source="github")
    assert result.returncode == 1
    assert "notes_source must be changelog or git-cliff" in result.stdout


# --- create-draft-release: file check wiring ---------------------------------


def test_create_draft_release_file_step_writes_outputs_and_summary(
    tmp_path: Path,
) -> None:
    release = tmp_path / "release"
    release.mkdir()
    (release / "notes.md").write_text("notes")
    (release / "tool.tar.gz").write_text("data")
    (release / "tool.tar.gz.sha256").write_text("hash")
    result = run_step(
        "create-draft-release",
        "files",
        tmp_path,
        env={"FILES": "tool.tar.gz*\n", "NOTES_FILE": "notes.md"},
        cwd=release,
    )
    assert result.returncode == 0, result.stderr
    assert Path(result.outputs["list"]).read_text().splitlines() == [
        "tool.tar.gz",
        "tool.tar.gz.sha256",
    ]
    assert result.outputs["subjects"] == str((release / "tool.tar.gz").resolve())
    assert "- `tool.tar.gz` (4 bytes)" in result.summary


def test_create_draft_release_file_step_fails_on_a_missing_file(tmp_path: Path) -> None:
    (tmp_path / "notes.md").write_text("notes")
    result = run_step(
        "create-draft-release",
        "files",
        tmp_path,
        env={"FILES": "*.zip", "NOTES_FILE": "notes.md"},
        cwd=tmp_path,
    )
    assert result.returncode == 1
    assert "::error::No release file matches *.zip" in result.stderr


# --- macos-rust-cache: keys the pruner can group ---------------------------


def test_create_draft_release_rerun_removes_only_stale_assets(tmp_path: Path) -> None:
    files = tmp_path / "files.txt"
    files.write_text("dist/new.tar.gz\nkept.zip\n")
    result = run_step(
        "create-draft-release",
        "draft",
        tmp_path,
        env={"TAG": "v1.0.0", "NOTES_FILE": "notes.md", "LIST": str(files)},
        stubs={
            "gh": """case "$*" in
  *isDraft*) echo true ;;
  *assets*) printf 'old name.tar.gz\\nkept.zip\\n' ;;
esac"""
        },
    )
    assert result.returncode == 0, result.stderr
    assert result.calls["gh"][2:] == [
        "release delete-asset v1.0.0 old name.tar.gz --yes",
        "release upload v1.0.0 --clobber dist/new.tar.gz kept.zip",
        "release edit v1.0.0 --title v1.0.0 --notes-file notes.md",
    ]


def _macos_cache_key(
    tmp_path: Path, *, image: str, rust: str, job: str = "build"
) -> dict[str, str]:
    repo = tmp_path / f"repo-{image}-{rust}-{job}"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    (repo / "Cargo.lock").write_text("version = 4\n")
    subprocess.run(["git", "-C", str(repo), "add", "Cargo.lock"], check=True)
    subprocess.run(
        [
            "git",
            "-C",
            str(repo),
            "-c",
            "user.name=t",
            "-c",
            "user.email=t@t",
            "commit",
            "-qm",
            "init",
        ],
        check=True,
    )
    result = run_step(
        "macos-rust-cache",
        "key",
        tmp_path / f"run-{image}-{rust}-{job}",
        env={
            "RUST_VERSION": rust,
            "RUST_TARGET": "aarch64-apple-darwin",
            "GITHUB_JOB": job,
            "ImageVersion": image,
        },
        cwd=repo,
    )
    assert result.returncode == 0, result.stderr
    # The action's key output is prefix + tree.
    return {**result.outputs, "key": result.outputs["prefix"] + result.outputs["tree"]}


def test_macos_cache_keys_group_by_toolchain_across_runner_images(
    tmp_path: Path,
) -> None:
    old = _macos_cache_key(tmp_path, image="20261201.1", rust="1.100.0")
    new = _macos_cache_key(tmp_path, image="20261208.2", rust="1.100.0")
    assert (
        prune.group_of(old["key"])
        == prune.group_of(new["key"])
        == old["toolchain"].rstrip("-")
    )
    # Restoring falls back from the exact key to the same toolchain on any image.
    assert new["key"].startswith(new["prefix"])
    assert new["prefix"].startswith(new["environment"])
    assert new["environment"].startswith(new["toolchain"])


def test_macos_cache_keys_for_another_toolchain_or_job_are_kept_apart(
    tmp_path: Path,
) -> None:
    base = _macos_cache_key(tmp_path, image="20261201.1", rust="1.100.0")
    toolchain = _macos_cache_key(tmp_path, image="20261201.1", rust="1.101.0")
    job = _macos_cache_key(tmp_path, image="20261201.1", rust="1.100.0", job="test")
    groups = {prune.group_of(key["key"]) for key in (base, toolchain, job)}
    assert len(groups) == 3
    assert None not in groups


# --- shellcheck on every action's bash steps -------------------------------
# actionlint runs shellcheck on workflow run: blocks but never reads action.yml.
# Steps get their variables from env:, so unassigned-variable checks don't apply.


def _bash_steps() -> list[tuple[str, str]]:
    steps = []
    for path in sorted(ACTIONS_DIR.glob("*/action.yml")):
        for index, step in enumerate(
            yaml.safe_load(path.read_text(encoding="utf-8"))["runs"]["steps"]
        ):
            if "run" in step and step.get("shell") == "bash":
                steps.append(
                    (
                        f"{path.parent.name}:{step.get('id') or step.get('name') or index}",
                        step["run"],
                    )
                )
    return steps


@pytest.mark.skipif(
    shutil.which("shellcheck") is None,
    reason="shellcheck isn't installed (uv sync installs it)",
)
@pytest.mark.parametrize(
    ("where", "script"), _bash_steps(), ids=[where for where, _ in _bash_steps()]
)
def test_action_bash_steps_pass_shellcheck(where: str, script: str) -> None:
    result = subprocess.run(
        [
            "shellcheck",
            "--shell=bash",
            "--severity=style",
            "--exclude=SC2129,SC2153,SC2154",
            "-",
        ],
        input=script,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, f"{where}:\n{result.stdout}"


# --- rust-toolchain: exact releases through rustup -------------------------

_RUSTC_VV = """rustc 1.100.0 (6b00bc388 2026-11-26)
binary: rustc
commit-hash: 6b00bc3880198600130e1cf62b8f8a93494488cc
commit-date: 2026-11-26
host: aarch64-apple-darwin
release: 1.100.0
LLVM version: 21.1.2"""

_RUST_STUBS = {
    "rustup": "exit 0",
    "rustc": f"cat <<'OUT'\n{_RUSTC_VV}\nOUT",
    "sleep": "exit 0",
}


def _toolchain(
    tmp_path: Path, toolchain: str, stubs: dict[str, str] | None = None, **env: str
):
    return run_step(
        "rust-toolchain",
        "install",
        tmp_path,
        env={"TOOLCHAIN": toolchain, **env},
        stubs={**_RUST_STUBS, **(stubs or {})},
    )


def test_rust_toolchain_installs_targets_and_components_and_sets_the_default(
    tmp_path: Path,
) -> None:
    result = _toolchain(
        tmp_path,
        "1.100.0",
        TARGETS="aarch64-apple-darwin,x86_64-apple-darwin",
        COMPONENTS="rustfmt, clippy",
    )
    assert result.returncode == 0, result.stderr
    assert result.calls["rustup"] == [
        "toolchain install 1.100.0 --target aarch64-apple-darwin --target x86_64-apple-darwin"
        " --component rustfmt --component clippy --profile minimal --no-self-update --force-non-host",
        "default 1.100.0 --force-non-host",
    ]
    # The same formula as dtolnay/rust-toolchain, so existing cache keys stay valid.
    assert result.outputs == {"cachekey": "202611266b00", "name": "1.100.0"}
    assert result.env == {
        "CARGO_HOME": f"{tmp_path}/harness-rust-toolchain-install/.cargo",
        "CARGO_INCREMENTAL": "0",
        "CARGO_TERM_COLOR": "always",
    }


def test_rust_toolchain_accepts_a_host_triple_and_keeps_preset_cargo_env(
    tmp_path: Path,
) -> None:
    result = _toolchain(
        tmp_path,
        "1.100.0-x86_64-pc-windows-msvc",
        CARGO_HOME="/opt/cargo",
        CARGO_INCREMENTAL="1",
        CARGO_TERM_COLOR="never",
    )
    assert result.returncode == 0, result.stderr
    assert result.calls["rustup"][0].startswith(
        "toolchain install 1.100.0-x86_64-pc-windows-msvc --profile minimal"
    )
    assert result.env == {}


@pytest.mark.parametrize(
    "toolchain",
    [
        "",
        "stable",
        "nightly",
        "1.100",
        "stable 2 weeks ago",
        "1.100.0; rm -rf /",
        "1.100.0-",
    ],
)
def test_rust_toolchain_requires_an_exact_release(
    tmp_path: Path, toolchain: str
) -> None:
    result = _toolchain(tmp_path, toolchain)
    assert result.returncode == 1
    assert "toolchain must be an exact release" in result.stdout
    assert "rustup" not in result.calls


def test_rust_toolchain_retries_checksum_failures_during_a_release(
    tmp_path: Path,
) -> None:
    flaky = """
count_file="$HOME/rustup-count"
count=$(( $(cat "$count_file" 2>/dev/null || echo 0) + 1 ))
echo "$count" > "$count_file"
if [[ "$1" == "toolchain" && $count -lt 3 ]]; then echo "error: checksum failed for 'rust-std'"; exit 1; fi
"""
    result = _toolchain(tmp_path, "1.100.0", stubs={"rustup": flaky})
    assert result.returncode == 0, result.stderr
    assert [call.split()[0] for call in result.calls["rustup"]] == [
        "toolchain",
        "toolchain",
        "toolchain",
        "default",
    ]
    assert result.calls["sleep"] == ["30", "30"]


def test_rust_toolchain_fails_at_once_on_other_errors(tmp_path: Path) -> None:
    result = _toolchain(
        tmp_path,
        "1.100.0",
        stubs={"rustup": 'echo "error: toolchain not found"; exit 1'},
    )
    assert result.returncode == 1
    assert result.calls["rustup"] == [result.calls["rustup"][0]]
    assert "sleep" not in result.calls


def test_rust_toolchain_installs_rustup_when_the_runner_has_none(
    tmp_path: Path,
) -> None:
    # The fake installer drops a rustup stub into $CARGO_HOME/bin, as the real one would.
    installer = """
cat <<'SCRIPT'
mkdir -p "$CARGO_HOME/bin"
cat > "$CARGO_HOME/bin/rustup" <<'STUB'
#!/usr/bin/env bash
echo "$*" >> "$HOME/installed-rustup.log"
STUB
chmod +x "$CARGO_HOME/bin/rustup"
SCRIPT
"""
    result = run_step(
        "rust-toolchain",
        "install",
        tmp_path,
        env={"TOOLCHAIN": "1.100.0", "CARGO_HOME": str(tmp_path / "cargo")},
        stubs={"curl": installer, "rustc": _RUST_STUBS["rustc"]},
        isolated_path=True,
    )
    assert result.returncode == 0, result.stderr
    assert result.calls["curl"][0].endswith("https://sh.rustup.rs")
    assert result.path == [f"{tmp_path}/cargo/bin"]
    installed = (
        (tmp_path / "harness-rust-toolchain-install" / "installed-rustup.log")
        .read_text()
        .splitlines()
    )
    assert installed[0].startswith("toolchain install 1.100.0")
    assert installed[1] == "default 1.100.0 --force-non-host"
