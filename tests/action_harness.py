"""Run a composite action's inline `run:` step under bash, as a runner would.

The step runs with `bash --noprofile --norc -eo pipefail`, the step's own
`env:` overridden by the test's, GitHub's file commands pointed at temporary
files, and stub commands first on PATH. Steps must read inputs through `env:`
rather than `${{ }}` in the script (zizmor enforces this), so the script runs
unchanged.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parent.parent
ACTIONS_DIR = ROOT / ".github" / "actions"

# Records each call's arguments, one line per call, then runs the stub's body.
_STUB = """#!/usr/bin/env bash
printf '%s\\n' "$*" >> "{log}"
{body}
"""


@dataclass
class StepResult:
    """What a step did: exit code, output, file commands and stub calls."""

    returncode: int
    stdout: str
    stderr: str
    outputs: dict[str, str]
    env: dict[str, str]
    path: list[str]
    summary: str
    calls: dict[str, list[str]]


def load_step(action: str, step_id: str) -> dict[str, Any]:
    """Return the step with `id: step_id` from an action."""
    data = yaml.safe_load(
        (ACTIONS_DIR / action / "action.yml").read_text(encoding="utf-8")
    )
    for step in data["runs"]["steps"]:
        if step.get("id") == step_id:
            assert step.get("shell") == "bash", f"{action}/{step_id} isn't a bash step"
            return dict(step)
    raise KeyError(f"{action} has no step with id {step_id}")


def parse_outputs(text: str) -> dict[str, str]:
    """Parse a GITHUB_OUTPUT file, including `name<<DELIM` multi-line values."""
    outputs: dict[str, str] = {}
    lines = iter(text.splitlines())
    for line in lines:
        if "<<" in line and ("=" not in line or line.index("<<") < line.index("=")):
            name, delimiter = line.split("<<", 1)
            value: list[str] = []
            for inner in lines:
                if inner == delimiter:
                    break
                value.append(inner)
            outputs[name] = "\n".join(value)
        elif "=" in line:
            name, value_text = line.split("=", 1)
            outputs[name] = value_text
    return outputs


def run_step(
    action: str,
    step_id: str,
    tmp_path: Path,
    *,
    env: dict[str, str] | None = None,
    stubs: dict[str, str] | None = None,
    cwd: Path | None = None,
    isolated_path: bool = False,
) -> StepResult:
    """Run one bash step of `action` and return what it did.

    `stubs` maps a command name to a bash body run after its arguments are logged.
    `isolated_path` leaves only the stubs and the system directories on PATH, so
    tools installed on this machine (rustup, say) are hidden.
    """
    step = load_step(action, step_id)
    script = step["run"]
    assert "${{" not in script, (
        f"{action}/{step_id} expands an expression inside its script"
    )
    work = tmp_path / f"harness-{action}-{step_id}"
    bin_dir = work / "bin"
    bin_dir.mkdir(parents=True)
    log_dir = work / "calls"
    log_dir.mkdir()
    for name, body in (stubs or {}).items():
        stub = bin_dir / name
        stub.write_text(_STUB.format(log=log_dir / name, body=body), encoding="utf-8")
        stub.chmod(0o755)
    output_file = work / "github_output"
    summary_file = work / "step_summary"
    env_file = work / "github_env"
    path_file = work / "github_path"
    for file in (output_file, summary_file, env_file, path_file):
        file.touch()
    full_env = {
        "PATH": os.pathsep.join(
            [str(bin_dir), "/usr/bin", "/bin"]
            if isolated_path
            else [str(bin_dir), os.environ["PATH"]]
        ),
        "HOME": str(work),
        "GITHUB_OUTPUT": str(output_file),
        "GITHUB_STEP_SUMMARY": str(summary_file),
        "GITHUB_ENV": str(env_file),
        "GITHUB_PATH": str(path_file),
        "RUNNER_OS": "Linux",
        "RUNNER_ARCH": "X64",
        "GITHUB_ACTION_PATH": str(ACTIONS_DIR / action),
        "GITHUB_REPOSITORY": "owner/repo",
        "GITHUB_REF": "refs/heads/main",
        "RUNNER_TEMP": str(work),
    }
    # The step's own env holds expressions; tests give the values they need.
    full_env.update(dict.fromkeys(step.get("env") or {}, ""))
    full_env.update(env or {})
    bash = shutil.which("bash")
    assert bash, "bash is required to run action steps"
    result = subprocess.run(
        [bash, "--noprofile", "--norc", "-eo", "pipefail", "-c", script],
        capture_output=True,
        text=True,
        env=full_env,
        cwd=cwd or work,
        check=False,
    )
    calls = {
        path.name: path.read_text(encoding="utf-8").splitlines()
        for path in log_dir.iterdir()
    }
    return StepResult(
        returncode=result.returncode,
        stdout=result.stdout,
        stderr=result.stderr,
        outputs=parse_outputs(output_file.read_text(encoding="utf-8")),
        env=parse_outputs(env_file.read_text(encoding="utf-8")),
        path=path_file.read_text(encoding="utf-8").splitlines(),
        summary=summary_file.read_text(encoding="utf-8"),
        calls=calls,
    )
