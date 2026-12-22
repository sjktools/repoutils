# Dependabot

## Bumping uv with Dependabot

`dependabot-uv bump --pr` can run on a schedule, so that the `uv` version of the project follows the `uv` version of Dependabot.
The `uv-bump` and `uv-bump-push` composite actions of this repository run the two jobs of this workflow:

```yaml
name: Bump uv

on:
  schedule:
    - cron: "23 6 * * 1"
  workflow_dispatch:

concurrency:
  group: bump-uv

permissions: {}

env:
  PYTHONUNBUFFERED: "1"

jobs:
  bump:
    if: github.ref == format('refs/heads/{0}', github.event.repository.default_branch)
    runs-on: ubuntu-latest
    permissions:
      actions: read
      contents: read
    timeout-minutes: 10
    outputs:
      bumped: ${{ steps.bump.outputs.bumped }}
      version: ${{ steps.bump.outputs.version }}

    steps:
      - uses: actions/checkout@v7.0.1
        with:
          persist-credentials: false

      # The minimum in pyproject.toml's [tool.uv] required-version.
      - uses: astral-sh/setup-uv@v10.3.3
        with:
          version: "0.13.7"
          enable-cache: false

      - id: bump
        uses: sjktools/repoutils/.github/actions/uv-bump@v<version>

  push:
    needs: bump
    if: needs.bump.outputs.bumped == 'true'
    runs-on: ubuntu-latest
    environment: uv-bump
    permissions:
      contents: read
    timeout-minutes: 5

    steps:
      - uses: sjktools/repoutils/.github/actions/uv-bump-push@v<version>
        with:
          version: ${{ needs.bump.outputs.version }}
          token: ${{ secrets.UV_BUMP_TOKEN }}
```

- Schedule the workflow a few hours after the weekly `uv` update of Dependabot.
  Set `day` and `time` for the `uv` entry in `.github/dependabot.yml`, so that the update runs at a known time.
- The workflow has two jobs, so that no job runs the new `uv` while it holds a token that can push.
- The `bump` job runs `dependabot-uv bump` with a read-only `GITHUB_TOKEN` that has the Actions `read` and Contents `read` permissions.
  That command re-locks `uv.lock` with the new `uv`, which it runs with the `uv` of the `setup-uv` step.
  The `uv-bump` action passes `uv.lock` to the `push` job as the artifact `uv-lock`.
  Check out the commit of the run, as `actions/checkout` does with no `ref`, because the action fails on any other commit.
- The `push` job runs `dependabot-uv bump --pr --version <version> --lock-file <file>`, with the `uv` version that the `bump` job found.
  With `--lock-file`, the command copies that file to `uv.lock`, and does not run `uv`.
  The command makes all other changes itself.
- The `uv-bump-push` action checks out the default branch with the token, and fails if that branch is no longer at the commit of the run.
  It opens the pull request into the default branch.
  Make the action the only step of the job.
- A project without `uv.lock` works too: the `bump` job then passes no `uv.lock`, and the `push` job passes no `--lock-file`.
- Both actions run `repoutils` from their own commit with the `python3` of the runner, so the project needs no `repoutils` installed.
- The actions do not check the branch of the run, so the `if` of the `bump` job must.
- Store the token in an environment that only the default branch can deploy to.
  The pull request changes workflow files, so the token needs the Workflows `write` permission.
  The token also needs the Contents `write` and Pull requests `write` permissions.
- Do not use the `GITHUB_TOKEN` of the workflow to open the pull request, because GitHub starts no CI for a pull request that a `GITHUB_TOKEN` opens.

Do not run `dependabot-uv check` in pull request CI.
A new `uv` version for Dependabot would then make unrelated pull requests fail.

## Fixing Dependabot pull requests

The `dependabot-fix` composite action fixes the lock file of a Dependabot pull request, and `repoutils check-workflows` requires `ci.yml` to use it.
The action makes these changes on the head of the pull request:

1. `dependabot-relock` re-locks `uv.lock` with the `uv` of the project, because the newer `uv` of Dependabot can change lines that the bump does not need.
2. `requirements-min-versions fix` sets the dependency minimums in `pyproject.toml` to the versions in `uv.lock`.
3. `uv lock` updates `uv.lock` for the new minimums.

If these steps change `pyproject.toml` or `uv.lock`, the action commits the change, uploads the commit as a Git bundle in the artifact `dependabot-fix`, and sets the output `head` to the commit.
A second job pushes the bundle with the `push-bundle` action:

