"""Contract tests between this repository's workflows, actions and README.

actionlint skips this repository's own `$/` action references and doesn't read
`action.yml` at all, so nothing else checks that a caller passes inputs an
action declares, that every required input is passed, or that the outputs a
step reads exist. These tests parse the YAML and check those wires, including
the copy-paste examples in the README.
"""

from __future__ import annotations

import re
import textwrap
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
import yaml

ROOT = Path(__file__).resolve().parent.parent
ACTIONS_DIR = ROOT / ".github" / "actions"
WORKFLOWS_DIR = ROOT / ".github" / "workflows"
REPO = "JacksonFergusonDev/ci-cd-release-infrastructure"

_LOCAL_ACTION = re.compile(
    rf"^(?:\$|\.|{re.escape(REPO)})/\.github/actions/([\w-]+)(?:@\S+)?$"
)
_LOCAL_WORKFLOW = re.compile(
    rf"^(?:\$|\.|{re.escape(REPO)})/\.github/workflows/([\w.-]+\.ya?ml)(?:@\S+)?$"
)
_INPUT_REF = re.compile(r"\binputs\.([A-Za-z0-9_-]+)")
_STEP_OUTPUT_REF = re.compile(r"\bsteps\.([\w-]+)\.outputs\.([\w-]+)")
_NEEDS_OUTPUT_REF = re.compile(r"\bneeds\.([\w-]+)\.outputs\.([\w-]+)")
_SCRIPT_REF = re.compile(
    r"(?:GITHUB_ACTION_PATH/\.\./\.\./\.\.|REPO_ROOT)/(scripts/[\w./-]+\.py)"
)
_YAML_BLOCK = re.compile(r"^([ \t]*)```ya?ml\n(.*?)^\1```", re.MULTILINE | re.DOTALL)


def _load(path: Path) -> dict[str, Any]:
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    assert isinstance(data, dict), f"{path} isn't a YAML mapping"
    return data


ACTIONS: dict[str, dict[str, Any]] = {
    path.parent.name: _load(path) for path in sorted(ACTIONS_DIR.glob("*/action.yml"))
}
WORKFLOWS: dict[str, dict[str, Any]] = {
    path.name: _load(path) for path in sorted(WORKFLOWS_DIR.glob("*.yml"))
}


def _triggers(workflow: dict[Any, Any]) -> dict[str, Any]:
    # PyYAML reads a bare `on:` key as the boolean True.
    triggers = workflow.get("on", workflow.get(True)) or {}
    return triggers if isinstance(triggers, dict) else {}


def _workflow_call(workflow: dict[str, Any]) -> dict[str, Any] | None:
    call = _triggers(workflow).get("workflow_call", False)
    if call is False:
        return None
    return call or {}


REUSABLE: dict[str, dict[str, Any]] = {
    name: call
    for name, data in WORKFLOWS.items()
    if (call := _workflow_call(data)) is not None
}


def _readme_blocks() -> list[tuple[int, dict[str, Any]]]:
    text = (ROOT / "README.md").read_text(encoding="utf-8")
    blocks = []
    for match in _YAML_BLOCK.finditer(text):
        line = text.count("\n", 0, match.start()) + 1
        data = yaml.safe_load(textwrap.dedent(match.group(2)))
        if isinstance(data, list):
            data = {"steps": data}  # a snippet of steps
        if isinstance(data, dict):
            blocks.append((line, data))
    return blocks


@dataclass(frozen=True)
class Call:
    """A step or job that uses one of this repository's actions or workflows."""

    where: str
    kind: str  # "action" or "workflow"
    name: str
    with_keys: frozenset[str]

    def __str__(self) -> str:
        return f"{self.where} -> {self.name}"


def _steps_of(jobs_or_steps: Any) -> Iterator[dict[str, Any]]:
    for step in jobs_or_steps or []:
        if isinstance(step, dict):
            yield step


