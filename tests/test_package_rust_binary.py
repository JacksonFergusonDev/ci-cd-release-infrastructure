"""Tests for scripts/package_rust_binary.py."""

from __future__ import annotations

import hashlib
import os
import stat
import subprocess
import sys
import tarfile
import zipfile
from collections.abc import Sequence
from pathlib import Path

import pytest

from scripts import package_rust_binary as p

MACHO_X86_64 = b"\xcf\xfa\xed\xfe" + (0x01000007).to_bytes(4, "little") + b"\0" * 24
MACHO_ARM64 = b"\xcf\xfa\xed\xfe" + (0x0100000C).to_bytes(4, "little") + b"\0" * 24


class FakeRunner:
    """Records commands and answers each with a canned result."""

    def __init__(
        self, *, stdout: str = "tool 1.2.3\n", returncode: int = 0, rosetta: bool = True
    ) -> None:
        self.stdout = stdout
        self.returncode = returncode
        self.rosetta = rosetta
        self.calls: list[list[str]] = []

    def __call__(self, command: Sequence[str]) -> subprocess.CompletedProcess[str]:
        self.calls.append(list(command))
        if list(command) == ["arch", "-x86_64", "/usr/bin/true"]:
            return subprocess.CompletedProcess(
                command, 0 if self.rosetta else 1, "", ""
            )
        return subprocess.CompletedProcess(
            command, self.returncode, self.stdout, "boom"
        )


def make_build(
    root: Path, target: str, binary: str = "tool", content: bytes = b"binary"
) -> Path:
    ext = ".exe" if "-windows-" in target else ""
    path = root / "target" / target / "release" / f"{binary}{ext}"
    path.parent.mkdir(parents=True)
    path.write_bytes(content)
    path.chmod(0o755)
    return path


def run_package(
    root: Path, target: str, runner: FakeRunner, **kwargs: object
) -> tuple[p.Packaged, list[str]]:
    return p.package(
        target=target,
        binary="tool",
        version="1.2.3",
        target_dir=root / "target",
        out_root=root / ".release-out",
        run=runner,
        **kwargs,  # type: ignore[arg-type]
    )


def test_render_fills_every_placeholder() -> None:
    name = p.render(
        "{binary}-{version}-{target}-{binary}", binary="b", version="1.0", target="t"
    )
    assert name == "b-1.0-t-b"


def test_parse_extra_files_supports_renames_and_skips_blanks() -> None:
    raw = "\n  LICENSE  \nbin/kepubify-x86_64-pc-windows-msvc.exe = kepubify.exe\n\n"
    assert p.parse_extra_files(raw) == [
        (Path("LICENSE"), "LICENSE"),
        (Path("bin/kepubify-x86_64-pc-windows-msvc.exe"), "kepubify.exe"),
    ]


@pytest.mark.parametrize("line", ["=name", "path=", " = "])
def test_parse_extra_files_rejects_half_lines(line: str) -> None:
    with pytest.raises(p.PackageError, match="needs a path"):
        p.parse_extra_files(line)


