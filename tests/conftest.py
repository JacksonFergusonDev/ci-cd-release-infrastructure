import os

import pytest

# Git exports GIT_DIR and related variables to hooks, for example when a
# pre-push hook runs pytest from a worktree. Inherited, they point the tests'
# `git` calls at this repository instead of their temporary ones: a fixture's
# `git init --bare` then marks this checkout bare. Clear them at import, before
# any fixture of any scope runs.
for _var in (
    "GIT_DIR",
    "GIT_WORK_TREE",
    "GIT_INDEX_FILE",
    "GIT_COMMON_DIR",
    "GIT_OBJECT_DIRECTORY",
    "GIT_ALTERNATE_OBJECT_DIRECTORIES",
    "GIT_PREFIX",
):
    os.environ.pop(_var, None)

# The developer's own settings, such as tag.gpgSign, change what Git does.
os.environ["GIT_CONFIG_GLOBAL"] = os.devnull


@pytest.fixture(autouse=True)
def _isolate_github_actions_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """Run every test as a local run, even on a GitHub Actions runner.

    The scripts switch output format on GITHUB_ACTIONS and append to the files
    named by GITHUB_OUTPUT / GITHUB_STEP_SUMMARY. Tests that need Actions
    behavior set these explicitly.
    """
    for var in ("GITHUB_ACTIONS", "GITHUB_OUTPUT", "GITHUB_STEP_SUMMARY"):
        monkeypatch.delenv(var, raising=False)
