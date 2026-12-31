#!/usr/bin/env python3
"""Fail when GitHub Actions caches overflow, instead of leaving CI to get slow.

GitHub evicts caches without telling anyone once a repository passes 10 GB, so
usage alone can look healthy afterwards. This fails when a Rust cache that
should be on the default branch is gone, or when usage is close to the limit.
The scheduled run's failure notification is the alert. With --repair it also
starts the workflow that saves a missing cache again.

A cache unused for 7 days expires, so one is only expected when the job that
saves it succeeded on the branch within that time.

It needs only the standard library and the gh CLI, with a token that has the
actions: read permission, or actions: write to repair.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

# GitHub deletes a cache that nothing has used for this long.
EXPIRY = timedelta(days=7)
GB = 1_000_000_000
# GitHub starts evicting caches once a repository passes this.
LIMIT_GB = 10
# Usage above this is reported before it reaches the limit.
THRESHOLD_GB = 9.5
# A cache that goes missing again this soon after a repair means the repository
# is too full to hold it, and rebuilding it would only evict another one.
REPAIR_COOLDOWN = timedelta(days=3)
# Who GitHub says started a run that a workflow's own token dispatched.
REPAIR_ACTOR = "github-actions[bot]"


@dataclass(frozen=True)
class Target:
    """A Rust cache that the branch should hold, and the job that saves it."""

    name: str
    # The Swatinem/rust-cache key up to its two hashes: v0-rust-<key>-<job id>-
    prefix: str
    workflow: str
    # The job's name in the API. A called workflow's jobs are listed as
    # "<caller job> / <job name>", so this is matched as the end of the name.
    job: str
    # Workflow inputs, as name=value, that make a rebuild do nothing else.
    inputs: tuple[str, ...] = ()


def parse_targets(raw: str) -> tuple[Target, ...]:
    """Parse a JSON list of cache target definitions."""
    data = json.loads(raw)
    if not isinstance(data, list) or not data:
        raise ValueError("targets must be a non-empty JSON list")
    targets: list[Target] = []
    for index, entry in enumerate(data):
        if not isinstance(entry, dict):
            raise ValueError(f"target {index} must be a JSON object")
        for field in ("name", "prefix", "workflow", "job"):
            if not isinstance(entry.get(field), str) or not entry[field]:
                raise ValueError(f"target {index} is missing a non-empty {field!r}")
        raw_inputs = entry.get("inputs", [])
        if not isinstance(raw_inputs, list) or not all(
            isinstance(item, str) for item in raw_inputs
        ):
            raise ValueError(f"target {index} inputs must be a list of strings")
        targets.append(
            Target(
                name=entry["name"],
                prefix=entry["prefix"],
                workflow=entry["workflow"],
                job=entry["job"],
                inputs=tuple(raw_inputs),
            )
        )
    return tuple(targets)


# Runs GET on an API path under the repository and returns the decoded pages.
Fetch = Callable[[str], list[dict[str, Any]]]
# Starts a workflow on the branch with its inputs.
Dispatch = Callable[[str, tuple[str, ...]], None]


def gh_fetch(repo: str) -> Fetch:
    def fetch(path: str) -> list[dict[str, Any]]:
        output = subprocess.run(
            ["gh", "api", "--paginate", "--slurp", f"repos/{repo}/{path}"],
            check=True,
            stdout=subprocess.PIPE,
            text=True,
        ).stdout
        pages: list[dict[str, Any]] = json.loads(output)
        return pages

    return fetch


def dispatch_args(workflow: str, branch: str, inputs: tuple[str, ...]) -> list[str]:
    fields = [arg for value in inputs for arg in ("-f", value)]
    return ["gh", "workflow", "run", workflow, "--ref", branch, *fields]


def gh_dispatch(repo: str, branch: str) -> Dispatch:
    def dispatch(workflow: str, inputs: tuple[str, ...]) -> None:
        subprocess.run(
            [*dispatch_args(workflow, branch, inputs), "--repo", repo], check=True
        )

    return dispatch


def parse_time(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


class Runs:
    """The recent runs of each workflow on the branch, fetched when first needed."""

    def __init__(
        self, fetch: Fetch, branch: str, now: datetime, targets: Sequence[Target]
    ) -> None:
        self.fetch = fetch
        self.branch = branch
        self.now = now
        self.targets = targets
        self._runs: dict[str, list[dict[str, Any]]] = {}
        self._jobs: dict[int, list[dict[str, Any]]] = {}

    def recent(self, workflow: str) -> list[dict[str, Any]]:
        """Return the branch's runs that could have used a live cache, newest first."""
        if workflow not in self._runs:
            # A day more than the expiry, for a run that waited for a runner.
            since = (self.now - EXPIRY - timedelta(days=1)).strftime("%Y-%m-%d")
            pages = self.fetch(
                f"actions/workflows/{workflow}/runs"
                f"?branch={self.branch}&created=%3E%3D{since}&per_page=100"
            )
            # A pull request from a fork's main branch has the same branch name.
            self._runs[workflow] = [
                run
                for page in pages
                for run in page["workflow_runs"]
                if not run["event"].startswith("pull_request")
            ]
        return self._runs[workflow]

    def jobs(self, run_id: int) -> list[dict[str, Any]]:
        if run_id not in self._jobs:
            pages = self.fetch(f"actions/runs/{run_id}/jobs?per_page=100")
            self._jobs[run_id] = [job for page in pages for job in page["jobs"]]
        return self._jobs[run_id]

    def last_success(self, target: Target) -> datetime | None:
        """Return when the target's job last started a run it then passed.

        Only jobs that finished before the caches were listed count, so one that
        saves its cache while this check runs is not reported as missing.
        """
        for run in self.recent(target.workflow):
            for job in self.jobs(run["id"]):
                name = job["name"]
                if name != target.job and not name.endswith(f" / {target.job}"):
                    continue
                if job["conclusion"] != "success":
                    continue
                started = parse_time(job["started_at"])
                if (
                    parse_time(job["completed_at"]) <= self.now
                    and self.now - started < EXPIRY
                ):
                    return started
        return None

    def unfinished(self, workflow: str) -> bool:
        return any(run["status"] != "completed" for run in self.recent(workflow))

    def in_progress(self) -> bool:
        return any(
            self.unfinished(w) for w in sorted({t.workflow for t in self.targets})
        )

    def repaired_recently(self, workflow: str) -> bool:
        return any(
            run["event"] == "workflow_dispatch"
            and run["actor"]["login"] == REPAIR_ACTOR
            and self.now - parse_time(run["created_at"]) < REPAIR_COOLDOWN
            for run in self.recent(workflow)
        )