```yaml
  dependabot-fix:
    if: github.event_name == 'pull_request' && github.event.pull_request.user.login == 'dependabot[bot]' && github.actor == 'dependabot[bot]'
    runs-on: ubuntu-latest
    permissions:
      contents: read
    outputs:
      head: ${{ steps.fix.outputs.head }}
    timeout-minutes: 20
    steps:
      - uses: actions/checkout@...
        with:
          ref: ${{ github.event.pull_request.head.sha }}
          fetch-depth: 0
          persist-credentials: false

      # The minimum in pyproject.toml's [tool.uv] required-version.
      - uses: astral-sh/setup-uv@...
        with:
          version: "0.13.7"

      - id: fix
        uses: sjktools/repoutils/.github/actions/dependabot-fix@v<version>

  dependabot-push:
    needs: dependabot-fix
    if: needs.dependabot-fix.outputs.head
    runs-on: ubuntu-latest
    permissions:
      contents: read
    timeout-minutes: 5
    steps:
      - uses: actions/checkout@...
        with:
          ref: ${{ github.event.pull_request.head.sha }}
          persist-credentials: false

      - uses: sjktools/repoutils/.github/actions/push-bundle@v<version>
        with:
          token: ${{ secrets.DEPENDABOT_FIX_TOKEN }}
          artifact: dependabot-fix
          branch: ${{ github.head_ref }}
          start: ${{ github.event.pull_request.head.sha }}
          expected-head: ${{ needs.dependabot-fix.outputs.head }}
          single-commit: "true"
          allow-paths: |
            pyproject.toml
            uv.lock
```

- `uv lock` can build the source distribution of a bumped dependency, which runs code from that dependency.
  So the `dependabot-fix` job must not use a token that can write, and the action takes no token.
- Check out the head of the pull request with its full history, because `dependabot-relock` reads `uv.lock` at the merge base with the base branch.
  The action fails if the checkout is not at the `commit` input, or if the `base` input is not fetched.
- By default, the action reads the head commit and the base branch of the pull request from the `pull_request` event.
- The action runs `repoutils` from its own commit with the `python3` of the runner, so the project needs no `repoutils` installed, and no `just`.
- The `push-bundle` action pushes only one commit on the head of the pull request, which changes only `pyproject.toml` and `uv.lock`.
- `DEPENDABOT_FIX_TOKEN` is a Dependabot secret with the Contents `write` permission.
  A push with `GITHUB_TOKEN` would start no CI run for the fixed commit.

## Checking the Dependabot configuration

Every project that uses `repoutils` has a `.github/dependabot.yml`, and `repoutils check-dependabot` checks it.
The standard `check` recipe of the justfile runs it as `check-dependabot`.
The command reads `.github/dependabot.yml`, or `.github/dependabot.yaml`, without a YAML parser.
It fails unless the file meets these rules:

- It has an update for the `github-actions` ecosystem and an update for the `uv` ecosystem.
- It has an update for the `docker` ecosystem when Git tracks a file whose name starts with `Dockerfile`, in any directory.
- Every update applies each required label.
  By default, the required labels are `dependencies` and `type:maintenance`.
- Each `github-actions` update ignores `sjktools/repoutils*`, because `downstream bump` moves the actions of `repoutils` to the tag of each release, along with the package.
- Each `uv` update ignores `repoutils`, because `downstream bump` bumps the package and its actions together.
- Each `docker` update ignores `astral-sh/uv`, because `check-pins` needs the tag of the `uv` image to match the `uv` of the project, and the Bump uv workflow bumps all of them together.
  Dependabot names a Docker image without its registry, so `ghcr.io/astral-sh/uv` matches nothing.
- Each update that covers more than one directory has one group, and that group's only setting is `group-by: dependency-name`.
  An update covers more than one directory when either of these holds:
  - Its `directories` setting lists more than one directory.
  - An entry in its `directories` setting is a glob, such as `/.github/actions/*`.

  Without the group, Dependabot opens a pull request for each directory that a bump changes, and the directories use different versions of the dependency until every one of those pull requests merges.
  With the group, Dependabot opens one pull request for each version update of a dependency, which bumps it in every directory.
  It still opens a pull request for each directory for a security update, or when the directories have incompatible version constraints.
  The update must have no other group, and the group no other setting, such as `patterns`.
  Dependabot puts a dependency in the first group that matches it, so another group could take some dependencies out of the grouping by dependency name.

An ignore counts only when its `dependency-name` is exactly the name above, and it sets no `versions` or `update-types`, so that it ignores every update.
The command checks nothing else, such as the schedule, the cooldown or the directories, because each project chooses them.

