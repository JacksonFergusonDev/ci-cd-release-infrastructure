"""Check which Rust caches the pruner keeps and how it talks to GitHub."""

import json
import subprocess
from pathlib import Path

import pytest

from scripts import prune_rust_caches as prune
from scripts.prune_rust_caches import Cache

LINUX = "v0-rust-test-aarch64-unknown-linux-gnu-test-Linux-arm64-47dfee03"
MAC = "v0-rust-test-aarch64-apple-darwin-test-Darwin-arm64-e33cb037"
MACOS_TARGET = "macos-target-v1-aarch64-apple-darwin-native"


def cache(id_: int, key: str, created: str, size: int = 100) -> Cache:
    return Cache(id=id_, key=key, created_at=created, size_in_bytes=size)


@pytest.mark.parametrize(
    ("key", "group"),
    [
        (
            f"{LINUX}-5dfbc348",
            "v0-rust-test-aarch64-unknown-linux-gnu-test-Linux-arm64",
        ),
        (
            f"{MACOS_TARGET}-20261130.0572.1-202611090ef1-2943e7e6-c8495950",
            MACOS_TARGET,
        ),
        (
            "macos-target-v2-x86_64-apple-darwin-webview-202611090ef1-20261207.0585.1-2943e7e6-c8495950",
            "macos-target-v2-x86_64-apple-darwin-webview",
        ),
        ("node-cache-Linux-arm64-pnpm-6bc3b6a8", None),
        ("actionlint-1.7.12-Linux-ARM64", None),
        ("kepubify-v4.0.4-aarch64-apple-darwin-6467d444", None),
    ],
)
def test_group_of(key: str, group: str | None) -> None:
    assert prune.group_of(key) == group


def test_keeps_newest_per_group_and_ignores_other_caches() -> None:
    caches = [
        cache(1, f"{LINUX}-aaaaaaaa", "2026-12-01T00:00:00Z"),
        cache(2, f"{LINUX}-bbbbbbbb", "2026-12-03T00:00:00Z"),
        cache(3, f"{LINUX}-cccccccc", "2026-12-02T00:00:00Z"),
        cache(4, f"{MAC}-aaaaaaaa", "2026-12-01T00:00:00Z"),
        cache(5, f"{MACOS_TARGET}-20261123.0558.1-x-y-old", "2026-12-01T00:00:00Z"),
        cache(6, f"{MACOS_TARGET}-20261130.0572.1-x-y-new", "2026-12-04T00:00:00Z"),
        cache(7, "node-cache-Linux-arm64-pnpm-1", "2026-11-01T00:00:00Z"),
        cache(8, "node-cache-Linux-arm64-pnpm-2", "2026-12-01T00:00:00Z"),
    ]

    assert sorted(c.id for c in prune.superseded(caches)) == [1, 3, 5]


def test_new_image_supersedes_the_old_one_in_v2() -> None:
    v2 = "macos-target-v2-aarch64-apple-darwin-native-202611090ef1"
    caches = [
        cache(1, f"{v2}-20261130.0572.1-lock-tree1", "2026-12-01"),
        cache(2, f"{v2}-20261207.0585.1-lock-tree2", "2026-12-08"),
        cache(3, f"{MACOS_TARGET}-20261130.0572.1-x-y-z", "2026-12-01"),
    ]

    assert [c.id for c in prune.superseded(caches)] == [1]


def test_toolchain_change_supersedes_the_old_environment_hash() -> None:
    caches = [
        cache(1, "v0-rust-checks-checks-Linux-arm64-11111111-aaaaaaaa", "2026-12-01"),
        cache(2, "v0-rust-checks-checks-Linux-arm64-22222222-aaaaaaaa", "2026-12-02"),
    ]

    assert [c.id for c in prune.superseded(caches)] == [1]


def test_equal_timestamps_keep_the_higher_id() -> None:
    caches = [
        cache(1, f"{LINUX}-aaaaaaaa", "2026-12-01T00:00:00Z"),
        cache(2, f"{LINUX}-bbbbbbbb", "2026-12-01T00:00:00Z"),
    ]

    assert [c.id for c in prune.superseded(caches)] == [1]


