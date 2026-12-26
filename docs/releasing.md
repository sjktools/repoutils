# Releasing

## Starting a TestPyPI release with a command

In this repository, a `/testpypi` comment on a pull request, from a commenter whose author association is `OWNER` or `MEMBER`, starts the Publish workflow (`publish-pypi.yml`) on the branch of the pull request.
A run that is started that way publishes a dev version of the branch to TestPyPI, checks that it installs from there, and never publishes to PyPI.

`repoutils testpypi <pull request>` does the same as the comment from the command line, for a caller or script that wants to start the workflow directly.

- The command refuses a closed pull request.
  It also refuses a pull request from a fork, because the branch of a fork is not in the repository.
- It starts the workflow on the branch, and prints the link to the run on standard output.
  It does not wait for the run.
- `--workflow` names another workflow file.
- It appends a note with the link to the file that `--step-summary` names, by default `$GITHUB_STEP_SUMMARY`.
- `--comment-id <ID>` reacts to the comment with a rocket once the run starts, and replies on the pull request with the link.
  If either fails, the command only warns.

The token needs the Actions `write` permission, and the Pull requests `read` permission, or `write` with `--comment-id`.
In GitHub Actions, the command prints its errors and warnings as annotations.

The `testpypi-dispatch` composite action is the job of `testpypi-comment.yml`.
It does nothing unless the first non-blank line of the comment is `/testpypi` (ignoring whitespace), followed only by blank lines or by a `---` line and an optional footer.
If it is, it runs `repoutils testpypi` with `--comment-id`, from its own commit with the `python3` of the runner.

## Bumping the version

A Bump Version workflow, run by hand from the default branch, can open a pull request that bumps the version of the project.
The `bump-version` composite action does the work of its one job:

```yaml
name: Bump Version

on:
  workflow_dispatch:
    inputs:
      bump:
        required: true
        default: patch
        type: choice
        options: [patch, minor, major]

permissions: {}

env:
  PYTHONUNBUFFERED: "1"

jobs:
  bump-version:
    runs-on: ubuntu-latest
    environment: release
    permissions:
      contents: read
    steps:
      - uses: sjktools/repoutils/.github/actions/bump-version@v<version>
        with:
          bump: ${{ inputs.bump }}
          token: ${{ secrets.GH_ACTIONS_TOKEN }}
          auto-merge: squash
```

The action checks out the default branch with the token, and runs `repoutils bump-version --pr` from its own commit with the `python3` of the runner.
It installs nothing, so no cache runs alongside the token.

- The command reads `[project] version` from `pyproject.toml`, which must be of the form X.Y.Z, and bumps the level that you give.
- It changes the version in `pyproject.toml`, and the version in the entry of the project itself in `uv.lock`, if the project has a `uv.lock`.
  It edits both files as text and does not run `uv`, so no build backend runs alongside the token.
- With `--pr`, it fails without changing anything unless the checkout is on the default branch of the repository.
- It commits the change to a new branch, `release-version-<version>`, pushes the branch, and opens a pull request into the default branch.
  If a pull request from that branch into the default branch is already open, it changes nothing.
- When it opens a pull request, `--auto-merge <method>`, or the `auto-merge` input of the action, turns on auto-merge with that merge method.

