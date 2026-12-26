import json
import subprocess
import urllib.error
from unittest.mock import MagicMock

import pytest

from scripts import _brew_utils


def test_get_pypi_sdist(mocker):
    mock_payload = {
        "urls": [
            {
                "packagetype": "bdist_wheel",
                "url": "wheel_url",
                "digests": {"sha256": "wrong"},
            },
            {
                "packagetype": "sdist",
                "url": "https://sdist-url.tar.gz",
                "digests": {"sha256": "abc12345"},
            },
        ]
    }
    mock_response = MagicMock()
    mock_response.read.return_value = json.dumps(mock_payload).encode("utf-8")

    mock_urlopen = mocker.patch("urllib.request.urlopen")
    mock_urlopen.return_value.__enter__.return_value = mock_response

    url, sha = _brew_utils.get_pypi_sdist("markdownify", "0.11.0")

    assert url == "https://sdist-url.tar.gz"
    assert sha == "abc12345"


def test_get_pypi_sdist_http_error(mocker):
    sleep = mocker.patch("scripts._brew_utils.time.sleep")
    mock_urlopen = mocker.patch("urllib.request.urlopen")
    mock_urlopen.side_effect = urllib.error.URLError("Not found")

    with pytest.raises(SystemExit, match="Failed to fetch PyPI metadata"):
        _brew_utils.get_pypi_sdist("markdownify", "0.11.0")
    assert mock_urlopen.call_count == 4
    assert [call.args[0] for call in sleep.call_args_list] == [1, 2, 4]


@pytest.mark.parametrize(
    "error",
    [TimeoutError("handshake timed out"), urllib.error.URLError("connection reset")],
)
def test_get_pypi_sdist_recovers_after_connection_failure(mocker, error):
    sleep = mocker.patch("scripts._brew_utils.time.sleep")
    response = MagicMock()
    response.__enter__.return_value.read.return_value = json.dumps(
        {
            "urls": [
                {"packagetype": "sdist", "url": "sdist", "digests": {"sha256": "sha"}}
            ]
        }
    ).encode()
    urlopen = mocker.patch("urllib.request.urlopen", side_effect=[error, response])
    assert _brew_utils.get_pypi_sdist("pkg", "1.0") == ("sdist", "sha")
    assert urlopen.call_count == 2
    sleep.assert_called_once_with(1)


@pytest.mark.parametrize(
    ("status", "attempts"), [(404, 1), (403, 1), (429, 4), (503, 4)]
)
def test_get_pypi_sdist_http_retry_policy(mocker, status, attempts):
    from email.message import Message

    sleep = mocker.patch("scripts._brew_utils.time.sleep")
    urlopen = mocker.patch(
        "urllib.request.urlopen",
        side_effect=urllib.error.HTTPError("url", status, "error", Message(), None),
    )
    with pytest.raises(SystemExit, match="Failed to fetch PyPI metadata"):
        _brew_utils.get_pypi_sdist("pkg", "1.0")
    assert urlopen.call_count == attempts
    assert sleep.call_count == attempts - 1


def test_get_pypi_sdist_missing(mocker):
    mock_payload = {"urls": [{"packagetype": "bdist_wheel"}]}
    mock_response = MagicMock()
    mock_response.read.return_value = json.dumps(mock_payload).encode("utf-8")

    mock_urlopen = mocker.patch("urllib.request.urlopen")
    mock_urlopen.return_value.__enter__.return_value = mock_response

    with pytest.raises(SystemExit, match="No sdist found"):
        _brew_utils.get_pypi_sdist("markdownify", "0.11.0")


def test_run_cmd_success(mocker):
    mock_run = mocker.patch("subprocess.run")
    mock_run.return_value = MagicMock(stdout="success output\n")

    result = _brew_utils.run_cmd(["echo", "hello"])
    assert result == "success output\n"
    mock_run.assert_called_once_with(
        ["echo", "hello"], capture_output=True, text=True, check=True, cwd=None
    )


def test_run_cmd_failure(mocker, capsys):
    mock_run = mocker.patch("subprocess.run")
    mock_run.side_effect = subprocess.CalledProcessError(
        1, ["false"], output="out", stderr="err"
    )

    with pytest.raises(subprocess.CalledProcessError):
        _brew_utils.run_cmd(["false"])

    captured = capsys.readouterr()
    assert "Command failed: false" in captured.err
    assert "Stdout: out" in captured.err
    assert "Stderr: err" in captured.err