Each required label must be a label that `[[tool.repoutils.labels]]` defines.
If it is not, the command exits with code `1`, and you either define the label or list other labels in `[tool.repoutils.dependabot]`:

```toml
[tool.repoutils.dependabot]
labels = ["dependencies", "type:maintenance"]
```

This is a minimal configuration that meets the rules, for a project with a `Dockerfile` and composite actions in `.github/actions`:

```yaml
version: 2
updates:
  - package-ecosystem: github-actions
    directories:
      - /
      - /.github/actions/*
    schedule:
      interval: weekly
    groups:
      actions:
        group-by: dependency-name
    ignore:
      - dependency-name: "sjktools/repoutils*"
    labels:
      - "dependencies"
      - "type:maintenance"

  - package-ecosystem: uv
    directory: /
    schedule:
      interval: weekly
    ignore:
      - dependency-name: "repoutils"
    labels:
      - "dependencies"
      - "type:maintenance"

  - package-ecosystem: docker
    directory: /
    schedule:
      interval: weekly
    ignore:
      - dependency-name: "astral-sh/uv"
    labels:
      - "dependencies"
      - "type:maintenance"
```

Pass `--exit-zero` to print the same output and exit with code `0`.
The command exits with code `1` even with `--exit-zero` when it cannot read the file, when `git ls-files` fails, or when a setting is not valid.

## Merging Dependabot pull requests

`dependabot-merge` merges the open Dependabot pull requests one at a time.
A ruleset that requires branches to be up to date leaves every other pull request behind after each merge.
The auto-merge feature of GitHub does not sync a branch, and waits only for the required checks.

The command repeats these steps:

1. It waits until every check on the latest commit of the default branch has finished, and stops if a check fails.
2. It takes the oldest open pull request by `dependabot[bot]` (or `--author`) that is not a draft.
3. It skips the pull request if the pull request no longer targets the default branch, conflicts, has an unresolved review thread (outdated threads too), or has a reviewer whose latest review requests changes.
   It also skips a pull request with over 100 review threads or reviewers, as it reads only the first 100.
4. It syncs the pull request with the default branch if the pull request is behind, with a merge, as the **Update branch** button does.
5. It waits for every check on the pull request, not only the required checks, and skips the pull request if a check fails, or if the checks do not finish within `--timeout` seconds.
6. It reads the reviews again, and squash-merges the pull request if nothing blocks it.

GitHub cannot say which checks a commit will get, so the command waits until all of these are true:

- For a pull request, every check that the rulesets require for a merge into the default branch is there.
- For a pull request that the command synced, a check of each name that the head before the sync had is there.
- No check is pending.
- No check has appeared or finished for `--quiet-period` seconds.
  The command counts from the times that GitHub gives, so it does not wait on a commit whose checks finished long ago.
- For a pull request, at least one check is there.
  The default branch can have no checks, as some repositories run their checks on pull requests only.

The command merges only the commit whose checks passed, so a push after the checks finished stops the merge.
When the head of a pull request moves while the command works on it, the command starts on that pull request again, at most twice.
A skipped pull request stays skipped until its head changes, for example when Dependabot rebases it.
Before the command gives up on a conflicting pull request that only Dependabot has pushed to, it waits `--rebase-grace` seconds (default `180`) for Dependabot to rebase it.
With `--ask-rebase`, it first comments `@dependabot rebase` on the pull request, which needs the default `--author`.
For a conflicting pull request that Dependabot will not rebase, the command runs [PR Fixes](autofix.md) on it, which resolves conflicts that are only in lock files and `pyproject.toml`, and then looks at the new head.
It does not run PR Fixes on a pull request whose reviews keep it from merging, or whose base is no longer the default branch.
It runs PR Fixes on a pull request at most once for each commit of the default branch, and skips the pull request if PR Fixes fails or pushes no changes.
That needs the `fix.yml` and `fix-push.yml` workflows of the project, and the Actions `write` permission.
With `--retries <N>`, it re-runs the failed jobs of a pull request up to `N` times, but only when every failed check is a GitHub Actions job.
The re-runs need the Actions `write` permission.
With `--dry-run`, it syncs and merges nothing, runs no PR Fixes, and stops at the first pull request that it would sync, merge or run PR Fixes on.

The command exits `0` when no open pull requests by the author into the default branch are left that are not drafts, and `1` when it stops with some left, with the reason for each.
With `--dry-run`, it exits `0` when it finds a pull request that it would sync, merge or run PR Fixes on.
It keeps no state outside GitHub, so you can stop it at any time and run it again.
It stops with an error if the default branch requires a merge queue.

