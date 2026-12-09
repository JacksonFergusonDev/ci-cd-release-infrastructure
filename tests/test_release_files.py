"""Tests for scripts/release_files.py."""

from __future__ import annotations

from pathlib import Path

import pytest

from scripts import release_files as r


@pytest.fixture
def release(tmp_path: Path) -> Path:
    (tmp_path / "notes.md").write_text("## Changes\n")
    for name in [
        "tool-v1-aarch64.tar.gz",
        "tool-v1-aarch64.tar.gz.sha256",
        "tool-v1-x86.zip",
        "tool-v1-x86.zip.sha256",
    ]:
        (tmp_path / name).write_text("data")
    (tmp_path / "app" / "bundle").mkdir(parents=True)
    (tmp_path / "app" / "bundle" / "latest.json").write_text("{}")
    (tmp_path / "app" / "bundle" / "My App.dmg").write_text("dmg")
    (tmp_path / "app" / "bundle" / "My App.dmg.sig").write_text("sig")
    return tmp_path


def test_parse_patterns_keeps_spaces_inside_a_pattern() -> None:
    assert r.parse_patterns("  a.tar.gz \n\napp/My App*.dmg\n") == [
        "a.tar.gz",
        "app/My App*.dmg",
    ]


def test_collect_expands_globs_sorted_and_unique(release: Path) -> None:
    files = r.collect(
        ["tool-v1-*", "tool-v1-x86.zip", "app/bundle/My App*"], "notes.md", release
    )
    assert files == [
        "app/bundle/My App.dmg",
        "app/bundle/My App.dmg.sig",
        "tool-v1-aarch64.tar.gz",
        "tool-v1-aarch64.tar.gz.sha256",
        "tool-v1-x86.zip",
        "tool-v1-x86.zip.sha256",
    ]


def test_star_doesnt_cross_directories_or_match_directories(release: Path) -> None:
    with pytest.raises(r.ReleaseFilesError) as error:
        r.collect(["app/*"], "notes.md", release)
    assert error.value.problems == ["No release file matches app/*"]


def test_collect_reports_every_problem_at_once(release: Path) -> None:
    (release / "empty.tar.gz").write_text("")
    (release / "notes.md").write_text("")
    with pytest.raises(r.ReleaseFilesError) as error:
        r.collect(
            ["missing-*.zip", "empty.tar.gz", "tool-v1-x86.zip"], "notes.md", release
        )
    assert error.value.problems == [
        "The notes file notes.md is missing or empty",
        "No release file matches missing-*.zip",
        "Release file empty.tar.gz is empty",
    ]


def test_missing_notes_and_no_patterns_fail(tmp_path: Path) -> None:
    with pytest.raises(r.ReleaseFilesError) as error:
        r.collect([], "notes.md", tmp_path)
    assert error.value.problems == [
        "The notes file notes.md is missing or empty",
        "No release files given",
    ]


def test_files_sharing_an_asset_name_are_refused(release: Path) -> None:
    (release / "other").mkdir()
    (release / "other" / "tool-v1-x86.zip").write_text("data")
    with pytest.raises(
        r.ReleaseFilesError,
        match=r"other/tool-v1-x86\.zip, tool-v1-x86\.zip would all upload as tool-v1-x86\.zip",
    ):
        r.collect(["tool-v1-x86.zip", "other/*.zip"], "notes.md", release)


@pytest.mark.parametrize(
    ("file", "attested"),
    [
        ("tool.tar.gz", True),
        ("app/bundle/My App.dmg", True),
        ("tool.tar.gz.sha256", False),
        ("app/bundle/My App.dmg.sig", False),
        ("latest.json", False),
        ("app/bundle/latest.json", False),
        ("not-latest.json", True),
    ],
)
def test_is_attested(file: str, attested: bool) -> None:
    assert r.is_attested(file) is attested


def test_main_writes_list_subjects_and_summary(
    release: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.chdir(release)
    out = release / "out"
    out.mkdir()
    code = r.main(
        [
            "--files",
            "tool-v1-aarch64.tar.gz*\napp/bundle/*",
            "--notes-file",
            "notes.md",
            "--list",
            str(out / "list"),
            "--subjects",
            str(out / "subjects"),
            "--summary",
            str(out / "summary.md"),
        ]
    )
    assert code == 0
    assert (out / "list").read_text().splitlines() == [
        "app/bundle/My App.dmg",
        "app/bundle/My App.dmg.sig",
        "app/bundle/latest.json",
        "tool-v1-aarch64.tar.gz",
        "tool-v1-aarch64.tar.gz.sha256",
    ]
    assert (out / "subjects").read_text().splitlines() == [
        str((release / "app/bundle/My App.dmg").resolve()),
        str((release / "tool-v1-aarch64.tar.gz").resolve()),
    ]
    summary = (out / "summary.md").read_text()
    assert summary.startswith("### Release files\n\n")
    assert "- `app/bundle/My App.dmg` (3 bytes)" in summary
    assert summary in capsys.readouterr().out


def test_main_prints_each_problem_as_an_annotation(
    release: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.chdir(release)
    code = r.main(
        [
            "--files",
            "nope\nnada",
            "--notes-file",
            "notes.md",
            "--list",
            "l",
            "--subjects",
            "s",
        ]
    )
    assert code == 1
    assert capsys.readouterr().err.splitlines() == [
        "::error::No release file matches nope",
        "::error::No release file matches nada",
    ]
    assert not (release / "l").exists()