def test_windows_target_writes_a_zip_with_exe_and_renamed_extras(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    target = "x86_64-pc-windows-msvc"
    make_build(tmp_path, target)
    Path("LICENSE").write_text("GPL")
    Path("side.exe").write_bytes(b"sidecar")
    packaged, notices = run_package(
        tmp_path, target, FakeRunner(), extra_files="LICENSE\nside.exe=kepubify.exe"
    )

    assert notices == []
    assert (
        packaged.archive
        == tmp_path / ".release-out" / target / f"tool-v1.2.3-{target}.zip"
    )
    with zipfile.ZipFile(packaged.archive) as bundle:
        assert sorted(bundle.namelist()) == ["LICENSE", "kepubify.exe", "tool.exe"]
        assert bundle.read("kepubify.exe") == b"sidecar"
        assert bundle.read("tool.exe") == b"binary"
    assert packaged.artifact == f"bin-{target}"


def test_unix_target_writes_a_tarball_that_keeps_the_executable_bit(
    tmp_path: Path,
) -> None:
    target = "aarch64-unknown-linux-gnu"
    make_build(tmp_path, target)
    packaged, _ = run_package(
        tmp_path, target, FakeRunner(), template="{binary}-{version}-{target}"
    )

    assert packaged.archive.name == f"tool-1.2.3-{target}.tar.gz"
    with tarfile.open(packaged.archive) as bundle:
        member = bundle.getmember("tool")
        assert bundle.getnames() == ["tool"]
        assert (member.uid, member.uname) == (0, "")
        if os.name != "nt":
            assert member.mode & stat.S_IXUSR


def test_checksum_matches_sha256sum_format(tmp_path: Path) -> None:
    target = "aarch64-apple-darwin"
    make_build(tmp_path, target)
    packaged, _ = run_package(tmp_path, target, FakeRunner())

    digest = hashlib.sha256(packaged.archive.read_bytes()).hexdigest()
    assert packaged.checksum.read_text() == f"{digest}  {packaged.archive.name}\n"


def test_repackaging_replaces_the_previous_output(tmp_path: Path) -> None:
    target = "aarch64-apple-darwin"
    make_build(tmp_path, target)
    stale = tmp_path / ".release-out" / target / "stale.tar.gz"
    stale.parent.mkdir(parents=True)
    stale.write_bytes(b"old")
    run_package(tmp_path, target, FakeRunner())
    assert not stale.exists()


@pytest.mark.parametrize(
    ("output", "expected"),
    [
        ("tool 1.2.1", True),
        ("tool v1.2.1 (abc123 2026-12-09)", True),
        ("tool 1.2.1.", True),
        ("tool 1.2.10", False),
        ("tool 11.2.1", False),
        ("tool 1.2.1-rc.1", False),
        ("tool 1.2.1+build", False),
        ("tool 1.2.1.4", False),
        ("tool 1x2y1", False),
    ],
)
def test_names_version_matches_whole_versions_only(output: str, expected: bool) -> None:
    assert p.names_version(output, "1.2.1") is expected


def test_names_version_accepts_a_prerelease_version() -> None:
    assert p.names_version("tool 1.2.1-rc.1", "1.2.1-rc.1")


def test_version_mismatch_fails(tmp_path: Path) -> None:
    make_build(tmp_path, "aarch64-apple-darwin")
    with pytest.raises(p.PackageError, match=r"doesn't name 1\.2\.3"):
        run_package(tmp_path, "aarch64-apple-darwin", FakeRunner(stdout="tool 1.2.2\n"))


def test_failing_version_command_reports_its_exit_code(tmp_path: Path) -> None:
    make_build(tmp_path, "aarch64-apple-darwin")
    with pytest.raises(p.PackageError, match="exited 101: boom"):
        run_package(tmp_path, "aarch64-apple-darwin", FakeRunner(returncode=101))


def test_missing_binary_fails(tmp_path: Path) -> None:
    with pytest.raises(p.PackageError, match="cargo didn't produce"):
        run_package(tmp_path, "aarch64-apple-darwin", FakeRunner())


def test_missing_extra_file_fails_before_anything_is_written(tmp_path: Path) -> None:
    make_build(tmp_path, "aarch64-apple-darwin")
    with pytest.raises(p.PackageError, match=r"nope\.txt don't exist"):
        run_package(
            tmp_path,
            "aarch64-apple-darwin",
            FakeRunner(),
            extra_files=str(tmp_path / "nope.txt"),
        )
    assert not (tmp_path / ".release-out").exists()


def test_extra_file_clashing_with_the_binary_fails(tmp_path: Path) -> None:
    make_build(tmp_path, "aarch64-apple-darwin")
    other = tmp_path / "other"
    other.write_text("x")
    with pytest.raises(p.PackageError, match="two files would be named tool"):
        run_package(
            tmp_path, "aarch64-apple-darwin", FakeRunner(), extra_files=f"{other}=tool"
        )


def test_cross_build_checks_the_header_and_runs_under_rosetta(tmp_path: Path) -> None:
    target = "x86_64-apple-darwin"
    built = make_build(tmp_path, target, content=MACHO_X86_64)
    runner = FakeRunner()
    _, notices = run_package(tmp_path, target, runner, cross=True)
    assert notices == []
    assert runner.calls[-1] == ["arch", "-x86_64", str(built), "--version"]


def test_cross_build_without_rosetta_notes_the_skipped_version_check(
    tmp_path: Path,
) -> None:
    target = "x86_64-apple-darwin"
    make_build(tmp_path, target, content=MACHO_X86_64)
    runner = FakeRunner(rosetta=False)
    _, notices = run_package(tmp_path, target, runner, cross=True)
    assert len(notices) == 1
    assert "Rosetta" in notices[0]
    assert all("--version" not in call for call in runner.calls)


@pytest.mark.parametrize("content", [MACHO_ARM64, b"\x7fELF" + b"\0" * 28, b"#!"])
def test_cross_build_rejects_anything_but_x86_64_macho(
    tmp_path: Path, content: bytes
) -> None:
    make_build(tmp_path, "x86_64-apple-darwin", content=content)
    with pytest.raises(p.PackageError, match="isn't an x86_64 Mach-O"):
        run_package(tmp_path, "x86_64-apple-darwin", FakeRunner(), cross=True)


def test_has_rosetta_is_false_when_arch_is_missing() -> None:
    def missing(command: Sequence[str]) -> subprocess.CompletedProcess[str]:
        raise FileNotFoundError(command[0])

    assert p.has_rosetta(missing) is False


def test_write_archive_rejects_unknown_formats(tmp_path: Path) -> None:
    with pytest.raises(p.PackageError, match="don't know how"):
        p.write_archive(tmp_path / "x.rar", [])


@pytest.mark.skipif(os.name == "nt", reason="uses a shell script as the binary")
def test_main_runs_the_real_binary_and_writes_step_outputs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.chdir(tmp_path)
    target = "x86_64-unknown-linux-gnu"
    make_build(tmp_path, target, content=b"#!/bin/sh\necho 'tool 1.2.3'\n")
    Path("LICENSE").write_text("GPL")
    outputs = tmp_path / "github_output"
    monkeypatch.setenv("GITHUB_OUTPUT", str(outputs))
    monkeypatch.delenv("CARGO_TARGET_DIR", raising=False)

    code = p.main(
        [
            "--target",
            target,
            "--binary",
            "tool",
            "--version",
            "1.2.3",
            "--extra-files",
            "LICENSE",
            "--artifact-template",
            "cli-{target}",
        ]
    )

    assert code == 0
    assert "tool 1.2.3" in capsys.readouterr().out
    assert outputs.read_text().splitlines() == [
        f"archive=tool-v1.2.3-{target}.tar.gz",
        f"dir=.release-out/{target}",
        f"artifact=cli-{target}",
    ]


def test_main_reports_errors_as_workflow_annotations(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("CARGO_TARGET_DIR", str(tmp_path / "elsewhere"))
    code = p.main(
        ["--target", "aarch64-apple-darwin", "--binary", "tool", "--version", "1.2.3"]
    )
    assert code == 1
    err = capsys.readouterr().err
    assert err.startswith("::error::cargo didn't produce")
    assert "elsewhere" in err


def test_script_runs_standalone_without_the_package_on_the_path(tmp_path: Path) -> None:
    script = Path(p.__file__).resolve()
    result = subprocess.run(
        [sys.executable, "-I", str(script), "--help"],
        capture_output=True,
        text=True,
        check=False,
        cwd=tmp_path,
    )
    assert result.returncode == 0, result.stderr
    assert "--extra-files" in result.stdout


@pytest.mark.skipif(os.name == "nt", reason="symlinks need extra rights on Windows")
def test_tarball_holds_a_symlinked_files_contents(tmp_path: Path) -> None:
    (tmp_path / "LICENSE-MIT").write_text("MIT")
    link = tmp_path / "LICENSE"
    link.symlink_to("LICENSE-MIT")
    archive = tmp_path / "out" / "tool.tar.gz"

    p.write_archive(archive, [(link, "LICENSE")])

    with tarfile.open(archive) as bundle:
        member = bundle.getmember("LICENSE")
        assert member.isreg()
        content = bundle.extractfile(member)
        assert content is not None
        assert content.read() == b"MIT"
