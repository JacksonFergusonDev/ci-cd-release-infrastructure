<!-- rumdl-disable-file first-line-heading -->
<div align="center">

# CI/CD & Release Infrastructure

[![CI](https://img.shields.io/github/actions/workflow/status/JacksonFergusonDev/ci-cd-release-infrastructure/ci.yml?style=flat-square&color=white&labelColor=black&label=CI)](https://github.com/JacksonFergusonDev/ci-cd-release-infrastructure/actions/workflows/ci.yml)
[![Python](https://img.shields.io/badge/python-3.14+-white?style=flat-square&color=white&labelColor=black)](https://www.python.org/downloads/)
[![Ruff](https://img.shields.io/badge/style-ruff-white?style=flat-square&color=white&labelColor=black)](https://github.com/astral-sh/ruff)
[![Mypy](https://img.shields.io/badge/mypy-checked-white?style=flat-square&color=white&labelColor=black)](https://mypy-lang.org/)
[![prek](https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/j178/prek/master/docs/assets/badge-v0.json&style=flat-square&color=white&labelColor=black)](https://github.com/j178/prek)
[![License](https://img.shields.io/badge/license-MIT-white?style=flat-square&color=white&labelColor=black)](LICENSE)

</div>

Centralized infrastructure repository for reusable GitHub Actions workflows and deployment automation scripts. By decoupling pipeline logic and release management from application code, this repository acts as a single source of truth across projects.

---

## 🛠 Repository Contents

```text
.
├── .github/
│   ├── actions/
│   │   ├── apt-install/             # Retry stalled apt mirrors on Linux CI runners
│   │   ├── build-python-dist/       # One maturin wheel or the sdist, uploaded as wheels-<target>
│   │   ├── build-rust-binary/       # Build, version-check, archive and checksum one release target
│   │   ├── check-actions-caches/    # Internal step for cache-health.yml
│   │   ├── create-draft-release/    # Check, attest and upload release files to a draft release
│   │   ├── macos-rust-cache/        # Reusable full-target macOS Cargo cache + mtime restore
│   │   ├── macos-rust-cache-finish/ # Companion step to stamp completed macOS Cargo builds
│   │   ├── prune-rust-caches/       # Internal step for prune-rust-caches.yml
│   │   ├── publish-draft-release/   # Publish the draft, marking stable releases latest
│   │   ├── rust-cache/              # Shared Swatinem/rust-cache defaults for every Rust job
│   │   ├── rust-release-matrix/     # Release build matrix: one place that picks each target's runner
│   │   ├── rust-toolchain/          # Exact Rust release through rustup, replacing dtolnay/rust-toolchain
│   │   ├── update-formula-binary/   # Internal step for update-homebrew-binary.yml
│   │   ├── update-formula-local/    # Internal step for update-homebrew-local.yml
│   │   ├── update-formula-pypi/     # Internal step for update-homebrew.yml
│   │   └── verify-release/          # Internal step for verify-release.yml
│   └── workflows/
│       ├── cache-health.yml           # Reusable scheduled check + auto-repair for evicted Rust caches
│       ├── ci.yml                     # Internal verification pipeline
│       ├── prune-rust-caches.yml      # Reusable cleanup of superseded Rust caches
│       ├── selftest.yml               # Runs the release actions on every platform against a fixture crate
│       ├── update-homebrew.yml        # Reusable workflow for PyPI-published packages
│       ├── update-homebrew-binary.yml # Reusable workflow for prebuilt-binary releases
│       ├── update-homebrew-local.yml  # Reusable workflow using caller repository manifests
│       └── verify-release.yml         # Reusable tag, manifest, and CHANGELOG verifier
├── .pre-commit-hooks.yaml            # check-rust-cache, check-version-pins, worktree-target and one-at-a-time hooks
├── default.json                     # Shared Renovate base preset
├── rust.json                        # Shared Renovate preset for Cargo workspaces
├── tauri-rust.json                  # Shared Renovate preset for Tauri + Cargo workspaces
├── scripts/
│   ├── _brew_utils.py               # Shared PyPI querying and Homebrew splicing logic
│   ├── check_rust_cache.py          # Drift check behind the check-rust-cache hook
│   ├── check_version_pins.py        # Pin comment check behind the check-version-pins hook
│   ├── package_rust_binary.py       # Checks and archives a release binary for build-rust-binary
│   ├── prune_cargo_target.py        # Deletes build output a job's Cargo commands no longer use
│   ├── prune_rust_caches.py         # Deletes superseded Rust caches on one ref
│   ├── release.py                   # Turnkey atomic release orchestrator (uv & Cargo)
│   ├── release_files.py             # Checks the files for create-draft-release
│   ├── restore_cargo_input_times.py # Cargo/Tauri input mtime restorer for macOS caches
│   ├── rust_release_matrix.py       # Target triple → runner, archive format and labels
│   ├── tauri_release.py             # Multi-manifest + CHANGELOG release tool (Tauri & Cargo)
│   ├── update_homebrew.py           # PyPI polling & Homebrew formula dependency splicing
│   ├── update_homebrew_binary.py    # Prebuilt-binary Homebrew formula renderer & splicer
│   └── update_homebrew_local.py     # Manifest-based Homebrew formula dependency splicing
└── tests/
    ├── fixtures/hello-rs/               # Dependency-free crate the self-test builds and releases
    ├── action_harness.py                # Runs an action's inline bash step with stubbed tools
    ├── selftest_archives.py             # Checks the self-test's archives and checksums
    ├── test_action_steps.py             # Tests for the actions' inline bash steps
    ├── test_brew_utils.py               # Unit tests for shared Homebrew utilities
    ├── test_check_rust_cache.py         # Unit tests for the Rust cache drift check
    ├── test_check_version_pins.py       # Unit tests for the pin comment check
    ├── test_contracts.py                # Inputs and outputs line up across workflows, actions and README
    ├── test_package_rust_binary.py      # Unit tests for release binary packaging
    ├── test_prune_cargo_target.py       # Unit tests for build output pruning
    ├── test_prune_rust_caches.py        # Unit tests for Rust cache pruning
    ├── test_release.py                  # Unit tests for release orchestration & rollback
    ├── test_release_files.py            # Unit tests for draft release file checks
    ├── test_release_git.py              # Integration tests against real git, uv, and cargo
    ├── test_restore_cargo_input_times.py # Unit tests for macOS Rust cache mtime restoration
    ├── test_rust_release_matrix.py      # Unit tests for the release build matrix
    ├── test_tauri_release.py            # Unit and git tests for multi-manifest Tauri releases
    ├── test_update_homebrew.py          # Unit tests for PyPI synchronization
    ├── test_update_homebrew_binary.py   # Unit tests for prebuilt-binary formula updates
    └── test_update_homebrew_local.py    # Unit tests for local manifest synchronization
```

---

## 🔄 Reusable Workflows

Each workflow runs its scripts through a composite action referenced with GitHub's `$/` self-repository syntax, so the scripts always come from the same commit as the workflow you call. Pinning the workflow (`@<commit-sha>`) therefore pins everything it executes; `@main` tracks the latest changes.

### 1. Homebrew Tap Updater (`update-homebrew.yml`)

Automates synchronization of a Homebrew formula when releasing a package published to PyPI. It polls PyPI until the release is visible, extracts the source distribution checksum, pins every Python resource to the version in the caller's `uv.lock` at the release tag, and splices those resources into the target Ruby formula before running `brew audit`. Homebrew users therefore install exactly the dependency versions the caller's CI tested, and the caller must commit a `uv.lock` that is current with its `pyproject.toml`.

**Caller Workflow Usage:**

```yaml
jobs:
  sync-homebrew:
    name: Delegate Homebrew Update
    needs: build-n-publish # Ensure PyPI publishing succeeds first
    uses: JacksonFergusonDev/ci-cd-release-infrastructure/.github/workflows/update-homebrew.yml@<commit-sha> # v1.6.0
    with:
      tag: ${{ github.ref_name }}
      # Optional: automatically inferred from pyproject.toml and defaulted to Formula/<package_name>.rb
      # package_name: "target-package"
      # formula_path: "Formula/target-package.rb"
      # dry_run: true  # audit only; skip commit & push
    secrets:
      TAP_GITHUB_TOKEN: ${{ secrets.TAP_GITHUB_TOKEN }}
```

### 2. Local Manifest Homebrew Tap Updater (`update-homebrew-local.yml`)

Designed for projects that do not publish source distributions directly to PyPI or rely on local manifest exports (e.g., using `uv export`). Extracts release tarball checksums directly from GitHub releases, builds local dependency blocks, and commits the updated formula to your tap repository.

**Caller Workflow Usage:**

```yaml
jobs:
  sync-homebrew-local:
    name: Sync Local Homebrew Formula
    needs: release
    uses: JacksonFergusonDev/ci-cd-release-infrastructure/.github/workflows/update-homebrew-local.yml@<commit-sha> # v1.6.0
    with:
      tag: ${{ github.ref_name }}
      # Optional: defaults to Formula/<package_name>.rb based on caller pyproject.toml
      # formula_path: "Formula/target-cli.rb"
      # dry_run: true  # audit only; skip commit & push
    secrets:
      TAP_GITHUB_TOKEN: ${{ secrets.TAP_GITHUB_TOKEN }}
```

### 3. Prebuilt Binary Homebrew Tap Updater (`update-homebrew-binary.yml`)

Updates a Homebrew formula from prebuilt release archive artifacts (`.tar.gz` and/or `.sha256`) uploaded earlier in the caller's release workflow. Runs on `ubuntu-26.04-arm` and supports two modes:

- **Render mode** (`desc` set): generates a complete, `brew style`-clean prebuilt-binary formula (`on_macos` / `on_linux` + `on_arm` / `on_intel`, or macOS-only `Hardware::CPU.arm?`) with optional `head do` Cargo builds and runtime `depends_on` formula dependencies.
- **Splice mode** (`desc` omitted): updates `version` and each target's `url` and `sha256` in place inside an existing tap formula, preserving custom `head`, `install`, and `test` blocks.

**Caller Workflow Usage (Render Mode):**

```yaml
jobs:
  sync-homebrew:
    name: Update Homebrew formula
    needs: [verify, build-binaries, github-release]
    uses: JacksonFergusonDev/ci-cd-release-infrastructure/.github/workflows/update-homebrew-binary.yml@<commit-sha> # v1.6.0
    with:
      tag: v${{ needs.verify.outputs.version }}
      formula_path: Formula/my-cli.rb
      artifact_pattern: bin-*
      archive_template: my-cli-v{version}-{target}.tar.gz
      targets: aarch64-apple-darwin,x86_64-apple-darwin,aarch64-unknown-linux-gnu,x86_64-unknown-linux-gnu
      desc: Fast CLI tool
      license: MIT
      dry_run: ${{ github.event_name != 'push' }}
    secrets:
      TAP_GITHUB_TOKEN: ${{ secrets.TAP_GITHUB_TOKEN }}
```

### 4. Release Metadata Verifier (`verify-release.yml`)

Validates release manifests (`Cargo.toml`, `app/package.json`, `app/src-tauri/tauri.conf.json`) against the pushed tag, writes the release notes to a `notes` artifact (`notes.md`), and exposes `version` and `prerelease` outputs. In dry-run mode, validates that all manifests agree and writes the unreleased notes instead.

- `notes_source: changelog` (the default) takes the notes from the tag's `CHANGELOG.md` section, which must exist. `notes_source: git-cliff` generates them from commits with the caller's `cliff.toml` and needs no `CHANGELOG.md`.
- For a Cargo-only project, set `package_json: ''` and `tauri_conf: ''`.
- Set `targets` to get a `matrix` output for the release builds (see [Release build actions](#release-build-actions)), so no extra job is needed to compute it.

**Caller Workflow Usage:**

```yaml
jobs:
  verify:
    name: Check the tag and notes
    uses: JacksonFergusonDev/ci-cd-release-infrastructure/.github/workflows/verify-release.yml@<commit-sha> # v1.3.0
    with:
      dry_run: ${{ github.event_name != 'push' }}
      # For a Cargo CLI with git-cliff notes:
      # package_json: ''
      # tauri_conf: ''
      # notes_source: git-cliff
      # targets: aarch64-apple-darwin,x86_64-apple-darwin,x86_64-unknown-linux-gnu
```

### 5. Rust Cache Pruner (`prune-rust-caches.yml`)

Every push to the default branch saves Rust caches under new keys, and nothing deletes the old ones. Once a repository passes GitHub's 10 GB cache limit, GitHub evicts the least recently used entries, which can include the caches pull requests restore from. This workflow keeps only the newest cache per stream on the default branch and deletes the rest. A stream is one `rust-cache` key, job, OS and architecture, or one `macos-rust-cache` target and job. It leaves every other cache alone, such as pnpm or tool caches.

Run it after the jobs that save Rust caches, on pushes to the default branch only. Grant the calling job `actions: write` and nothing else is needed. GitHub checks a called workflow's permissions when the run starts, even for jobs its `if` skips, so a workflow that in turn calls your CI workflow (a release workflow, say) must grant `actions: write` on that call too, or every run of it fails at startup.

**Caller Workflow Usage:**

```yaml
jobs:
  prune-rust-caches:
    name: Prune superseded Rust caches
    if: ${{ !cancelled() && github.event_name == 'push' && github.ref == 'refs/heads/main' }}
    needs: [test, smoke] # every job that saves a Rust cache
    permissions:
      actions: write
    uses: JacksonFergusonDev/ci-cd-release-infrastructure/.github/workflows/prune-rust-caches.yml@<commit-sha> # v1.2.0
```

To see what it would delete without deleting anything, run the script locally:

```bash
python3 scripts/prune_rust_caches.py --repo owner/name --dry-run
```

### 6. Actions Cache Health & Auto-Repair (`cache-health.yml`)

GitHub silently evicts caches once a repository passes 10 GB. This workflow checks that every expected Rust cache on the default branch is present (if its job passed within the last 7 days) and that total cache usage stays below `threshold_gb` (default `9.5`). Usage over the threshold only warns while runs on the branch are unfinished, so they can prune first, but usage over GitHub's 10 GB limit always fails. When `repair: true` (the default), it also dispatches the workflow that saves any missing cache, subject to a 3-day cooldown.

**Caller Workflow Usage:**

```yaml
on:
  schedule:
    - cron: "23 14 * * *"
  workflow_dispatch:

permissions: {}

jobs:
  check:
    name: Check Actions caches
    permissions:
      actions: write
    uses: JacksonFergusonDev/ci-cd-release-infrastructure/.github/workflows/cache-health.yml@<commit-sha> # v1.6.0
    with:
      targets: >-
        [
          {"name": "macOS arm64", "prefix": "v0-rust-aarch64-apple-darwin-native-Darwin-arm64-", "workflow": "ci.yml", "job": "Rust and desktop / macOS arm64"}
        ]
```

---

## Release build actions

These composite actions hold the parts every release workflow repeats, so a fix lands once. Each repository keeps its own release workflow and the setup steps only it needs (system libraries, sidecars, signing).

- **`rust-release-matrix`** turns target triples into the build matrix. It is the one place that picks each target's runner: `x86_64-apple-darwin` is cross-compiled on the Apple silicon runner (`macos-runner`, default `macos-15`), because Intel macOS runners queue for half an hour or more. Each row has `target`, `os`, `platform` (such as `macOS x64`), `arch` (`x64` or `arm64`), `archive` (`tar.gz` or `zip`), `ext` (`''` or `.exe`) and `cross`. `verify-release.yml` runs it for you when you pass `targets`.
- **`build-rust-binary`** installs the pinned Rust release, runs `cargo build --release --locked`, checks the binary's `--version` names the release (under Rosetta for a cross-compiled `x86_64-apple-darwin` binary, when the runner has it), archives it with any `extra-files`, writes the `.sha256` and uploads both as `bin-<target>` (set `artifact-name` to change that).
- **`build-python-dist`** builds one maturin wheel for a target, or the sdist with `target: sdist`, with a pinned Rust release, and uploads it as `wheels-<target>`.
- **`create-draft-release`** checks that every file in `files` exists and isn't empty, attests their build provenance (skipping `.sha256`, `.sig` and `latest.json`) and uploads them to a draft release. A rerun updates the draft and removes files no longer listed; a published release is never touched. On a dry run it only checks and lists the files.
- **`publish-draft-release`** publishes the draft. A stable release becomes latest; a prerelease never does.

Put anything irreversible, such as a PyPI upload, between the two release actions: if it fails, nothing public has changed, and a rerun picks up the existing draft.

```yaml
jobs:
  verify:
    uses: JacksonFergusonDev/ci-cd-release-infrastructure/.github/workflows/verify-release.yml@<commit-sha> # v1.3.0
    with:
      dry_run: ${{ github.event_name != 'push' }}
      package_json: ''
      tauri_conf: ''
      notes_source: git-cliff
      targets: aarch64-apple-darwin,x86_64-apple-darwin,x86_64-unknown-linux-gnu,aarch64-unknown-linux-gnu

  build-binaries:
    name: Build binary / ${{ matrix.platform }}
    needs: verify
    runs-on: ${{ matrix.os }}
    strategy:
      fail-fast: false
      matrix: ${{ fromJSON(needs.verify.outputs.matrix) }}
    steps:
      - uses: actions/checkout@<commit-sha> # v7.0.1
        with:
          persist-credentials: false
      - uses: JacksonFergusonDev/ci-cd-release-infrastructure/.github/actions/build-rust-binary@<commit-sha> # v1.3.0
        with:
          target: ${{ matrix.target }}
          toolchain: 1.100.0
          binary: my-cli
          version: ${{ needs.verify.outputs.version }}

  draft:
    needs: [verify, build-binaries]
    if: github.event_name == 'push'
    runs-on: ubuntu-24.04-arm
    permissions:
      contents: write
      id-token: write
      attestations: write
    steps:
      - uses: actions/download-artifact@<commit-sha> # v8.0.2
        with:
          path: release
          merge-multiple: true
      - uses: JacksonFergusonDev/ci-cd-release-infrastructure/.github/actions/create-draft-release@<commit-sha> # v1.3.0
        with:
          tag: v${{ needs.verify.outputs.version }}
          working-directory: release
          notes-file: notes.md
          prerelease: ${{ needs.verify.outputs.prerelease }}
          files: |
            my-cli-v*.tar.gz
            my-cli-v*.tar.gz.sha256

  # ...publish to PyPI here, needing draft...

  publish:
    needs: [verify, draft]
    runs-on: ubuntu-24.04-arm
    permissions:
      contents: write
    steps:
      - uses: JacksonFergusonDev/ci-cd-release-infrastructure/.github/actions/publish-draft-release@<commit-sha> # v1.3.0
        with:
          tag: v${{ needs.verify.outputs.version }}
          prerelease: ${{ needs.verify.outputs.prerelease }}
```

Renovate's `rust` preset keeps `toolchain: 1.100.0` in step with `rust-toolchain.toml`.

---

## 🧩 Reusable Composite Actions & Renovate Presets

- **Rust toolchain (`.github/actions/rust-toolchain`)**: Use this instead of `dtolnay/rust-toolchain`. That action has only a floating `v1` tag, which dtolnay moves with every Rust release; each move fails zizmor's online `ref-version-mismatch` audit on every `@<commit-sha> # v1` pin until Renovate's digest update merges. This one installs an exact release with rustup (`--profile minimal`, plus `targets` and `components`), makes it the default, and sets `CARGO_INCREMENTAL=0` and colored Cargo output unless they're already set. Its `cachekey` output uses dtolnay's formula, so cache keys built from it don't change. The toolchain must be exact, such as `1.100.0` or `1.100.0-aarch64-pc-windows-msvc`, so Renovate's `rust` preset keeps it in step with `rust-toolchain.toml`.

    ```yaml
    - name: Install Rust
      id: rust
      uses: JacksonFergusonDev/ci-cd-release-infrastructure/.github/actions/rust-toolchain@<commit-sha> # v1.4.0
      with:
        toolchain: 1.100.0
        components: rustfmt, clippy
    ```

- **Rust dependency cache (`.github/actions/rust-cache`)**: Use this for every Rust job instead of calling `Swatinem/rust-cache` directly, so all repositories follow one cache policy. It wraps `Swatinem/rust-cache` with these defaults:
  - `save: auto` saves only on the default branch, for the same reason as `macos-rust-cache-finish` below. Scheduled runs on the default branch save too. Set `save: 'true'` or `'false'` to override.
  - `cache-on-failure: 'true'`, so a failing test run still leaves its compiled dependencies for the next run.
  - `cache-all-crates: 'true'`, so tools installed with `cargo install` stay in the registry cache.
  - `key` tells matrix jobs apart, such as the target triple. Swatinem already adds the job id, runner OS, architecture, Rust version and lockfile hash. Pass `workspaces` or `cache-directories` as you would to Swatinem.

    ```yaml
    - name: Cache Rust dependencies
      uses: JacksonFergusonDev/ci-cd-release-infrastructure/.github/actions/rust-cache@<commit-sha> # v1.2.0
      with:
        key: ${{ matrix.target }}
    ```

- **Rust cache drift check (`check-rust-cache` hook)**: Fails when a workflow or composite action calls `Swatinem/rust-cache`, or `actions/cache` with Cargo paths, instead of the shared actions. Add `# rust-cache: allow` to a `uses:` line to keep a step on purpose. It needs only Python 3 from the standard library.

    ```yaml
    - repo: https://github.com/JacksonFergusonDev/ci-cd-release-infrastructure
      rev: v1.2.0
      hooks:
        - id: check-rust-cache
        - id: check-version-pins
    ```

- **Pin comment check (`check-version-pins` hook)**: Fails when a `uses:` pinned to a commit SHA has no version comment, or a comment that names a branch such as `# main`. A branch comment passes zizmor's `ref-version-mismatch` audit only while the branch still points at that commit, so the workflow starts failing later, when the branch moves. Pin this repository's actions to a release, `@<commit-sha> # v1.2.0`, where the tag points at that exact commit. Add `# pin: allow` to a `uses:` line to keep a pin on purpose.

- **macOS Rust build cache (`.github/actions/macos-rust-cache` + `.github/actions/macos-rust-cache-finish`)**: Caches full `target/`, `~/.cargo/registry/`, and `~/.cargo/git/` on macOS runners and restores timestamps of unchanged Cargo and Tauri inputs (including both gitignored and tracked `permissions/autogenerated/` directories) so Cargo reuses compiled workspace crates across runs. The key puts the toolchain before the runner image, so when GitHub updates the macOS image (about weekly) a run falls back to the previous image's build instead of compiling everything from source.
  - `macos-rust-cache` only restores. Pass its `key` and `cache-hit` outputs to `macos-rust-cache-finish`, which saves the cache after the build. Its `save` input defaults to `auto`, which saves only on the repository's default branch: caches saved from a pull request are readable only by that pull request, and GitHub evicts the least recently used entries beyond 10 GB per repository, so per-PR saves push out the default branch's cache that every PR restores from. Set `save: 'true'` or `'false'` to override.
  - Each save includes everything the previous cache held, so the cache grows until it crowds out the others. List the job's Cargo commands in `prune-commands` to prevent that. Before saving, the action asks Cargo which build folders those commands use and deletes the rest. Use the same arguments as the job's own steps, plus `--no-run` on `cargo test`; a command you leave out isn't broken, but its output is rebuilt next time. Arguments are split on spaces, without shell quoting.

    ```yaml
    - name: Restore full macOS Rust cache
      id: rust-cache
      uses: JacksonFergusonDev/ci-cd-release-infrastructure/.github/actions/macos-rust-cache@<commit-sha> # v1.1.0
      with:
        target: aarch64-apple-darwin
        rust-version: ${{ steps.rust.outputs.cachekey }}

    # ... build and test ...

    - name: Save full macOS Rust cache
      uses: JacksonFergusonDev/ci-cd-release-infrastructure/.github/actions/macos-rust-cache-finish@<commit-sha> # v1.1.0
      with:
        key: ${{ steps.rust-cache.outputs.key }}
        cache-hit: ${{ steps.rust-cache.outputs.cache-hit }}
        prune-commands: |
          cargo clippy --locked --workspace --all-targets -- -D warnings
          cargo test --locked --workspace --no-run
    ```

- **Retrying apt installer (`.github/actions/apt-install`)**: Configures apt HTTP/HTTPS timeouts (`20` s by default) and retries (`5` by default) so a stalled mirror does not hang a Linux CI job, then installs the requested packages with `--no-install-recommends`.

    ```yaml
    - name: Install Linux system libraries
      if: runner.os == 'Linux'
      timeout-minutes: 5
      uses: JacksonFergusonDev/ci-cd-release-infrastructure/.github/actions/apt-install@<commit-sha> # v1.6.0
      with:
        packages: libwebkit2gtk-4.1-dev libxdo-dev
    ```

- **Worktree Cargo build cache (`worktree-target` hook)** and **heavy check turn-taking (`one-at-a-time` hook)**: `worktree-target` gives each Git worktree its own `target/` by APFS-cloning third-party crates from the most complete build folder or `.git/worktree-seed/`, removes idle worktree build folders, prunes old workspace builds past the disk budget, and checks that worktrees live in supported agent folders. `one-at-a-time` serializes heavy commands across worktrees with `.git/heavy-checks.lock` under `nice`. Both run as `prek` hooks from this repository without copying scripts into callers.

- **Renovate presets (`default.json`, `rust.json`, `tauri-rust.json`)**: Extend `github>JacksonFergusonDev/ci-cd-release-infrastructure` for base policies, `github>JacksonFergusonDev/ci-cd-release-infrastructure:rust` for Cargo workspaces (grouped Rust updates and synced `rust-toolchain.toml` + workflow Rust versions), or `github>JacksonFergusonDev/ci-cd-release-infrastructure:tauri-rust` for Tauri apps, which adds grouped Tauri and frontend updates. The base preset groups updates to this repository's actions and workflows into one PR, so every caller moves to a new release together.

### Testing Workflow Changes

The Homebrew workflows accept `dry_run: true`, which runs every step (including `brew audit` for the two Python workflows) but skips the commit and push, writing the formula diff to the job summary instead. To exercise a branch of this repository end to end without touching the tap, point a caller's `workflow_dispatch` job at the branch:

```yaml
on: workflow_dispatch

jobs:
  test-homebrew-sync:
    uses: JacksonFergusonDev/ci-cd-release-infrastructure/.github/workflows/update-homebrew.yml@<branch>
    with:
      tag: v1.2.3  # an existing release
      dry_run: true
    secrets:
      TAP_GITHUB_TOKEN: ${{ secrets.TAP_GITHUB_TOKEN }}
```

Because the scripts resolve to the workflow's own commit, this runs the branch's scripts as well as its workflow.

### Testing the release actions

Changes here reach four release workflows, so three layers check them before a tag:

- `uv run pytest` (pre-push and CI) runs the scripts' unit tests, `tests/test_contracts.py`, which checks every call of an action or reusable workflow (including the README's examples) passes declared inputs and reads outputs that exist, and `tests/test_action_steps.py`, which runs the actions' inline bash steps with stubbed tools.
- `selftest.yml` runs on pull requests that touch actions, workflows or scripts. It builds `tests/fixtures/hello-rs` for all six release targets with `build-rust-binary`, checks every archive, dry-runs `verify-release.yml` (CHANGELOG and git-cliff notes) and `create-draft-release`, renders a Homebrew formula from the archives, and runs the action scripts with each runner's own Python and the test suite on macOS and Windows.
- A consumer's release dry run, pinned to the branch with `# pin: allow`, covers what only a real release exercises.

---

## 📜 Automation Scripts & Remote Execution

The repository provides release and deployment automation tools under `scripts/`. In particular, `release.py` is structured as a standalone script featuring a [PEP 723](https://peps.python.org/pep-0723/) inline metadata block so caller projects can execute it directly via `uv run` without cloning this repository or installing local dependencies.

The Homebrew tap update scripts (`update_homebrew.py` and `update_homebrew_local.py`) are modular internal scripts backed by `_brew_utils.py` and invoked automatically by the reusable GitHub Actions workflows. Both take their versions from the caller's `uv.lock` (`uv export --locked`), so a stale lockfile fails the run instead of being re-resolved, and only evaluate environment markers for Homebrew's install target rather than the CI runner: macOS (`aarch64-apple-darwin`) and the Python version from the formula's `depends_on "python@X.Y"`. A formula missing its top-level `url`/`sha256` or the `# RESOURCE_BLOCK_START`/`# RESOURCE_BLOCK_END` sentinels fails the run instead of being left unchanged.

They detect `GITHUB_ACTIONS=true` to emit collapsible log groups, warning/error annotations, and a job summary with the package, release, formula path, and resource count. Local runs use plain status prefixes. Progress messages are flushed immediately; job summaries describe formula generation, with audit and push handled by subsequent workflow steps.

### Atomic Release Orchestrator (`scripts/release.py`)

Output uses numbered steps, aligned status prefixes, and color when writing to a terminal. Redirected output stays plain text; set `NO_COLOR` to disable color. Errors and rollback messages are written to stderr.

A turnkey, atomic release orchestrator for uv-based Python and Cargo Rust projects (including Cargo workspaces and hybrid Rust/maturin repos). Executes a two-phase workflow:

1. **Phase 1: Pre-Flight Checks (Read-Only)**
   - Detects the project manifest (`pyproject.toml` with static `[project].version`, or `Cargo.toml` with `[package].version` / `[workspace.package].version`).
   - Verifies tool prerequisites (`git`, plus `uv` or `cargo`).
   - Ensures the active branch matches `--branch` (default: `main`).
   - Rejects dirty working directories with uncommitted or untracked changes.
   - Verifies synchronization with remote (`git fetch` and hash comparison).
   - Validates the manifest and SemVer structure.
   - Checks for local and remote tag collisions (`git ls-remote`).
   - For Cargo projects with a `Cargo.lock`, verifies the lockfile and populates the local crate cache via `cargo fetch --locked --quiet`.
   - Executes any optional `--pre-flight` commands, then stops if the repository changed while they ran.
1. **Phase 2: Transactional Execution & Rollback**
   - Updates the version in `pyproject.toml` or `Cargo.toml`.
   - Updates `uv.lock` (`uv lock`) or `Cargo.lock` (`cargo update --workspace --offline --quiet`), committed unless the lockfile is gitignored.
   - Stages and creates release commit.
   - Creates annotated tag.
   - Atomically pushes only the release branch and the new tag (`git push --atomic origin HEAD:refs/heads/<branch> refs/tags/<tag>`), unless `--no-push` is specified. Other local tags are never pushed.
   - Automatically rolls back (deletes the tag, resets to the starting commit, and restores the manifest and lockfile byte-for-byte, removing a lockfile the release created) if any step fails or is aborted via `Ctrl+C`. If a rollback step fails, it says so and names the commit to restore manually.

#### Flags & Options

- `part` *(required)*: SemVer part to increment (`major`, `minor`, `patch`). Bumping a prerelease to the release it precedes finalizes it (`1.0.0-rc.1` + `patch` → `1.0.0`).
- `--branch <name>`: Expected release branch (default: `main`).
- `--remote <name>`: Git remote target (default: `origin`).
- `--dry-run`: Validates pre-flight checks and previews the candidate version without mutating repository state.
- `--no-push`: Commits and tags locally without pushing to the remote.
- `--pre-flight <cmd>`: Shell command to execute during pre-flight checks (can be specified multiple times).

#### Remote Usage in `justfile`

```just
# Bump project version (part: major, minor, patch), sync lockfile, commit, tag, and atomic push
bump part:
    uv run https://raw.githubusercontent.com/JacksonFergusonDev/ci-cd-release-infrastructure/<commit-sha>/scripts/release.py {{ part }}
```

Pin the URL to a commit SHA so the script that commits, tags, and pushes your project only changes when you choose to update it. Replacing `<commit-sha>` with `refs/heads/main` (plus `--refresh`) follows the latest version instead.

---

## Contact

[![GitHub](https://img.shields.io/badge/GitHub-100000?style=for-the-badge&logo=github&logoColor=white)](https://github.com/JacksonFergusonDev)
[![LinkedIn](https://img.shields.io/badge/LinkedIn-0077B5?style=for-the-badge&logo=linkedin&logoColor=white)](https://www.linkedin.com/in/jackson--ferguson/)
[![Email](https://img.shields.io/badge/Email-D14836?style=for-the-badge&logo=gmail&logoColor=white)](mailto:jackson.ferguson0@gmail.com)

[![Website](https://raw.githubusercontent.com/JacksonFergusonDev/JacksonFergusonDev.github.io/refs/heads/main/.github/assets/badge.svg)](https://jacksonferguson.me)
