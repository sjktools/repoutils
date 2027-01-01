# Releases

This page describes how this repository releases repoutils, and how a release reaches the downstream projects, for contributors and coding agents.

## Cutting a release

Releases are cut from `main`.
The Bump Version workflow, run from `main`, opens a PR bumping `version` in `pyproject.toml` and `uv.lock` (with the `GH_ACTIONS_TOKEN` secret).
Its one step runs the `bump-version` action, which runs `repoutils bump-version --pr`.
That command edits both files as text and runs no uv alongside the token.
Once it merges, the `release` job in `ci.yml` runs `repoutils release-tag` through the `release-tag` action.
`repoutils release-tag push` pushes the tag `v<version>` over SSH with the `RELEASE_DEPLOY_KEY` deploy key, which triggers the Publish workflow.
`repoutils release-tag release` then creates the GitHub release with the job's own `GITHUB_TOKEN`.
`publish-pypi.yml` builds once, publishes to TestPyPI and checks the release installs from there.
Only then, once a maintainer approves the `pypi` environment deployment, does it publish the same files to PyPI, and check they install from PyPI.
It publishes with PEP 740 attestations, through trusted publishing (no API token).
The description on PyPI is `README.md`, but PyPI can't resolve a relative link, so `readme_hook.py` points each one at the release's tag on GitHub, or at a dev build's commit.
`tests/test_readme_hook.py` checks that the description has no relative links left, so a new kind of link in `README.md` needs a change to the hook.

`GH_ACTIONS_TOKEN` and `RELEASE_DEPLOY_KEY` live in the `release` environment, which only `main` can deploy to, so a workflow run from any other branch can't read them.
Two tag rulesets protect `v*` tags: nobody can move or delete one, and only a deploy key can create one.
That deploy key must be the repository's only one with write access, as the ruleset's bypass covers them all.

## Bumping downstreams

`bump-downstream.yml` runs when Publish succeeds on a `v*` tag.
It opens a PR in each repository that the `DOWNSTREAM_REPOS` variable names, with `repoutils downstream bump --pr`.
Each of its jobs runs one composite action in `.github/actions/`: `downstream-plan`, `downstream-bump`, `downstream-push` or `downstream-finish`.
The actions find repoutils' source relative to `${{ github.action_path }}`, so other projects can use them too.
For the same reason, they run other files of this repository by that path, and never with `uses: ./`, which names the caller's repository.
As in [Bump uv](dependencies.md#bump-uv), the `bump` job re-locks with no token that can write.
It also moves each `uses:` of repoutils' actions to the release's tag, updates pinned references to those actions in Markdown files, and regenerates `actions.lock` with `gh actions-lock`.
If `gh actions-lock --verify` then fails, it relocks with `gh actions-lock --relock` and verifies again, as a plain run can leave an action that repoutils' actions use out of their lock entry, and can't repair that.
The bump fails if the relock moves an action already in the old lock to another commit, as relocking can advance floating refs.
The `push` job opens the PR with the `DOWNSTREAM_TOKEN` secret, and takes `uv.lock` and `actions.lock` from the `bump` job as data.
It moves the `uses:` again itself.
It passes `--lock-commit`, the commit that the `bump` job checked out, in case the downstream's default branch has moved on since.
Then it skips a downstream that already has the bump or an open PR for it.
Otherwise it opens the PR from the `bump` job's commit, behind its base.
A re-run of one failed `bump` job re-runs every `push` job, as they need the whole `bump` matrix.
Without `--lock-commit`, the other push jobs would fail.
Before it commits `actions.lock`, it checks the file with `gh actions-lock --verify`, and checks that no other action's commit changed.
That secret lives in the main-only `downstream` environment, and needs Contents and Pull requests write on each downstream.
It also needs Workflows write on each downstream where the PR changes a file in `.github/workflows`, such as a workflow or `actions.lock` that uses repoutils' actions.
It also needs Actions write, so that `downstream finish` can re-run failed jobs.
On a private downstream, it also needs Commit statuses `read` and Checks `read`, so that `downstream finish` can read the checks.
On a private downstream, it also needs Issues read, so that `downstream bump` can find the upgrade issues.

`bump-downstream.yml` also makes a test run when a Publish run that someone started by hand on `main` succeeds, with the dev version that the run published to TestPyPI.
Its plan job works out that version with `repoutils downstream plan`, which shares its code with the `repoutils bump-version patch --dev <run ID>` that Publish's `Set dev version` step runs.
A test run moves each `uses:` of repoutils' actions to the commit that Publish ran on, and opens draft test PRs.
It makes no test run for a Publish run on another branch, as the downstream's CI would run that branch's unreviewed code with the downstream's secrets.
Its `finish` job runs the `downstream-finish` action, in the `downstream` environment, once for each downstream.
It runs in a release's run too.
The action runs `repoutils downstream finish`, which waits for the PR's checks, then:

- closes a test PR and deletes its branch if they all pass.
  It leaves a release's PR open for review.
- re-runs the failed jobs up to `--retries` times (default `1`) and waits again, if only GitHub Actions jobs failed and time is left of the `--timeout` that the re-runs share with the first wait.
- leaves the PR open and fails if any still fails.

So a test run succeeds only if it closed every test PR.
A release's run fails if a release PR's checks still fail after the re-runs, or don't finish within `--timeout`.
The re-run is for a PR whose CI started before PyPI's index listed the release.
