# repoutils

![PyPI Version](https://img.shields.io/pypi/v/repoutils)

`repoutils` is a package of repository checks and CI helper commands for Python projects that use `uv`, `just` and GitHub Actions.
Run a command as `repoutils <command>`.

These checks and helper commands previously lived in the `scripts/` directories of several personal projects, such as [exolot](https://github.com/skissane/exolot).
This package collects them in one place so that each project can depend on one package instead of maintaining separate copies.

`repoutils` has no runtime dependencies and uses only the Python standard library (Python 3.12 or later).
It should keep zero dependencies because projects run it in CI jobs that hold write-capable tokens or check out untrusted Dependabot branches.
Those CI jobs should not install any other packages.

## Installing

Put `repoutils` in a separate dependency group in `pyproject.toml`, and include that group in `dev`:

```toml
[dependency-groups]
repoutils = ["repoutils>=0.1.0"]
dev = [{ include-group = "repoutils" }, "pytest>=9"]
```

[`check-repoutils-group`](docs/commands.md#check-repoutils-group) fails unless `pyproject.toml` has this layout, in any project except `repoutils` itself.
The standard justfile needs the group, because its eager `git-config-setup` line runs `repoutils` from the group before every recipe, including in workflows.

Run a command with `uv run repoutils <command>`.
In a CI job with a write-capable token, run `uv run --only-group repoutils repoutils <command>` instead.
That command installs only `repoutils`, verifies its hashes against `uv.lock`, and does not install the project or other dependencies.

## Commands

Run `repoutils --help` to list all commands, and run `repoutils <command> --help` to show the options for one command.

### New projects

| Command | What it does |
| --- | --- |
| [`create`](docs/commands.md#create) | Makes a new project that uses repoutils in a new directory, checks it, and commits it on `main`, ready for its first push. |

### Repository hygiene

| Command | What it does |
| --- | --- |
| [`check-whitespace`](docs/commands.md#check-whitespace) | Fails on trailing whitespace, bad line endings or a bad final newline in a Git-tracked text file. |
| [`check-sentence-per-line`](docs/commands.md#check-sentence-per-line) | Fails if a Markdown file has two sentences on one line. |
| [`check-doubled-spaces`](docs/commands.md#check-doubled-spaces) | Fails if Markdown prose has two or more spaces between words, and with `--fix`, makes them one space. |
| [`check-prose`](docs/commands.md#check-prose) | Fails if the prose in a configured Markdown file has long sentences, many joined clauses, or too many short sentences. |
| [`check-links`](docs/commands.md#check-links) | Fails if a relative link in a Markdown file points at a file or a heading that does not exist. |
| [`check-blame-ignore-revs`](docs/commands.md#check-blame-ignore-revs) | Fails unless `.git-blame-ignore-revs` lists only full commit hashes that are ancestors of a target commit. |
| [`check-screenshots-dir`](docs/commands.md#check-screenshots-dir) | Fails unless `.gitignore` is the only tracked file in the screenshots directory and ignores all other files in that directory. |
| [`git-config-setup`](docs/commands.md#git-config-setup) | Sets the local `blame.ignoreRevsFile` Git setting. |
| [`long-files`](docs/commands.md#long-files) | Lists the files over a line limit as Markdown (with changed files first), or posts that list to a pull request. |
| [`check-justfile`](docs/commands.md#check-justfile) | Fails unless the justfile has the standard recipes for the features of the project, and their dependencies. |
| [`check-workflows`](docs/commands.md#check-workflows) | Fails unless the project has the standard GitHub Actions workflows for its features, with their names, their jobs and the `repoutils` actions that they use, and the standard jactionlint config. |
| [`check-build-hooks`](docs/commands.md#check-build-hooks) | Fails unless `pyproject.toml` enables and configures the hatchling build hooks of `repoutils`. |
| [`check-repoutils-group`](docs/commands.md#check-repoutils-group) | Fails unless `pyproject.toml` has a `repoutils` dependency group that holds exactly one requirement on `repoutils` and nothing else, and that `dev` includes. |
| [`check-labels`](docs/commands.md#check-labels) | Fails unless `pyproject.toml` defines the labels that a project that uses `repoutils` needs. |
| [`check-agents-md`](docs/commands.md#check-agents-md) | Fails if the root `AGENTS.md` is larger than the 32 KiB that Codex reads. |
| [`ruff-check`](docs/commands.md#ruff-check) | Runs `ruff check --no-cache`, and fails if `ruff` fails or gives any warning. |
| [`check-duplicate-code`](docs/commands.md#check-duplicate-code) | Fails if pylint finds a block of code that is in two places. |

### GitHub Actions workflows

| Command | What it does |
| --- | --- |
| [`actions-lock`](docs/commands.md#actions-lock) | Regenerates `.github/workflows/actions.lock` with `gh actions-lock`, and relocks if verification fails. |
| [`check-pins`](docs/commands.md#check-pins) | Fails unless the workflows pin the required versions of uv and just, use one ref per action repository across workflows and composite actions, and match locked packages' actions. |
| [`just-version`](docs/commands.md#just-version) | Fails if `just` has a newer minor or major release than the justfile requires, or bumps the project to that release. |
| [`check-checkout-credentials`](docs/commands.md#check-checkout-credentials) | Fails on any `actions/checkout` step that does not set `persist-credentials`. |
| [`autofix`](docs/commands.md#autofix) | Starts the PR Fixes workflow on a pull request, and waits for the workflow that pushes its fixes. |
| [`testpypi`](docs/commands.md#testpypi) | Starts the Publish workflow on the branch of a pull request, which publishes a dev version of the branch to TestPyPI. |
| [`claude-route`](docs/commands.md#claude-route) | Reads a comment from standard input and prints `review`, `other` or `none` to route between the Claude workflows. |
| [`claude-self-test-prompt`](docs/commands.md#claude-self-test-prompt) | Prints the prompt of a self-test of `claude.yml` or `claude-code-review.yml`. |
| [`claude-self-test-report`](docs/commands.md#claude-self-test-report) | Prints the report of a self-test of `claude.yml` or `claude-code-review.yml`, from the output of Claude Code. |
| [`comment-command`](docs/commands.md#comment-command) | Reads a comment from standard input and prints `true` or `false` for whether it is a given command, such as `/autofix`. |
| [`push-bundle`](docs/commands.md#push-bundle) | Checks that a Git bundle adds commits to a start commit, and pushes it to a branch with a lease. |
| [`bump-version`](docs/commands.md#bump-version) | Bumps the version of the project in `pyproject.toml` and `uv.lock`, or opens a pull request that bumps it. |
| [`release-tag`](docs/commands.md#release-tag) | Tags the version of the project, pushes the tag over SSH with a deploy key, and creates the GitHub release. |

### uv and Dependabot

| Command | What it does |
| --- | --- |
| [`requirements-min-versions`](docs/commands.md#requirements-min-versions) | Checks or updates the `>=` minimum versions in `pyproject.toml` to match the versions in `uv.lock`. |
| [`dependabot-relock`](docs/commands.md#dependabot-relock) | Re-locks `uv.lock` on a Dependabot branch with the current `uv` version, using the exact package versions from Dependabot. |
| [`check-lock-platforms`](docs/commands.md#check-lock-platforms) | Fails if `uv.lock` contains wheels for platforms that the project does not allow. |
| [`dependabot-uv`](docs/commands.md#dependabot-uv) | Prints the `uv` version of Dependabot, checks the project against it, or bumps the project to it. |
| [`check-dependabot`](docs/commands.md#check-dependabot) | Fails unless `.github/dependabot.yml` has the standard updates, each with the required labels, ignores and groups. |
| [`dependabot-merge`](docs/commands.md#dependabot-merge) | Syncs the open Dependabot pull requests with the default branch and squash-merges the ready ones, one at a time. |
| [`downstream`](docs/commands.md#downstream) | Lists the downstream repositories of this package, bumps one downstream project to a release or a dev version of this package (with `--pr`, in a pull request), or makes sure that each downstream project has an open upgrade issue. |

### Pinned GitHub releases

| Command | What it does |
| --- | --- |
| [`github-releases`](docs/commands.md#github-releases) | Fails if a project whose release assets this project pins has a newer release, or pins the assets of that release. |

### Pull request reporting

| Command | What it does |
| --- | --- |
| [`post-comment`](docs/commands.md#post-comment) | Posts a Markdown file to an issue or a pull request, and edits or hides the previous comment. |
| [`find-comment`](docs/commands.md#find-comment) | Prints JSON that tells whether an issue or a pull request has a comment with the marker of `post-comment`. |
| [`added-strings`](docs/commands.md#added-strings) | Lists the added lines in a pull request that match strings configured in `pyproject.toml` (such as `# noqa:`), or posts the list to the pull request. |
| [`post-patch-coverage`](docs/commands.md#post-patch-coverage) | Posts the patch coverage report from `diff-cover` to a pull request, with the project coverage and its change. |
| [`post-coverage-status`](docs/commands.md#post-coverage-status) | Posts the project and patch coverage of a commit as GitHub commit statuses for information only. |
| [`wait-for-base-coverage`](docs/commands.md#wait-for-base-coverage) | Waits until the base commit of a pull request has a `coverage/project` commit status so that `post-patch-coverage` can compare coverage. |
| [`post-screenshots`](docs/commands.md#post-screenshots) | Uploads PNG files from a directory and posts them to a pull request in a comment. |
| [`recreate-pr`](docs/commands.md#recreate-pr) | Recreates a pull request as a draft from the same branch and closes the original pull request. |
| [`review-pr`](docs/commands.md#review-pr) | Reviews an open GitHub pull request with `agy`, Codex or Claude Code, and posts the code review as a marked comment on the pull request. |

### Issues

| Command | What it does |
| --- | --- |
| [`issues`](docs/commands.md#issues) | Lists the open issues that break the label rules in `pyproject.toml`, have no labels, or have a blank body. |
| [`plan-issue`](docs/commands.md#plan-issue) | Generates an implementation plan for an open GitHub issue with `agy`, Codex or Claude Code, and posts it as a comment on the issue. Unless you pass `--include-untrusted`, it accepts issues only from owners, members and collaborators and omits comments from untrusted authors. |
| [`implement-issue`](docs/commands.md#implement-issue) | Implements an open GitHub issue with `agy`, Codex or Claude Code, and opens a draft pull request that closes the issue. With `--review`, it then reviews the pull request with `review-pr` once its checks finish. |
| [`agent-self-test`](docs/commands.md#agent-self-test) | Checks what the agent that `plan-issue`, `implement-issue` and `review-pr` run can read of GitHub and the web, by asking the agent for facts that only reading each target gives and checking its answers. |

### GitHub repository

| Command | What it does |
| --- | --- |
| [`github-settings`](docs/commands.md#github-settings) | Runs `check`, `ensure` or `dump` across all the GitHub settings commands. |
| [`labels`](docs/commands.md#labels) | Checks or creates the issue labels defined in `pyproject.toml`, or prints the labels that exist in the repository. |
| [`repo-settings`](docs/commands.md#repo-settings) | Checks or updates the repository settings defined in `pyproject.toml`, or prints the current settings of the repository. |
| [`environments`](docs/commands.md#environments) | Checks, creates or updates the deployment environments defined in `pyproject.toml`, or prints the current environments of the repository. |
| [`secrets`](docs/commands.md#secrets) | Checks that the repository has the secrets listed in `pyproject.toml`, or inspects, exports or copies them. |
| [`variables`](docs/commands.md#variables) | Checks that the repository has the variables listed in `pyproject.toml`, with non-empty values. |
| [`deploy-keys`](docs/commands.md#deploy-keys) | Checks or creates the deploy keys declared in `pyproject.toml`, and the secrets that store their private keys. |
| [`rulesets`](docs/commands.md#rulesets) | Checks, creates or updates the branch and tag rulesets defined in `pyproject.toml`, or prints the current rulesets of the repository. |
| [`actions-settings`](docs/commands.md#actions-settings) | Checks or updates the GitHub Actions settings defined in `pyproject.toml`, or prints the current settings of the repository. |
| [`security-settings`](docs/commands.md#security-settings) | Checks or updates the security settings defined in `pyproject.toml` (such as secret protection), or prints the current security settings of the repository. |

### Releases

| Command | What it does |
| --- | --- |
| [`check-attestations`](docs/commands.md#check-attestations) | Fails unless every distribution file in `dist/` has a PEP 740 publish attestation. |
| [`check-install`](docs/commands.md#check-install) | Installs a wheel or a released version, and fails unless it has a `build_info.json` file with a commit. |
| [`version`](docs/commands.md#version) | Prints the version of repoutils, the Git commit it was built from, and where it is installed. |

### AI tools

| Command | What it does |
| --- | --- |
| [`agy-sandbox`](docs/commands.md#agy-sandbox) | Initializes the `agy-auth` microsandbox volume, and runs Antigravity in `microsandbox`. |
| [`agy-usage`](docs/commands.md#agy-usage) | Runs Antigravity's `/usage` command on the host, or inside `agy-sandbox`. |
| [`codex-usage`](docs/commands.md#codex-usage) | Collects OpenAI Codex CLI account, rate limit and usage data from `codex app-server`. |

[Commands](docs/commands.md) describes each command in full, with the GitHub token that it needs.

## Documentation

The `[tool.repoutils]` tables of `pyproject.toml` hold the settings of the commands, and every setting is optional.
[Configuration](docs/configuration.md) shows an example of each table.

These documents describe the commands in more detail:

- [Commands](docs/commands.md): the full description of each command, with the GitHub token that it needs.
- [Making a new project](docs/create.md): `create` and the steps that follow it.
- [Checks](docs/checks.md): `check-prose`, `check-doubled-spaces`, `check-links`, `check-justfile`, `check-workflows`, `check-pins`, the `setup-uv-just` action, and `just-version` with the `just-bump` action.
- [Pull request comments](docs/pr-comments.md): posting from a trusted checkout, `added-strings`, `post-coverage-status`, `post-patch-coverage`, the actions for these four and `post-screenshots`.
- [Marker comments from an external script](docs/marker-comments.md): `find-comment` and `post-comment`.
- [GitHub settings](docs/github-settings.md): `github-settings`, `labels`, `repo-settings`, `actions-settings`, `rulesets`, `environments`, `deploy-keys` and `security-settings`.
- [Secrets and variables](docs/secrets.md): `secrets` and `variables`.
- [Dependabot](docs/dependabot.md): `dependabot-uv`, the `dependabot-fix` action, `check-dependabot` and `dependabot-merge`.
- [GitHub releases](docs/github-releases.md): `github-releases` and the `github-releases-bump` action.
- [Bumping downstream projects after a release](docs/downstream.md): `downstream`.
- [Running PR Fixes with a command](docs/autofix.md): `autofix` and `push-bundle`.
- [Releasing](docs/releasing.md): `testpypi`, `bump-version`, `release-tag` and the `build-dist` action.
- [Publishing a container image](docs/containers.md) describes the `ghcr-push` action.
- [Build hooks](docs/builds.md): the hatchling hooks that record the commit of a build and point the relative links of the README at GitHub.

## Development

See [AGENTS.md](AGENTS.md).