class FakeGh:
    """Stand-in for the gh CLI that records calls."""

    def __init__(self, caches: list[Cache], missing: set[int] | None = None) -> None:
        self.caches = caches
        self.missing = missing or set()
        self.calls: list[tuple[str, ...]] = []

    def __call__(self, *args: str) -> str:
        self.calls.append(args)
        if args[:2] == ("api", "-X"):
            cache_id = int(args[-1].rsplit("/", 1)[1])
            if cache_id in self.missing:
                raise subprocess.CalledProcessError(
                    1, "gh", stderr="HTTP 404: Not Found"
                )
            return ""
        if args[1] == "--paginate":
            return "\n".join(json.dumps(c.__dict__) for c in self.caches) + "\n"
        return "main\n"

    @property
    def deleted(self) -> list[str]:
        return [a[-1] for a in self.calls if a[:2] == ("api", "-X")]


@pytest.fixture
def two_streams() -> list[Cache]:
    return [
        cache(1, f"{LINUX}-aaaaaaaa", "2026-12-01", 2_000_000),
        cache(2, f"{LINUX}-bbbbbbbb", "2026-12-02", 3_000_000),
        cache(3, f"{MAC}-aaaaaaaa", "2026-12-01", 5_000_000),
    ]


def test_main_deletes_superseded_caches_on_the_default_branch(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    two_streams: list[Cache],
) -> None:
    fake = FakeGh(two_streams)
    monkeypatch.setattr(prune, "gh", fake)
    summary = tmp_path / "summary.md"
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary))

    assert prune.main(["--repo", "owner/repo"]) == 0

    assert fake.deleted == ["repos/owner/repo/actions/caches/1"]
    assert "ref=refs/heads/main&" in fake.calls[1][2]
    out = capsys.readouterr().out
    assert "Deleted 1 superseded Rust caches on refs/heads/main, 2 MB of 10 MB." in out
    assert "Rust cache pruning" in summary.read_text(encoding="utf-8")


def test_dry_run_deletes_nothing(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    two_streams: list[Cache],
) -> None:
    fake = FakeGh(two_streams)
    monkeypatch.setattr(prune, "gh", fake)
    monkeypatch.delenv("GITHUB_STEP_SUMMARY", raising=False)

    assert prune.main(["--repo", "o/r", "--ref", "refs/heads/dev", "--dry-run"]) == 0

    assert fake.deleted == []
    assert "ref=refs/heads/dev&" in fake.calls[0][2]
    assert "Would delete 1 superseded" in capsys.readouterr().out


def test_cache_already_evicted_is_not_an_error(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    two_streams: list[Cache],
) -> None:
    monkeypatch.setattr(prune, "gh", FakeGh(two_streams, missing={1}))
    monkeypatch.delenv("GITHUB_STEP_SUMMARY", raising=False)

    assert prune.main(["--repo", "o/r", "--ref", "refs/heads/main"]) == 0

    out = capsys.readouterr().out
    assert "Already gone" in out
    assert "0 MB of 10 MB" in out


def test_other_delete_failures_propagate(
    monkeypatch: pytest.MonkeyPatch, two_streams: list[Cache]
) -> None:
    fake = FakeGh(two_streams)

    def failing(*args: str) -> str:
        if args[:2] == ("api", "-X"):
            raise subprocess.CalledProcessError(1, "gh", stderr="HTTP 403: Forbidden")
        return fake(*args)

    monkeypatch.setattr(prune, "gh", failing)

    with pytest.raises(subprocess.CalledProcessError):
        prune.main(["--repo", "o/r", "--ref", "refs/heads/main"])


def test_repo_is_required_outside_actions(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("GITHUB_REPOSITORY", raising=False)

    with pytest.raises(SystemExit):
        prune.main([])


def test_gh_runs_the_cli(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[list[str]] = []

    def run(cmd: list[str], **_: object) -> subprocess.CompletedProcess[str]:
        seen.append(cmd)
        return subprocess.CompletedProcess(cmd, 0, stdout="ok", stderr="")

    monkeypatch.setattr(subprocess, "run", run)

    assert prune.gh("api", "x") == "ok"
    assert seen == [["gh", "api", "x"]]
