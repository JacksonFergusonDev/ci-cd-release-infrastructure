"""Check a built Rust release binary and package it for a GitHub release.

Run by the build-rust-binary action after `cargo build --release --target`.
It checks the binary reports the release's version, archives it with any extra
files (tar.gz, or zip for Windows targets), writes a `sha256sum`-style
checksum next to the archive and, under GitHub Actions, records `archive`,
`dir` and `artifact` step outputs.

Archives are written with the standard library on every runner, so the same
code runs, and is tested, on macOS, Linux and Windows. A cross-compiled
x86_64-apple-darwin binary is checked by its Mach-O header, and its version
runs under Rosetta when the runner has it.

Usage: `package_rust_binary.py --target T --binary NAME --version X.Y.Z
[--template T] [--extra-files LINES] [--artifact-template T] [--cross]`.
"""

from __future__ import annotations

import argparse
import hashlib
import os
import re
import shutil
import subprocess
import sys
import tarfile
import zipfile
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path

DEFAULT_TEMPLATE = "{binary}-v{version}-{target}"
DEFAULT_ARTIFACT_TEMPLATE = "bin-{target}"

# Mach-O 64-bit magic as stored little-endian, and CPU_TYPE_X86_64.
_MACHO_64_MAGIC = b"\xcf\xfa\xed\xfe"
_CPU_TYPE_X86_64 = 0x01000007

Runner = Callable[[Sequence[str]], "subprocess.CompletedProcess[str]"]


class PackageError(RuntimeError):
    """The binary or the extra files can't be released as asked."""


@dataclass(frozen=True)
class Packaged:
    """Where the archive and its checksum were written."""

    archive: Path
    checksum: Path
    artifact: str


def is_windows(target: str) -> bool:
    """Whether `target` builds a Windows executable."""
    return "-windows-" in target


def render(template: str, *, binary: str, version: str, target: str) -> str:
    """Fill `{binary}`, `{version}` and `{target}` in a name template."""
    return (
        template.replace("{binary}", binary)
        .replace("{version}", version)
        .replace("{target}", target)
    )


def parse_extra_files(raw: str) -> list[tuple[Path, str]]:
    """Parse `path` or `path=name` lines into (source, name in the archive)."""
    files: list[tuple[Path, str]] = []
    for line in raw.splitlines():
        line = line.strip()
        if not line:
            continue
        source, sep, name = line.partition("=")
        source, name = source.strip(), name.strip()
        if not source or (sep and not name):
            raise PackageError(f"extra file line {line!r} needs a path, or path=name")
        files.append((Path(source), name or Path(source).name))
    return files


def is_macho_x86_64(path: Path) -> bool:
    """Whether `path` is a thin 64-bit Mach-O executable for x86_64."""
    with path.open("rb") as handle:
        header = handle.read(8)
    if len(header) < 8 or header[:4] != _MACHO_64_MAGIC:
        return False
    return int.from_bytes(header[4:8], "little") == _CPU_TYPE_X86_64