def repair(
    target: Target, runs: Runs, dispatch: Dispatch, started: dict[str, str]
) -> str:
    """Start the workflow that saves a missing cache, once, and say what happened."""
    workflow = target.workflow
    # Multiple targets can share one workflow, so one run repairs them all.
    if workflow not in started:
        if runs.unfinished(workflow):
            started[workflow] = f"Not rebuilding: {workflow} is already running."
        elif runs.repaired_recently(workflow):
            started[workflow] = (
                f"Not rebuilding: {workflow} was rebuilt in the last "
                f"{REPAIR_COOLDOWN.days} days, so the repository is too full to "
                "keep every cache."
            )
        else:
            try:
                dispatch(workflow, target.inputs)
                started[workflow] = f"Started {workflow} to save it again."
            except subprocess.CalledProcessError as error:
                started[workflow] = f"Starting {workflow} failed: {error}."
    return started[workflow]


@dataclass(frozen=True)
class Report:
    errors: list[str]
    warnings: list[str]
    summary: str


def check(
    fetch: Fetch,
    targets: Sequence[Target],
    branch: str,
    threshold_gb: float,
    now: datetime,
    dispatch: Dispatch | None = None,
) -> Report:
    caches = [
        cache
        for page in fetch("actions/caches?per_page=100")
        for cache in page["actions_caches"]
    ]
    ref = f"refs/heads/{branch}"
    on_branch = [cache for cache in caches if cache["ref"] == ref]
    runs = Runs(fetch, branch, now, targets)
    errors: list[str] = []
    warnings: list[str] = []
    rows: list[str] = []
    started: dict[str, str] = {}

    for target in targets:
        found = [c for c in on_branch if c["key"].startswith(target.prefix)]
        if found:
            newest = max(found, key=lambda c: parse_time(c["created_at"]))
            rows.append(
                f"| {target.name} | {newest['size_in_bytes'] / GB:.2f} GB "
                f"| {len(found)} | OK |"
            )
            continue
        succeeded = runs.last_success(target)
        if succeeded is None:
            status = "Missing, not expected"
            warnings.append(
                f"No {target.name} cache on {branch}. Its job has not passed there "
                f"in the last {EXPIRY.days} days, so it may have expired."
            )
        else:
            status = "**Missing**"
            if dispatch is None:
                command = dispatch_args(target.workflow, branch, target.inputs)
                action = f"Save it again with `{' '.join(command)}`."
            else:
                action = repair(target, runs, dispatch, started)
            errors.append(
                f"No {target.name} cache on {branch}, though its job passed there on "
                f"{succeeded:%Y-%m-%d %H:%M} UTC: GitHub evicted it, or it was never "
                f"saved. {action}"
            )
        rows.append(f"| {target.name} | none | 0 | {status} |")

    total = sum(cache["size_in_bytes"] for cache in caches)
    if total > threshold_gb * GB:
        message = (
            f"Caches use {total / GB:.2f} GB, above the {threshold_gb:g} GB threshold "
            f"(GitHub evicts past {LIMIT_GB} GB). See `gh cache list --limit 100 "
            "--sort size_in_bytes`."
        )
        # A lockfile change saves every cache again before the old ones are
        # pruned, which is not worth an alert until the runs are over. Past the
        # limit it is, because GitHub can evict before the pruning happens.
        if total <= LIMIT_GB * GB and runs.in_progress():
            warnings.append(f"{message} Runs on {branch} have not finished pruning.")
        else:
            errors.append(message)

    lines = [
        "## GitHub Actions caches",
        "",
        f"{'**Failed.**' if errors else 'Passed.'} {total / GB:.2f} GB in "
        f"{len(caches)} caches, threshold {threshold_gb:g} GB.",
        "",
        f"| Rust cache on {branch} | Newest size | Copies | Status |",
        "| --- | --- | --- | --- |",
        *rows,
    ]
    for heading, messages in (("Errors", errors), ("Warnings", warnings)):
        if messages:
            lines += ["", f"### {heading}", "", *(f"- {m}" for m in messages)]
    return Report(errors, warnings, "\n".join(lines) + "\n")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument(
        "--repo",
        default=os.environ.get("GITHUB_REPOSITORY", ""),
        help="owner/name (default: $GITHUB_REPOSITORY)",
    )
    parser.add_argument(
        "--targets-json",
        default=os.environ.get("CACHE_HEALTH_TARGETS", ""),
        help="JSON list of {name, prefix, workflow, job, inputs?} objects",
    )
    parser.add_argument("--branch", default="main")
    parser.add_argument("--threshold-gb", type=float, default=THRESHOLD_GB)
    parser.add_argument(
        "--repair",
        action="store_true",
        help="start the workflow that saves a missing cache",
    )
    args = parser.parse_args(argv)
    if not args.repo:
        parser.error("--repo is required outside GitHub Actions")
    if not args.targets_json:
        parser.error("--targets-json (or $CACHE_HEALTH_TARGETS) is required")
    try:
        targets = parse_targets(args.targets_json)
    except (json.JSONDecodeError, ValueError) as error:
        parser.error(f"invalid --targets-json: {error}")

    report = check(
        gh_fetch(args.repo),
        targets,
        args.branch,
        args.threshold_gb,
        datetime.now(timezone.utc),  # noqa: UP017
        gh_dispatch(args.repo, args.branch) if args.repair else None,
    )
    print(report.summary)
    if os.environ.get("GITHUB_ACTIONS"):
        for message in report.errors:
            print(f"::error title=Actions caches::{message}")
        for message in report.warnings:
            print(f"::warning title=Actions caches::{message}")
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with Path(summary).open("a", encoding="utf-8") as output:
            output.write(report.summary)
    return 1 if report.errors else 0


if __name__ == "__main__":
    sys.exit(main())
