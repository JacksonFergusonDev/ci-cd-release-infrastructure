"""Unit tests for scripts/rust_release_matrix.py."""

import json

import pytest

from scripts import rust_release_matrix as m


def test_parse_targets_accepts_commas_newlines_and_drops_duplicates() -> None:
    raw = "aarch64-apple-darwin, x86_64-apple-darwin\n\naarch64-apple-darwin,"
    assert m.parse_targets(raw) == ["aarch64-apple-darwin", "x86_64-apple-darwin"]


def test_macos_targets_share_the_apple_silicon_runner() -> None:
    matrix = m.build(["aarch64-apple-darwin", "x86_64-apple-darwin"], "macos-26")
    rows = matrix["include"]
    assert [row["os"] for row in rows] == ["macos-26", "macos-26"]
    assert [row["cross"] for row in rows] == ["false", "true"]
    assert rows[1]["platform"] == "macOS x64"


def test_every_platform_gets_its_runner_and_archive() -> None:
    rows = {row["target"]: row for row in m.build(list(m._TARGETS))["include"]}
    assert rows["aarch64-apple-darwin"]["os"] == m.DEFAULT_MACOS_RUNNER
    assert rows["aarch64-unknown-linux-gnu"]["os"] == "ubuntu-24.04-arm"
    windows = rows["aarch64-pc-windows-msvc"]
    assert (windows["os"], windows["archive"], windows["ext"], windows["arch"]) == (
        "windows-11-arm",
        "zip",
        ".exe",
        "arm64",
    )
    assert rows["x86_64-unknown-linux-gnu"]["archive"] == "tar.gz"


@pytest.mark.parametrize(
    ("targets", "runner", "message"),
    [
        ([], "macos-15", "no targets"),
        (["riscv64gc-unknown-linux-gnu"], "macos-15", "unknown target"),
        (["x86_64-apple-darwin"], "macos-15-intel", "Intel runner"),
    ],
)
def test_build_rejects_bad_input(targets: list[str], runner: str, message: str) -> None:
    with pytest.raises(m.MatrixError, match=message):
        m.build(targets, runner)


def test_main_prints_compact_json(capsys: pytest.CaptureFixture[str]) -> None:
    assert m.main(["x86_64-pc-windows-msvc", "--macos-runner", "macos-26"]) == 0
    out = capsys.readouterr().out.strip()
    assert " " not in out.replace("Windows x64", "")
    assert json.loads(out)["include"][0]["os"] == "windows-2025"


def test_main_reports_errors(capsys: pytest.CaptureFixture[str]) -> None:
    assert m.main(["nope"]) == 1
    assert "unknown target" in capsys.readouterr().err