def _run(command: Sequence[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(list(command), capture_output=True, text=True, check=False)


def has_rosetta(run: Runner = _run) -> bool:
    """Whether this Mac can run x86_64 code."""
    try:
        return run(["arch", "-x86_64", "/usr/bin/true"]).returncode == 0
    except OSError:
        return False


def names_version(output: str, version: str) -> bool:
    """Whether `output` names `version` as a whole version, not part of a longer one.

    `1.2.1` doesn't match `1.2.10`, `11.2.1` or `1.2.1-rc.1`, but a leading `v`
    and trailing punctuation are fine.
    """
    pattern = rf"(?<![\d.]){re.escape(version)}(?![\w+-]|\.\d)"
    return re.search(pattern, output) is not None


def check_version(command: Sequence[str], version: str, run: Runner = _run) -> str:
    """Run `command --version` and require it to name `version`."""
    try:
        result = run([*command, "--version"])
    except OSError as error:
        raise PackageError(f"couldn't run {command[-1]}: {error}") from error
    output = (result.stdout or "").strip()
    if result.returncode != 0:
        detail = (result.stderr or output).strip()
        raise PackageError(
            f"{command[-1]} --version exited {result.returncode}: {detail}"
        )
    if not names_version(output, version):
        raise PackageError(
            f"{command[-1]} --version printed {output!r}, which doesn't name {version}"
        )
    return output


def verify_binary(
    binary: Path, *, version: str, cross: bool, run: Runner = _run
) -> list[str]:
    """Check the binary; return notices for anything that couldn't be checked."""
    if not binary.is_file():
        raise PackageError(f"cargo didn't produce {binary}")
    if not cross:
        print(check_version([str(binary)], version, run))
        return []
    if not is_macho_x86_64(binary):
        raise PackageError(f"{binary} isn't an x86_64 Mach-O executable")
    if not has_rosetta(run):
        return [
            f"Rosetta isn't installed on this runner, so {binary.name} --version wasn't run."
        ]
    print(check_version(["arch", "-x86_64", str(binary)], version, run))
    return []


def write_archive(archive: Path, members: Sequence[tuple[Path, str]]) -> None:
    """Write `members` (source, name) flat into a .zip or .tar.gz archive."""
    names = [name for _, name in members]
    duplicates = sorted({name for name in names if names.count(name) > 1})
    if duplicates:
        raise PackageError(
            f"two files would be named {', '.join(duplicates)} in the archive"
        )
    archive.parent.mkdir(parents=True, exist_ok=True)
    if archive.name.endswith(".zip"):
        with zipfile.ZipFile(archive, "w", compression=zipfile.ZIP_DEFLATED) as bundle:
            for source, name in members:
                bundle.write(source, arcname=name)
    elif archive.name.endswith(".tar.gz"):
        # Dereference, so a symlinked LICENSE is archived as its contents, as
        # zipfile does, and not as a link to a file that isn't in the archive.
        with tarfile.open(archive, "w:gz", dereference=True) as bundle:
            for source, name in members:
                info = bundle.gettarinfo(str(source), arcname=name)
                info.uid = info.gid = 0
                info.uname = info.gname = ""
                with source.open("rb") as handle:
                    bundle.addfile(info, handle)
    else:
        raise PackageError(f"don't know how to write {archive.name}")


def write_checksum(archive: Path) -> Path:
    """Write `<archive>.sha256` in `sha256sum` format and return its path."""
    digest = hashlib.sha256(archive.read_bytes()).hexdigest()
    checksum = archive.with_name(f"{archive.name}.sha256")
    checksum.write_text(f"{digest}  {archive.name}\n", encoding="utf-8")
    return checksum


def package(
    *,
    target: str,
    binary: str,
    version: str,
    template: str = DEFAULT_TEMPLATE,
    extra_files: str = "",
    artifact_template: str = DEFAULT_ARTIFACT_TEMPLATE,
    cross: bool = False,
    target_dir: Path = Path("target"),
    out_root: Path = Path(".release-out"),
    run: Runner = _run,
) -> tuple[Packaged, list[str]]:
    """Check and package one target's binary; return it and any notices."""
    ext = ".exe" if is_windows(target) else ""
    built = target_dir / target / "release" / f"{binary}{ext}"
    extras = parse_extra_files(extra_files)
    missing = [str(source) for source, _ in extras if not source.is_file()]
    if missing:
        raise PackageError(f"extra file(s) {', '.join(missing)} don't exist")
    notices = verify_binary(built, version=version, cross=cross, run=run)

    name = render(template, binary=binary, version=version, target=target)
    archive = out_root / target / f"{name}.{'zip' if ext else 'tar.gz'}"
    if archive.parent.exists():
        shutil.rmtree(archive.parent)
    write_archive(archive, [(built, f"{binary}{ext}"), *extras])
    checksum = write_checksum(archive)
    artifact = render(artifact_template, binary=binary, version=version, target=target)
    return Packaged(archive=archive, checksum=checksum, artifact=artifact), notices


def write_outputs(packaged: Packaged, output_file: str | None) -> None:
    """Append the step outputs when running under GitHub Actions."""
    if not output_file:
        return
    with open(output_file, "a", encoding="utf-8") as handle:
        handle.write(f"archive={packaged.archive.name}\n")
        handle.write(f"dir={packaged.archive.parent.as_posix()}\n")
        handle.write(f"artifact={packaged.artifact}\n")


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--target", required=True)
    parser.add_argument("--binary", required=True)
    parser.add_argument("--version", required=True)
    parser.add_argument("--template", default=DEFAULT_TEMPLATE)
    parser.add_argument("--extra-files", default="")
    parser.add_argument("--artifact-template", default=DEFAULT_ARTIFACT_TEMPLATE)
    parser.add_argument(
        "--cross",
        action="store_true",
        help="the binary was cross-compiled for x86_64 macOS",
    )
    args = parser.parse_args(argv)
    target_dir = Path(os.environ.get("CARGO_TARGET_DIR") or "target")
    try:
        packaged, notices = package(
            target=args.target,
            binary=args.binary,
            version=args.version,
            template=args.template,
            extra_files=args.extra_files,
            artifact_template=args.artifact_template,
            cross=args.cross,
            target_dir=target_dir,
        )
    except PackageError as error:
        print(f"::error::{error}", file=sys.stderr)
        return 1
    for notice in notices:
        print(f"::notice::{notice}")
    print(packaged.checksum.read_text(encoding="utf-8").strip())
    write_outputs(packaged, os.environ.get("GITHUB_OUTPUT"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