def _calls_in(where: str, data: dict[str, Any]) -> Iterator[Call]:
    """Find local action and workflow uses in a workflow, action or README snippet."""
    jobs = data.get("jobs") or {}
    steps: list[tuple[str, dict[str, Any]]] = []
    if isinstance(jobs, dict):
        for job_name, job in jobs.items():
            if not isinstance(job, dict):
                continue
            uses = job.get("uses", "")
            if match := _LOCAL_WORKFLOW.match(uses):
                yield Call(
                    f"{where} job {job_name}",
                    "workflow",
                    match.group(1),
                    frozenset(job.get("with") or {}),
                )
            steps += [
                (f"{where} job {job_name}", step)
                for step in _steps_of(job.get("steps"))
            ]
    runs = data.get("runs") or {}
    steps += [
        (where, step)
        for step in _steps_of(runs.get("steps") if isinstance(runs, dict) else None)
    ]
    steps += [(where, step) for step in _steps_of(data.get("steps"))]
    if "uses" in data and "jobs" not in data:
        steps.append((where, data))
    for step_where, step in steps:
        if match := _LOCAL_ACTION.match(step.get("uses", "")):
            label = f"{step_where} step {step.get('name') or step.get('id') or step['uses']}"
            yield Call(
                label, "action", match.group(1), frozenset(step.get("with") or {})
            )


def _all_calls() -> list[Call]:
    calls: list[Call] = []
    for name, data in ACTIONS.items():
        calls += _calls_in(f"actions/{name}", data)
    for name, data in WORKFLOWS.items():
        calls += _calls_in(f"workflows/{name}", data)
    for line, data in _readme_blocks():
        calls += _calls_in(f"README.md:{line}", data)
    return calls


CALLS = _all_calls()


def _declared_inputs(call: Call) -> dict[str, Any]:
    if call.kind == "action":
        assert call.name in ACTIONS, f"{call}: no action {call.name}"
        return ACTIONS[call.name].get("inputs") or {}
    assert call.name in REUSABLE, f"{call}: {call.name} isn't a reusable workflow"
    return REUSABLE[call.name].get("inputs") or {}


def test_every_action_and_reusable_workflow_is_found() -> None:
    assert {
        "build-rust-binary",
        "create-draft-release",
        "verify-release",
        "rust-cache",
    } <= set(ACTIONS)
    assert {
        "verify-release.yml",
        "update-homebrew-binary.yml",
        "prune-rust-caches.yml",
    } <= set(REUSABLE)


def test_readme_examples_are_checked() -> None:
    readme_calls = [call for call in CALLS if call.where.startswith("README.md")]
    assert {call.name for call in readme_calls} >= {
        "build-rust-binary",
        "verify-release.yml",
        "create-draft-release",
        "rust-cache",
        "macos-rust-cache",
    }


@pytest.mark.parametrize("call", CALLS, ids=str)
def test_calls_pass_only_declared_inputs_and_every_required_one(call: Call) -> None:
    declared = _declared_inputs(call)
    unknown = sorted(call.with_keys - set(declared))
    assert not unknown, f"{call} passes undeclared input(s) {unknown}"
    required = {
        name
        for name, spec in declared.items()
        if (spec or {}).get("required") and "default" not in (spec or {})
    }
    missing = sorted(required - call.with_keys)
    assert not missing, f"{call} doesn't pass required input(s) {missing}"


@pytest.mark.parametrize("name", list(ACTIONS))
def test_action_inputs_are_declared_and_used(name: str) -> None:
    text = (ACTIONS_DIR / name / "action.yml").read_text(encoding="utf-8")
    declared = set(ACTIONS[name].get("inputs") or {})
    body = text.split("\nruns:", 1)[1]
    used = set(_INPUT_REF.findall(body))
    assert not used - declared, (
        f"{name} reads undeclared input(s) {sorted(used - declared)}"
    )
    assert not declared - used, (
        f"{name} declares unused input(s) {sorted(declared - used)}"
    )


