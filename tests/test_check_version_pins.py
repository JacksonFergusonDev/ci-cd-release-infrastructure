"""Check that commit-pinned actions must name a version, not a branch."""

from pathlib import Path

import pytest

from scripts import check_version_pins as check

SHA = "0123456789abcdef0123456789abcdef01234567"


def workflow(tmp_path: Path, line: str) -> Path:
    path = tmp_path / "ci.yml"
    path.write_text(f"jobs:\n  a:\n    steps:\n{line}\n", encoding="utf-8")
    return path


@pytest.mark.parametrize(
    "comment",
    ["v1.2.0", "v1", "1.14.3", "2026.12.07.1", "v2.0.0-rc.1", "v0.9.1 (pinned for X)"],
)
def test_version_comments_pass(tmp_path: Path, comment: str) -> None:
    path = workflow(tmp_path, f"      - uses: owner/repo@{SHA} # {comment}")

    assert check.problems(path) == []


@pytest.mark.parametrize(
    "comment", ["main", "release/v1", "ci/shared-rust-cache", "latest"]
)
def test_branch_comments_fail(tmp_path: Path, comment: str) -> None:
    path = workflow(
        tmp_path, f"        uses: owner/repo/.github/actions/x@{SHA} # {comment}"
    )

    [message] = check.problems(path)
    assert message.startswith(f"{path}:4: owner/repo/.github/actions/x ")
    assert f"'# {comment}'" in message


def test_missing_comment_fails(tmp_path: Path) -> None:
    [message] = check.problems(workflow(tmp_path, f"      - uses: owner/repo@{SHA}"))

    assert "no version comment" in message


@pytest.mark.parametrize(
    "line",
    [
        "      - uses: ./.github/actions/local",
        "      - uses: $/.github/actions/shared",
        "      - uses: docker://alpine:3.21",
        "      - uses: owner/repo@v1",
        "      - uses: owner/repo@main # main",
        f"      - uses: owner/repo@{SHA} # main pin: allow",
        "      - name: no uses here",
    ],
)
def test_other_lines_are_left_alone(tmp_path: Path, line: str) -> None:
    assert check.problems(workflow(tmp_path, line)) == []


def test_quoted_uses(tmp_path: Path) -> None:
    path = workflow(tmp_path, f"      - uses: 'owner/repo@{SHA}' # main")

    assert len(check.problems(path)) == 1


def test_main_reports_and_exits_nonzero(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    good = tmp_path / "good.yml"
    good.write_text(f"      - uses: owner/repo@{SHA} # v1.0.0\n", encoding="utf-8")
    bad = workflow(tmp_path, f"      - uses: owner/repo@{SHA} # main")

    assert check.main([str(good)]) == 0
    assert check.main([str(good), str(bad)]) == 1
    out = capsys.readouterr().out
    assert "ref-version-mismatch" in out
    assert "pin: allow" in out