On the default branch, the command leaves out these GitHub Actions runs:

- runs whose event is `workflow_dispatch`, `schedule`, `repository_dispatch` or `workflow_run`.
- the runs of Dependabot itself, whose workflow path starts with `dynamic/dependabot/`, such as its version updates.

Those runs execute on the latest commit of the default branch without being caused by it, so a failed manual, scheduled or Dependabot run does not stop `dependabot-merge`.
Other runs with the event `dynamic`, such as those of the default setup of CodeQL, still count.
On every commit, the command reads the check runs from the status check rollup of GitHub's GraphQL API, as the pull request page and `gh pr checks` do.
So it leaves out the check runs that GitHub does not count as checks, such as that of Copilot code review.
Commit statuses and check runs from other apps still count.
When the command runs in a GitHub Actions run of the same repository, it also leaves out the jobs of that run.
Reading workflow runs needs the Actions `read` permission on a private repository or in a GitHub Actions run.

Run the command on your own computer with the token of `gh`, which needs the Contents and Pull requests `write` permissions to sync and merge.
The token of `gh` has the Workflows `write` permission only with the `workflow` scope, which `gh auth refresh --scopes workflow` adds.
The token needs that permission to sync or merge a pull request that changes a workflow file, which every GitHub Actions update does.
Do not run the command with the `GITHUB_TOKEN` of a workflow: that token cannot get the Workflows `write` permission, and a merge with that token starts no CI on the default branch.
A token that can bypass the rulesets can merge a pull request that does not meet them, so the checks of the command are the only gate.
In the squash commit, the command follows the repository settings:

- It sets the title to `<title> (#<number>)` only when `squash_merge_commit_title` is `PR_TITLE`.
- It sets the message to the body of the pull request when `squash_merge_commit_message` is `PR_BODY`, and to an empty message when it is `BLANK`.
- It leaves the title and message of the other settings to GitHub.

### Merging from GitHub Actions

The `dependabot-merge` composite action of this repository runs the command, and `repoutils check-workflows` requires `dependabot-merge.yml` to use it.
Start the workflow by hand from the default branch:

```yaml
name: Dependabot merge

on:
  workflow_dispatch:
    inputs:
      dry-run:
        description: Sync, merge and run PR Fixes on nothing, and stop at the first pull request it would sync, merge or run PR Fixes on
        type: boolean
        default: false
      ask-rebase:
        description: Comment `@dependabot rebase` on a conflicting pull request
        type: boolean
        default: false
      retries:
        description: Times to re-run a pull request's failed jobs if only GitHub Actions jobs failed (0 to 9)
        type: string
        default: "1"

concurrency:
  group: dependabot-merge

permissions: {}

env:
  PYTHONUNBUFFERED: "1"

jobs:
  merge:
    if: github.ref == format('refs/heads/{0}', github.event.repository.default_branch)
    runs-on: ubuntu-latest
    environment: dependabot-merge
    permissions: {}
    timeout-minutes: 360

    steps:
      - name: Merge the pull requests
        uses: sjktools/repoutils/.github/actions/dependabot-merge@v<version>
        with:
          token: ${{ secrets.DEPENDABOT_MERGE_TOKEN }}
          dry-run: ${{ inputs.dry-run }}
          ask-rebase: ${{ inputs.ask-rebase }}
          retries: ${{ inputs.retries }}
```

- The action runs `repoutils` from its own commit with the `python3` of the runner, so the job needs no checkout, and the project needs no `repoutils` installed.
- The action does not check the branch of the run, so the `if` of the job must.
- Store the token in an environment that only the default branch can deploy to, so that a copy of the workflow on another branch cannot read it.
- The token needs the Contents, Pull requests and Workflows `write` permissions, as described above.
  It also needs the Actions `read` permission to read workflow runs and find its own run, and the Actions `write` permission to re-run failed jobs and run PR Fixes.
  On a private repository, it also needs the Checks `read` and Commit statuses `read` permissions.
- The command waits for the checks of each pull request in turn, so the job can run for hours.

Declare the environment and the token in `pyproject.toml`, so that `repoutils environments` and `repoutils secrets` check them:

```toml
[tool.repoutils.secrets]
environments.dependabot-merge = ["DEPENDABOT_MERGE_TOKEN"]

[tool.repoutils.environments.dependabot-merge]
deployment-branches = "selected"
allowed-branches = ["main"]
allowed-tags = []
```