@pytest.mark.parametrize("name", list(REUSABLE))
def test_reusable_workflow_inputs_are_declared_and_used(name: str) -> None:
    text = (WORKFLOWS_DIR / name).read_text(encoding="utf-8")
    declared = set(REUSABLE[name].get("inputs") or {})
    body = text.split("\njobs:", 1)[1]
    used = set(_INPUT_REF.findall(body))
    assert not used - declared, (
        f"{name} reads undeclared input(s) {sorted(used - declared)}"
    )
    assert not declared - used, (
        f"{name} declares unused input(s) {sorted(declared - used)}"
    )


def _step_outputs(steps: Any) -> dict[str, set[str] | None]:
    """Map step ids to the outputs a local action declares (None: unknown, e.g. run steps)."""
    outputs: dict[str, set[str] | None] = {}
    for step in _steps_of(steps):
        if not step.get("id"):
            continue
        match = _LOCAL_ACTION.match(step.get("uses", ""))
        outputs[step["id"]] = (
            set(ACTIONS[match.group(1)].get("outputs") or {}) if match else None
        )
    return outputs


def _check_step_refs(where: str, steps: Any, text: str) -> None:
    outputs = _step_outputs(steps)
    for step_id, output in _STEP_OUTPUT_REF.findall(text):
        assert step_id in outputs, (
            f"{where} reads steps.{step_id}, but no step has that id"
        )
        known = outputs[step_id]
        assert known is None or output in known, (
            f"{where} reads steps.{step_id}.outputs.{output}, which the action doesn't declare"
        )


@pytest.mark.parametrize("name", list(ACTIONS))
def test_action_output_and_step_references_resolve(name: str) -> None:
    runs = ACTIONS[name].get("runs") or {}
    # Only what runs, and the output values; descriptions may quote examples.
    values = [
        spec.get("value", "") for spec in (ACTIONS[name].get("outputs") or {}).values()
    ]
    _check_step_refs(
        f"actions/{name}", runs.get("steps"), yaml.safe_dump([runs, values])
    )


@pytest.mark.parametrize("name", list(WORKFLOWS))
def test_workflow_step_and_job_output_references_resolve(name: str) -> None:
    jobs: dict[str, Any] = WORKFLOWS[name].get("jobs") or {}
    job_outputs: dict[str, set[str]] = {}
    for job_name, job in jobs.items():
        if match := _LOCAL_WORKFLOW.match(job.get("uses", "")):
            job_outputs[job_name] = set(REUSABLE[match.group(1)].get("outputs") or {})
        else:
            job_outputs[job_name] = set(job.get("outputs") or {})
        _check_step_refs(
            f"workflows/{name} job {job_name}", job.get("steps"), yaml.safe_dump(job)
        )
    for job_name, output in _NEEDS_OUTPUT_REF.findall(yaml.safe_dump(jobs)):
        assert job_name in jobs, (
            f"workflows/{name} reads needs.{job_name}, but there's no such job"
        )
        assert output in job_outputs[job_name], (
            f"workflows/{name} reads needs.{job_name}.outputs.{output}, which that job doesn't set"
        )
    for out_name, spec in (REUSABLE.get(name, {}).get("outputs") or {}).items():
        for job_name, output in re.findall(
            r"\bjobs\.([\w-]+)\.outputs\.([\w-]+)", spec.get("value", "")
        ):
            assert output in job_outputs.get(job_name, set()), (
                f"workflows/{name} output {out_name} reads jobs.{job_name}.outputs.{output}, which isn't set"
            )


@pytest.mark.parametrize(
    "path",
    sorted([*ACTIONS_DIR.glob("*/action.yml"), *WORKFLOWS_DIR.glob("*.yml")]),
    ids=lambda path: path.relative_to(ROOT).as_posix(),
)
def test_referenced_scripts_exist(path: Path) -> None:
    for script in _SCRIPT_REF.findall(path.read_text(encoding="utf-8")):
        assert (ROOT / script).is_file(), (
            f"{path.relative_to(ROOT)} runs {script}, which doesn't exist"
        )