def test_splice_formula(tmp_path):
    formula_path = tmp_path / "formula.rb"
    formula_path.write_text(
        'class Test < Formula\n  url "old_url"\n  sha256 "old_sha"\n  # RESOURCE_BLOCK_START\n  # RESOURCE_BLOCK_END\nend',
        encoding="utf-8",
    )

    _brew_utils.splice_formula(
        formula_path,
        "new_url",
        "new_sha",
        '  resource "dep" do\n    url "dep_url"\n    sha256 "dep_sha"\n  end',
    )

    content = formula_path.read_text(encoding="utf-8")
    assert 'url "new_url"' in content
    assert 'sha256 "new_sha"' in content
    assert 'resource "dep" do' in content


def test_build_resource_blocks_parses_pinned_requirements(mocker, tmp_path):
    reqs = tmp_path / "reqs.txt"
    reqs.write_text(
        "# comment\n"
        "-e .\n"
        "\n"
        "target==1.0.0\n"
        "requests[socks]==2.32.3 ; python_version >= '3.8'\n"
        "idna==3.10\n",
        encoding="utf-8",
    )
    sdist = mocker.patch(
        "scripts._brew_utils.get_pypi_sdist",
        side_effect=lambda pkg, version: (f"{pkg}-{version}.tar.gz", f"sha_{pkg}"),
    )

    blocks = _brew_utils.build_resource_blocks(reqs, "Target")

    assert [c.args for c in sdist.call_args_list] == [
        ("requests", "2.32.3"),
        ("idna", "3.10"),
    ]
    assert blocks == [
        '  resource "requests" do\n    url "requests-2.32.3.tar.gz"\n    sha256 "sha_requests"\n  end',
        '  resource "idna" do\n    url "idna-3.10.tar.gz"\n    sha256 "sha_idna"\n  end',
    ]


def test_build_resource_blocks_excludes_root_by_canonical_name(mocker, tmp_path):
    reqs = tmp_path / "reqs.txt"
    reqs.write_text("my-tool==1.0.0\ndep==2.0\n", encoding="utf-8")
    mocker.patch("scripts._brew_utils.get_pypi_sdist", return_value=("u", "s"))

    blocks = _brew_utils.build_resource_blocks(reqs, "My_Tool")

    assert len(blocks) == 1
    assert 'resource "dep"' in blocks[0]


@pytest.mark.parametrize(
    "line",
    ["pkg @ git+https://example.com/pkg", "-e ./packages/pkg", "./packages/pkg"],
)
def test_build_resource_blocks_rejects_dependencies_not_on_pypi(mocker, tmp_path, line):
    reqs = tmp_path / "reqs.txt"
    reqs.write_text(f"{line}\n", encoding="utf-8")
    sdist = mocker.patch("scripts._brew_utils.get_pypi_sdist")

    with pytest.raises(SystemExit, match="Can't package") as error:
        _brew_utils.build_resource_blocks(reqs, "root")
    assert line in str(error.value)
    sdist.assert_not_called()


def test_build_resource_blocks_rejects_conflicting_pins(mocker, tmp_path):
    reqs = tmp_path / "reqs.txt"
    reqs.write_text(
        "numpy==2.0.2 ; python_version < '3.10'\nnumpy==2.5.4\n", encoding="utf-8"
    )
    mocker.patch("scripts._brew_utils.get_pypi_sdist", return_value=("u", "s"))

    with pytest.raises(SystemExit, match="Conflicting pins for numpy"):
        _brew_utils.build_resource_blocks(reqs, "root")


def test_build_resource_blocks_skips_identical_duplicates(mocker, tmp_path):
    reqs = tmp_path / "reqs.txt"
    reqs.write_text("Dep==1.0\ndep==1.0\n", encoding="utf-8")
    sdist = mocker.patch("scripts._brew_utils.get_pypi_sdist", return_value=("u", "s"))

    assert len(_brew_utils.build_resource_blocks(reqs, "root")) == 1
    sdist.assert_called_once()


@pytest.mark.parametrize(
    ("name", "expected"),
    [("My_Pkg", "my-pkg"), ("zope.interface", "zope-interface"), ("a--b__c", "a-b-c")],
)
def test_canonical_name(name, expected):
    assert _brew_utils.canonical_name(name) == expected


def test_target_resolution_args_uses_formula_python(tmp_path):
    formula = tmp_path / "f.rb"
    formula.write_text(
        'class F < Formula\n  depends_on "rust" => :build\n  depends_on "python@3.13"\nend',
        encoding="utf-8",
    )

    assert _brew_utils.target_resolution_args(formula) == [
        "--python-platform",
        "aarch64-apple-darwin",
        "--python-version",
        "3.13",
    ]


def test_target_resolution_args_without_python_dependency(tmp_path, capsys):
    formula = tmp_path / "f.rb"
    formula.write_text("class F < Formula\nend", encoding="utf-8")

    assert _brew_utils.target_resolution_args(formula) == [
        "--python-platform",
        "aarch64-apple-darwin",
    ]
    assert 'No depends_on "python@X.Y"' in capsys.readouterr().err


