"""Check that the drift check finds Rust caches outside the shared actions."""

from pathlib import Path

import pytest

from scripts import check_rust_cache as check

SHARED_STEP = """\
      - name: Cache Rust
        uses: JacksonFergusonDev/ci-cd-release-infrastructure/.github/actions/rust-cache@abc # v1.2.0
        with:
          key: test
"""


def workflow(tmp_path: Path, steps: str) -> Path:
    path = tmp_path / "ci.yml"
    path.write_text(f"jobs:\n  test:\n    steps:\n{steps}", encoding="utf-8")
    return path


def test_shared_action_passes(tmp_path: Path) -> None:
    assert check.problems(workflow(tmp_path, SHARED_STEP)) == []


def test_direct_swatinem_fails(tmp_path: Path) -> None:
    path = workflow(
        tmp_path,
        "      - uses: Swatinem/rust-cache@d1527c8 # v2.9.3\n        with:\n          key: x\n",
    )

    [message] = check.problems(path)
    assert message.startswith(f"{path}:4: use ")


@pytest.mark.parametrize(
    "path_lines",
    [
        "          path: ~/.cargo/registry\n",
        "          path: |\n            target/\n",
        "          path: |\n            crates/target\n",
    ],
)
@pytest.mark.parametrize("action", ["actions/cache", "actions/cache/restore"])
def test_actions_cache_with_cargo_paths_fails(
    tmp_path: Path, action: str, path_lines: str
) -> None:
    steps = (
        "      - name: Cache\n"
        f"        uses: {action}@abc\n"
        "        with:\n"
        f"{path_lines}"
        "          key: k\n"
    )

    assert len(check.problems(workflow(tmp_path, steps))) == 1


def test_actions_cache_for_other_paths_passes(tmp_path: Path) -> None:
    steps = (
        "      - name: Cache sidecar\n"
        "        uses: actions/cache/restore@abc\n"
        "        with:\n"
        "          path: ${{ steps.sidecar.outputs.path }}\n"
        "          key: k\n"
        "      - name: Build\n"
        "        run: cargo build --target-dir target\n"
    )

    assert check.problems(workflow(tmp_path, steps)) == []


def test_allow_comment_skips_a_step(tmp_path: Path) -> None:
    steps = "      - uses: Swatinem/rust-cache@abc # v2 rust-cache: allow\n"

    assert check.problems(workflow(tmp_path, steps)) == []


def test_uses_outside_a_step_list(tmp_path: Path) -> None:
    path = tmp_path / "action.yml"
    path.write_text(
        "uses: actions/cache@abc\nwith:\n  path: target/\n", encoding="utf-8"
    )

    assert len(check.problems(path)) == 1


def test_main_reports_and_exits_nonzero(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    bad = workflow(tmp_path, "      - uses: Swatinem/rust-cache@abc\n")
    good = tmp_path / "good.yml"
    good.write_text(f"jobs:\n  a:\n    steps:\n{SHARED_STEP}", encoding="utf-8")

    assert check.main([str(good)]) == 0
    assert check.main([str(good), str(bad)]) == 1
    out = capsys.readouterr().out
    assert "Swatinem/rust-cache" in out
    assert "rust-cache: allow" in out


@pytest.mark.parametrize("quote", ["'", '"'])
def test_quoted_uses_are_flagged(tmp_path: Path, quote: str) -> None:
    steps = f"      - uses: {quote}Swatinem/rust-cache@abc{quote} # v2\n"

    assert len(check.problems(workflow(tmp_path, steps))) == 1