A pull request that a `GITHUB_TOKEN` opens starts no workflow run, so the token is another token, with the Contents `write` and Pull requests `write` permissions.
Keep it in an environment that only the default branch can deploy to.
Once the pull request merges, the release job can tag the version (see [Tagging a release](#tagging-a-release)).

## Tagging a release

A release job can tag the version of the project and create its GitHub release once a version bump merges to the default branch.
The `release-tag` composite action does this job's work:

```yaml
  release:
    if: github.event_name == 'push' && github.ref == 'refs/heads/main'
    runs-on: ubuntu-latest
    environment: release
    permissions:
      contents: write
    steps:
      - uses: actions/checkout@v7.0.1
        with:
          persist-credentials: false
          fetch-depth: 0
          fetch-tags: true
      - uses: sjktools/repoutils/.github/actions/release-tag@v<version>
        with:
          deploy-key: ${{ secrets.RELEASE_DEPLOY_KEY }}
```

The action runs `repoutils release-tag push` and then `repoutils release-tag release`, in separate steps, from its own commit with the `python3` of the runner.
It installs nothing, so no cache runs alongside the deploy key.
Each subcommand does nothing if its work is already done, so a rerun of a failed job finishes it.

- `push` reads the version from `[project] version` in `pyproject.toml`, and does nothing if the checkout has the tag `v<version>`.
  So check out with the tags fetched.
  Otherwise, it creates an annotated tag on the checked-out commit as `github-actions[bot]`, and pushes the tag to `github.com` over SSH.
- `push` reads the private key from `$RELEASE_DEPLOY_KEY`, and gives it to an `ssh-agent` on standard input, so the key is never written to a file.
  It trusts only the published Ed25519 host key of GitHub, and runs no Git hooks.
- `release` does nothing if the release exists, and fails if the tag is not on GitHub.
  Otherwise, it creates the release, with notes that GitHub generates.
  The token needs the Contents `write` permission.
- At version `0.0.0`, `push` and `release` do nothing, and `push` needs no deploy key (see [Unreleased projects](#unreleased-projects)).

A push with a deploy key starts workflow runs, so the tag can trigger a workflow that publishes the release.
Keep the deploy key in an environment that only the default branch can deploy to.
A tag ruleset that lets only a deploy key create `v*` tags, and lets nobody update or delete them, then stops any other branch or token from tagging a release (see [Rulesets](github-settings.md#rulesets) and [Deploy keys](github-settings.md#deploy-keys)).

## Unreleased projects

Version `0.0.0` means that the project is not released yet, and `repoutils create` starts every project at that version.
So the release job can run on each push of the default branch before the project has a deploy key, and no push releases the project by accident.

- At `0.0.0`, `release-tag push` and `release-tag release` print that the project is not released yet, and exit `0` without tagging or releasing anything.
  `push` checks the version before it reads `$RELEASE_DEPLOY_KEY`, so the key can be empty.
- At `0.0.0`, both fail if the repository has a `v*` tag, so that a released project that is set back to `0.0.0` does not stop releasing without a word.
  `push` looks for the tag in the checkout, and `release` looks for it on GitHub.
- The `build-dist` action refuses the tag `v0.0.0`, so a push of that tag by hand publishes nothing.
- A dev build from `0.0.0`, such as a Publish run that someone starts by hand, gets the version `0.0.1.dev<number>`.

To make the first release, bump the version, for example with the Bump Version workflow.
A `patch` bump gives `0.0.1`, and a `minor` bump gives `0.1.0`.
Once the pull request of the bump merges, the release job tags the version and the tag publishes it, as for every later release.

GitHub creates the environment of the release job the first time that the job runs, even at `0.0.0`.
That environment has no branch rule until `repoutils environments ensure` sets one, for example through `just github-settings-ensure`.

## Building the distributions

The build job of a Publish workflow (`publish-pypi.yml`) builds the sdist and wheel, which its publish jobs then publish.
The `build-dist` composite action does the work of that job, so that every project builds the same way:

```yaml
  build:
    runs-on: ubuntu-latest
    permissions:
      contents: read
    outputs:
      version: ${{ steps.build.outputs.version }}
    steps:
      - uses: actions/checkout@v7.0.1
        with:
          persist-credentials: false
      - name: Build distributions
        id: build
        uses: sjktools/repoutils/.github/actions/build-dist@v<version>
        with:
          uv-version: "0.13.7"
```

The action takes these steps:

1. It installs uv at the version of its `uv-version` input, which `check-pins` checks.
   It uses no cache, so that nothing in a cache entry can reach what the job publishes.
2. For a push of a tag, it fails unless the tag is `v<version>`, with the version from `pyproject.toml`.
   The `check-tag` input changes when it checks, with `true` or `false`.
   It also fails for the tag `v0.0.0`, so that version `0.0.0` never reaches PyPI (see [Unreleased projects](#unreleased-projects)).
3. For a run that someone starts by hand, it sets a dev version of the next patch release, numbered by the ID of the run, such as `0.4.1.dev123`.
   It sets the version with `repoutils bump-version patch --dev <run ID>`, from its own commit with the `python3` of the runner.
   The `dev-number` input gives another number, and an empty `dev-number` builds the version in `pyproject.toml`.
4. It builds with `uv build`, and uploads `dist/` as the artifact `dist`.
   The `prepare-publish` action of each publish job downloads that artifact.

The action gives the version that it built as its `version` output.
The ID of a run is unique in the repository, so each run that someone starts by hand gets its own version.
TestPyPI never accepts the same version twice.
A re-run of a run keeps the ID of the run.
So once a dev version is on TestPyPI, re-run only the failed jobs, or start a new run.
The test run of `bump-downstream.yml` works out the same dev version with `repoutils downstream plan`, which uses the same code (see [Bumping downstream projects](downstream.md)).

Give the job no `id-token: write` permission, so that the build cannot get a token to publish or sign with.
The Attestations workflow (`attestations.yml`) runs the same action in its build job, and `repoutils check-workflows` requires both workflows to use it.