def test_find_sdist():
    assert _brew_utils.find_sdist({"urls": [{"packagetype": "bdist_wheel"}]}) is None
    assert _brew_utils.find_sdist(
        {
            "urls": [
                {"packagetype": "sdist", "url": "u", "digests": {"sha256": "s"}},
            ]
        }
    ) == ("u", "s")


@pytest.mark.parametrize(
    ("formula", "missing"),
    [
        (
            'class T < Formula\n  sha256 "s"\n  # RESOURCE_BLOCK_START\n  # RESOURCE_BLOCK_END\nend',
            "url",
        ),
        (
            'class T < Formula\n  url "u"\n  # RESOURCE_BLOCK_START\n  # RESOURCE_BLOCK_END\nend',
            "sha256",
        ),
        ('class T < Formula\n  url "u"\n  sha256 "s"\nend', "RESOURCE_BLOCK_START"),
    ],
)
def test_splice_formula_fails_when_target_missing(tmp_path, formula, missing):
    formula_path = tmp_path / "formula.rb"
    formula_path.write_text(formula, encoding="utf-8")

    with pytest.raises(SystemExit, match=missing):
        _brew_utils.splice_formula(formula_path, "new_url", "new_sha", "")
    assert formula_path.read_text(encoding="utf-8") == formula


def test_splice_formula_keeps_backslashes_literal(tmp_path):
    formula_path = tmp_path / "formula.rb"
    formula_path.write_text(
        'class T < Formula\n  url "u"\n  sha256 "s"\n  # RESOURCE_BLOCK_START\n  # RESOURCE_BLOCK_END\nend',
        encoding="utf-8",
    )

    _brew_utils.splice_formula(formula_path, r"https://x/a\1b", "sha", r"  # \g<0>")

    content = formula_path.read_text(encoding="utf-8")
    assert r'url "https://x/a\1b"' in content
    assert r"  # \g<0>" in content


def test_get_caller_project_name_pep621(tmp_path):
    (tmp_path / "pyproject.toml").write_text(
        '[project]\nname = "pep621-pkg"\n', encoding="utf-8"
    )
    assert _brew_utils.get_caller_project_name(tmp_path) == "pep621-pkg"


def test_get_caller_project_name_poetry(tmp_path):
    (tmp_path / "pyproject.toml").write_text(
        '[tool.poetry]\nname = "poetry-pkg"\n', encoding="utf-8"
    )
    assert _brew_utils.get_caller_project_name(tmp_path) == "poetry-pkg"


def test_get_caller_project_name_flit(tmp_path):
    (tmp_path / "pyproject.toml").write_text(
        '[tool.flit.metadata]\nmodule = "flit-pkg"\n', encoding="utf-8"
    )
    assert _brew_utils.get_caller_project_name(tmp_path) == "flit-pkg"


def test_get_caller_project_name_missing_or_invalid(tmp_path):
    assert _brew_utils.get_caller_project_name(tmp_path) is None

    (tmp_path / "pyproject.toml").write_text("invalid [ toml", encoding="utf-8")
    assert _brew_utils.get_caller_project_name(tmp_path) is None


def test_resolve_and_validate_formula_full_inference(tmp_path):
    caller_dir = tmp_path / "caller"
    caller_dir.mkdir()
    (caller_dir / "pyproject.toml").write_text(
        '[project]\nname = "my-cli"\n', encoding="utf-8"
    )

    tap_dir = tmp_path / "tap"
    formula_dir = tap_dir / "Formula"
    formula_dir.mkdir(parents=True)
    formula_file = formula_dir / "my-cli.rb"
    formula_file.touch()

    pkg, formula, rel = _brew_utils.resolve_and_validate_formula(
        caller_dir=caller_dir,
        tap_dir=tap_dir,
    )

    assert pkg == "my-cli"
    assert formula == formula_file.resolve()
    assert rel == "Formula/my-cli.rb"


def test_resolve_and_validate_formula_package_mismatch(tmp_path):
    caller_dir = tmp_path / "caller"
    caller_dir.mkdir()
    (caller_dir / "pyproject.toml").write_text(
        '[project]\nname = "actual-cli"\n', encoding="utf-8"
    )

    with pytest.raises(SystemExit) as exc_info:
        _brew_utils.resolve_and_validate_formula(
            caller_dir=caller_dir,
            package_name="wrong-cli",
        )

    err = str(exc_info.value)
    assert "Package name mismatch!" in err
    assert "Caller repository defines project: 'actual-cli'" in err
    assert "Workflow input 'package_name' was:  'wrong-cli'" in err


def test_resolve_and_validate_formula_custom_formula_path(tmp_path):
    formula_path = tmp_path / "other-cli.rb"
    formula_path.touch()

    pkg, formula, rel = _brew_utils.resolve_and_validate_formula(
        formula_path=formula_path,
        package_name="my-cli",
    )

    assert pkg == "my-cli"
    assert formula == formula_path.resolve()
    assert rel == str(formula_path)


def test_resolve_and_validate_formula_could_not_determine(tmp_path):
    caller_dir = tmp_path / "empty_caller"
    caller_dir.mkdir()

    with pytest.raises(SystemExit) as exc_info:
        _brew_utils.resolve_and_validate_formula(caller_dir=caller_dir)

    assert "Could not determine package name!" in str(exc_info.value)


def test_resolve_and_validate_formula_not_found(tmp_path):
    caller_dir = tmp_path / "caller"
    caller_dir.mkdir()
    (caller_dir / "pyproject.toml").write_text(
        '[project]\nname = "my-cli"\n', encoding="utf-8"
    )

    tap_dir = tmp_path / "tap"
    tap_dir.mkdir()

    with pytest.raises(SystemExit) as exc_info:
        _brew_utils.resolve_and_validate_formula(
            caller_dir=caller_dir,
            tap_dir=tap_dir,
        )

    err = str(exc_info.value)
    assert "Formula not found" in err
    assert "Formula/my-cli.rb" in err


@pytest.mark.parametrize("github", ["true", "false"])
def test_log_annotations_escape_command_data(monkeypatch, capsys, github):
    monkeypatch.setenv("GITHUB_ACTIONS", github)
    _brew_utils.log("Request 50% failed\r\n::error::extra", level="warning")
    output = capsys.readouterr()
    if github == "true":
        assert output.out == "::warning::Request 50%25 failed%0D%0A::error::extra\n"
        assert output.err == ""
    else:
        assert output.out == ""
        assert output.err.startswith("[warning] Request 50% failed")
        assert "\n::error::" not in output.err


@pytest.mark.parametrize("github", ["true", "false"])
def test_log_group_closes_on_failure(monkeypatch, capsys, github):
    monkeypatch.setenv("GITHUB_ACTIONS", github)
    with (
        pytest.raises(ValueError, match="failed"),
        _brew_utils.log_group("Fetch release"),
    ):
        raise ValueError("failed")
    output = capsys.readouterr().out
    if github == "true":
        assert output == "::group::Fetch release\n::endgroup::\n"
    else:
        assert output == "\n[phase]   Fetch release\n"


@pytest.mark.parametrize(
    ("error", "code", "message"),
    [
        (SystemExit("Missing formula"), 1, "Missing formula"),
        (TimeoutError("PyPI timeout"), 1, "PyPI timeout"),
        (KeyboardInterrupt(), 130, "interrupted"),
        (SystemExit(2), 2, "status 2"),
    ],
)
def test_run_logged_reports_failure(monkeypatch, capsys, error, code, message):
    monkeypatch.setenv("GITHUB_ACTIONS", "true")

    def fail():
        with _brew_utils.log_group("Update"):
            raise error

    with pytest.raises(SystemExit) as exc:
        _brew_utils.run_logged(fail)
    assert exc.value.code == code
    output = capsys.readouterr().out
    assert output.index("::endgroup::") < output.index("::error::")
    assert message in output


def test_run_logged_help_is_not_an_error(monkeypatch, capsys):
    monkeypatch.setenv("GITHUB_ACTIONS", "true")

    def help_exit():
        raise SystemExit(0)

    with pytest.raises(SystemExit) as exc:
        _brew_utils.run_logged(help_exit)
    assert exc.value.code == 0
    assert capsys.readouterr().out == ""


@pytest.mark.parametrize("github", ["true", "false"])
def test_write_summary_appends_only_in_actions(monkeypatch, tmp_path, github):
    monkeypatch.setenv("GITHUB_ACTIONS", github)
    summary = tmp_path / "summary.md"
    summary.write_text("Existing summary\n")
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary))
    _brew_utils.write_summary("pkg|<name>", "v1.0.0", "Formula/pkg.rb", 3)
    content = summary.read_text()
    assert content.startswith("Existing summary\n")
    if github == "true":
        assert "pkg&#124;&lt;name&gt;" in content
        assert "v1.0.0" in content
        assert "Formula/pkg.rb" in content
        assert "| Python resources | 3 |" in content
        assert "Audit, commit, and push run in a later step." in content
    else:
        assert content == "Existing summary\n"


def test_write_summary_failure_is_nonfatal(monkeypatch, tmp_path, capsys):
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(tmp_path / "missing" / "summary.md"))
    _brew_utils.write_summary("pkg", "1.0", "pkg.rb", 0)
    assert "::warning::Could not write job summary" in capsys.readouterr().out
