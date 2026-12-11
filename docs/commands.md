# Commands

This page describes each command in more detail than the table in the [README](../README.md#commands).
Run `repoutils <command> --help` to show the options for one command.

## Repository hygiene

| Command | What it does |
| --- | --- |
| <a id="check-whitespace"></a>`check-whitespace` | Fails on trailing whitespace, a leading blank line, a missing or extra final newline, CRLF line endings, or any other carriage return in any Git-tracked text file. Text files must use LF line endings only. |
| <a id="check-sentence-per-line"></a>`check-sentence-per-line` | Fails if a Markdown file has two sentences on one line. It reads the files named on the command line, or else the configured files (by default `AGENTS.md`, `README.md` and every Markdown file under `docs/`). |
| <a id="check-doubled-spaces"></a>`check-doubled-spaces` | Fails if the prose in a Markdown file has two or more spaces between words, and with `--fix`, makes each of them one space. It reads the files named on the command line, or else the configured files (by default `AGENTS.md`, `README.md` and every Markdown file under `docs/`). |
| <a id="check-prose"></a>`check-prose` | Fails if the prose in a configured Markdown file has long sentences, many joined clauses, or too many short sentences. |
| <a id="check-links"></a>`check-links` | Fails if a relative link in a Markdown file points at a file that does not exist, or at a heading that does not exist. It reads the files named on the command line, or else the configured files (by default `AGENTS.md`, `README.md` and every Markdown file under `docs/`) (see [Links](checks.md#links)). |
| <a id="check-blame-ignore-revs"></a>`check-blame-ignore-revs` | Fails unless `.git-blame-ignore-revs` lists only full commit hashes that are ancestors of a target commit. |
| <a id="check-screenshots-dir"></a>`check-screenshots-dir` | Fails unless `.gitignore` is the only tracked file in the screenshots directory and ignores all other files in that directory. |
| <a id="git-config-setup"></a>`git-config-setup` | Sets the local `blame.ignoreRevsFile` Git setting (idempotent, so a justfile can run it before every recipe). |
| <a id="long-files"></a>`long-files` | Lists the files over a line limit as Markdown (with changed files first), or posts that list to a pull request. |
| <a id="check-justfile"></a>`check-justfile` | Fails unless the justfile has the standard recipes for the features of the project, and `check`, `fix`, `ci` and `patch-coverage` run the standard recipes that they depend on, and with `--extras` lists the recipes and aliases beyond the standard (see [Justfile](checks.md#justfile)). |
| <a id="check-workflows"></a>`check-workflows` | Fails unless `.github/workflows` has the standard workflows for the features of the project, each with its standard file name, `name`, jobs, top-level `env` (`PYTHONUNBUFFERED: "1"`) and composite actions of `repoutils`, `ci.yml` cancels the earlier run of a pull request, and every workflow lays out its jobs in block style; with `--extras`, also lists the workflows and jobs beyond the standard (see [Standard workflows](checks.md#standard-workflows)). |
| <a id="check-build-hooks"></a>`check-build-hooks` | Fails unless `pyproject.toml` enables and configures the `repoutils-readme` and `repoutils-build-info` hatchling hooks as required by the features of the project (see [Checking pyproject.toml](builds.md#checking-pyprojecttoml)). |
| <a id="ruff-check"></a>`ruff-check` | Runs `ruff check --no-cache` with the arguments you give it, and fails if `ruff` fails or gives any warning, such as for an invalid `noqa` directive, which `ruff` only warns about. It runs the `ruff` on `PATH`, such as the one in the dev dependency group of the project under `uv run`. |

## GitHub Actions workflows

| Command | What it does |
| --- | --- |
| <a id="actions-lock"></a>`actions-lock` | Regenerates `.github/workflows/actions.lock` with `gh actions-lock`, verifies the result with `gh actions-lock --verify`, and falls back to `gh actions-lock --relock` if verification fails, or if the plain run fails and says to relock. It restores the previous lock file if `--relock` moves an already-locked action to another commit, unless you pass `--allow-moved`. |
| <a id="check-pins"></a>`check-pins` | Fails unless every `setup-uv` and `setup-just` workflow step pins the versions required by `pyproject.toml` and the justfile (see [Pinning uv and just](checks.md#pinning-uv-and-just)), every remote `uses:` reference to actions in the same repository across workflows and local composite actions uses the same ref (see [One ref per action](checks.md#one-ref-per-action)), the actions that the project uses from the repository of a locked package that is installed come from the commit of that package (or only from the tag of its version if the package does not record its commit), and pinned composite-action references in Markdown files match `uv.lock` (see [Checking actions against a locked package](checks.md#checking-actions-against-a-locked-package)). With `--fix`, updates outdated Markdown action references to match `uv.lock`, moves outdated version refs in local composite actions to the newest version ref (leaving workflow files untouched), and regenerates `actions.lock`, if it exists, when a composite action changes. |
| <a id="check-checkout-credentials"></a>`check-checkout-credentials` | Fails on any `actions/checkout` step that does not set `persist-credentials`. |
| <a id="autofix"></a>`autofix` | Starts the PR Fixes workflow on a pull request, waits for the workflow that pushes its fixes, and prints the new head commit of the branch. `autofix resolve`, `autofix check-branch` and `autofix merge` are the subcommands of the two workflows (see [Running PR Fixes with a command](autofix.md#running-pr-fixes-with-a-command)). |
| <a id="testpypi"></a>`testpypi` | Starts the Publish workflow on the branch of a pull request, which publishes a dev version of the branch to TestPyPI, and prints the link to the run (see [Starting a TestPyPI release with a command](releasing.md#starting-a-testpypi-release-with-a-command)). |
| <a id="claude-route"></a>`claude-route` | Reads a comment from standard input and prints `review`, `other` or `none` to route between the Claude workflows. |
| <a id="comment-command"></a>`comment-command` | Reads a comment from standard input and prints `true` if its first non-blank line is the command it is given, such as `/autofix`, followed only by blank lines, or by a `---` line and anything after it. Otherwise it prints `false`. |
| <a id="push-bundle"></a>`push-bundle` | Fetches the head of a Git bundle, checks that it adds commits to a start commit and, optionally, that it changes only the paths you allow, and pushes it to a branch with a lease on the start commit (see [Pushing a Git bundle](autofix.md#pushing-a-git-bundle)). |
| <a id="bump-version"></a>`bump-version` | Bumps `[project] version` in `pyproject.toml` by one patch, minor or major level, and the entry of the project in `uv.lock` to match, without running `uv`. With `--dev <N>`, it bumps both to a dev version of the new version, numbered `N`, such as `0.4.1.devN`. With `--pr`, it opens a pull request into the default branch, unless one for that version is already open (see [Bumping the version](releasing.md#bumping-the-version)). |
| <a id="release-tag"></a>`release-tag` | `push` tags the checked-out commit `v<version>`, with the version from `pyproject.toml`, and pushes the tag over SSH with a deploy key, unless the tag exists. `release` creates the GitHub release for the tag, unless it exists (see [Tagging a release](releasing.md#tagging-a-release)). |

## uv and Dependabot

| Command | What it does |
| --- | --- |
| <a id="requirements-min-versions"></a>`requirements-min-versions` | Checks or updates the `>=` minimum versions in `pyproject.toml` to match the versions in `uv.lock`. |
| <a id="dependabot-relock"></a>`dependabot-relock` | Re-locks `uv.lock` on a Dependabot branch with the current `uv` version, using the exact package versions from Dependabot (see [Fixing Dependabot pull requests](dependabot.md#fixing-dependabot-pull-requests)). |
| <a id="check-lock-platforms"></a>`check-lock-platforms` | Fails if `uv.lock` contains wheels for platforms that the project does not allow. |
| <a id="dependabot-uv"></a>`dependabot-uv` | `show` prints the `uv` version from the newest successful Dependabot `uv` update run, `check` fails unless the minimum in `[tool.uv] required-version` is that version, and `bump` changes the project to that `uv` version (with `--pr`, in a new pull request, unless one for that version is already open). |
| <a id="check-dependabot"></a>`check-dependabot` | Fails unless `.github/dependabot.yml` has a `github-actions` update, a `uv` update and, when Git tracks a `Dockerfile*`, a `docker` update. Every update must apply the required labels, each of these updates must ignore the dependency that another workflow bumps, and an update that covers more than one directory must have one group, whose only setting is `group-by: dependency-name` (see [Checking the Dependabot configuration](dependabot.md#checking-the-dependabot-configuration)). |
| <a id="dependabot-merge"></a>`dependabot-merge` | Syncs the open Dependabot pull requests with the default branch and squash-merges them, one at a time, oldest first, but only a pull request that has no conflicts, no unresolved review thread, and no failed check (see [Merging Dependabot pull requests](dependabot.md#merging-dependabot-pull-requests)). |
| <a id="downstream"></a>`downstream` | `list` checks the downstream repositories that a variable names, and prints them as JSON for a job matrix. `plan` also works out the version that a run of the workflow bumps to, from the event that started the run. `bump` changes the pins of a downstream project to a release of this package, or to a dev version on TestPyPI, and re-locks it, moves its uses of the actions of this package to the tag of the release (or for a dev version, to the commit that `--commit` names), and for a release updates pinned references to those actions in Markdown files. When bumping `repoutils` itself, it also brings the justfile of the downstream project up to the standard where safe. With `--pr`, it opens a pull request (for a dev version, a draft test pull request), unless one for that release or a newer one is already open, and closes or comments on open pull requests for earlier versions of the same kind (releases, or dev versions), unless one for a newer version of that kind is open. `finish` waits for the checks on the pull request, and re-runs failed jobs. It closes the test pull request of a dev version if all its checks pass, and leaves the pull request of a release open. |

## Pinned GitHub releases

| Command | What it does |
| --- | --- |
| <a id="github-releases"></a>`github-releases` | `check` fails if a project whose release assets this project pins has a newer release, and `bump` pins the assets of that release (with `--pr`, in a new pull request, unless one for that release is already open). |

## Pull request reporting

| Command | What it does |
| --- | --- |
| <a id="post-comment"></a>`post-comment` | Posts a Markdown file to an issue or a pull request, and edits the previous comment (posting nothing with `--update-only` when none exists), hides it when you pass `--hide-previous`, or leaves it as it is when you pass `--keep-previous` (see [Marker comments from an external script](marker-comments.md)). |
| <a id="find-comment"></a>`find-comment` | Prints JSON that tells whether an issue or a pull request has a comment with the marker of `post-comment`, and exits with `0` whether or not it finds one (see [Marker comments from an external script](marker-comments.md)). |
| <a id="added-strings"></a>`added-strings` | Lists the added lines in a pull request that match strings configured in `pyproject.toml` (such as `# noqa:`), or posts the list to the pull request. |
| <a id="post-patch-coverage"></a>`post-patch-coverage` | Formats the Markdown patch coverage report from `diff-cover`, adds the project coverage and the change from the base commit, posts the report to a pull request, and warns when coverage drops or falls below a limit. |
| <a id="post-coverage-status"></a>`post-coverage-status` | Posts the project and patch coverage of a commit as GitHub commit statuses for information only. |
| <a id="wait-for-base-coverage"></a>`wait-for-base-coverage` | Waits until the base commit of a pull request has a `coverage/project` commit status so that `post-patch-coverage` can compare coverage. |
| <a id="post-screenshots"></a>`post-screenshots` | Uploads PNG files from a directory and posts them to a pull request in a comment, which later runs edit (see [Screenshots](pr-comments.md#screenshots)). |
| <a id="recreate-pr"></a>`recreate-pr` | Recreates a pull request as a draft from the same branch and closes the original pull request. |

## Issues

| Command | What it does |
| --- | --- |
| <a id="plan-issue"></a>`plan-issue` | Clones the repository of an open GitHub issue, generates an implementation plan with `agy`, and posts it as a marked comment on the issue (or prints it with `--dry-run`). The posted comment records the commit it planned from in a hidden `<!-- repoutils-plan-commit: <sha> -->` line. Pass `--skip-if-current` to skip planning when a trusted comment already holds a plan for the current head of the default branch, with no later edits to the issue description and no newer comments among those it gives `agy` (only those of owners, members and collaborators, unless you pass `--include-untrusted`). Unless you pass `--include-untrusted`, it refuses an issue opened by anyone other than owners, members and collaborators of the repository, and gives `agy` only the comments of those people. It runs `agy` without `agy`'s host terminal sandbox unless you pass `--sandbox`, and needs `gh` on `PATH`. Without `--isolate`, it also needs a signed-in `agy` on `PATH`. Pass `--isolate` (recommended with `--include-untrusted`) to run `agy` inside a `microsandbox` microVM using the `agy-auth` volume of `agy-sandbox`, with the cloned repository mounted read-only (requires `uvx` and `microsandbox` on Apple Silicon macOS or KVM-enabled Linux). Before `agy`, the command runs each setup command in the microVM, with `UV_PROJECT_ENVIRONMENT` set to `/home/agent/.venv`, and `/home/agent/.venv/bin` then `/home/agent/.local/bin` first on `PATH`. By default, it installs `rust-just` at the minimum version in the `justfile` (or the latest version if there is none). If `uv.lock` and `pyproject.toml` are present, it then installs uv at the minimum version in `[tool.uv] required-version` (if set, as the image's uv may be older), and runs `uv sync --locked` (with `--group dev` when defined). `[tool.repoutils.agy] setup` replaces the default setup commands for a project, each `--setup` replaces them, and `--no-setup` runs none. The microVM gets 4G of memory, as `microsandbox`'s default of 512M is too little for `agy` alongside checks such as mypy and pyright. `[tool.repoutils.agy] memory` changes that for a project, and `--memory` changes it for one run. It runs the latest `microsandbox`, unless `--microsandbox-version` or the `REPOUTILS_MICROSANDBOX_VERSION` environment variable names a version, for a machine that can run only some versions. That setting is not in `pyproject.toml`, as it depends on the machine and not on the project. If `agy` exits with code `255` in the microVM, a signal probably killed it, often because the microVM ran out of memory. The microVM keeps `gh`'s token and `$GITHUB_TOKEN` away from `agy`, but the `agy-auth` volume holds the Antigravity sign-in copied from the host, and the microVM has network access, so an injected prompt could still send that sign-in elsewhere. |
| <a id="implement-issue"></a>`implement-issue` | Clones the repository of an open GitHub issue, implements the issue with `agy` in a copy of the files without `.git`, and opens a draft pull request that closes the issue (or prints the diff, title and body with `--dry-run`). You must pass `--isolate` or `--on-host`. `--isolate` runs `agy` with `--dangerously-skip-permissions` inside a `microsandbox` microVM, as in `plan-issue`, but with the copy mounted writable, and with the same setup commands. `--on-host` runs a signed-in `agy` from `PATH` on this machine. Pass `--plan` to run `plan-issue` first in its own clone (and, under `--isolate`, in a read-only microVM with `--dangerously-skip-permissions`) unless a trusted comment already holds a current plan for the head of the default branch, as `--skip-if-current` does in `plan-issue`. With `--plan`, pass `--replan` to plan again regardless, or `--reuse-plan` to reuse any existing trusted plan whatever its age; with `--dry-run`, the unposted plan goes directly to the implementation prompt instead of being posted. `--author` names the login that the token comments as, as in `plan-issue`, for a token that can't look itself up. It brings the changes back with Git on the host, with hooks and `core.fsmonitor` turned off, and deletes any `.git` that `agy` made first, so no Git configuration from `agy` runs on the host. The pull request body is the part of the output of `agy` between a `BEGIN-PR-DESCRIPTION` line and an `END-PR-DESCRIPTION` line, which the prompt asks `agy` to write, so the progress notes of `agy` stay out of it. If the output has no `END-PR-DESCRIPTION` line after it, the body runs to the end of the output. A marker line inside a code fence doesn't count, unless no `BEGIN-PR-DESCRIPTION` line lies outside one, as an unclosed fence in the progress notes would otherwise hide the markers. If the output has no `BEGIN-PR-DESCRIPTION` line, the command warns and uses all of the output. The host pushes the branch with the Git credentials of the host, and opens the pull request with `$GITHUB_TOKEN` or `gh auth token`. With `--isolate`, `agy` never gets a token. With `--on-host`, `agy` runs with the environment and credentials of the host, `$GITHUB_TOKEN` included. It refuses an issue from untrusted people as `plan-issue` does, unless you pass `--include-untrusted`. It also refuses to continue in these cases: an open pull request closes or mentions the issue, unless you pass `--force`; its branch `repoutils/issue-<number>` already exists; `agy` changed nothing; the change is over `--max-files` (default `100`) or `--max-lines` (default `5000`). If it fails once `agy` has started, other than because `agy` changed nothing, it keeps the copy that `agy` worked on, and prints where it is. |

## GitHub repository

| Command | What it does |
| --- | --- |
| <a id="github-settings"></a>`github-settings` | Runs `check`, `ensure` or `dump` across all GitHub settings commands below. `check` and `ensure` skip commands not configured in `pyproject.toml`, and `dump` runs all commands. |
| <a id="labels"></a>`labels` | Checks or creates the issue labels defined in `pyproject.toml`, or prints the labels that exist in the repository. |
| <a id="repo-settings"></a>`repo-settings` | Checks or updates the repository settings defined in `pyproject.toml`, or prints the current settings of the repository. |
| <a id="environments"></a>`environments` | Checks, creates or updates the deployment environments defined in `pyproject.toml`, or prints the current environments of the repository. |
| <a id="secrets"></a>`secrets` | Checks that the repository has the Actions, Dependabot and environment secrets listed in `pyproject.toml`, or prints the secret names in the repository. Also checks that workflows use only those secrets, inspects token secrets in a workflow (or starts that workflow and prints its report), or exports secret values encrypted with `age` (or starts that workflow and decrypts its backup). |
| <a id="variables"></a>`variables` | Checks that the repository has the Actions and environment variables listed in `pyproject.toml` with non-empty values, or prints the variable names in the repository. Also checks that workflows use only those variables. |
| <a id="deploy-keys"></a>`deploy-keys` | Checks or creates the deploy keys declared in `pyproject.toml` and the secrets that store their private keys, or prints the deploy keys in the repository. |
| <a id="rulesets"></a>`rulesets` | Checks, creates or updates the branch and tag rulesets defined in `pyproject.toml`, or prints the current rulesets of the repository. |
| <a id="actions-settings"></a>`actions-settings` | Checks or updates the GitHub Actions settings defined in `pyproject.toml`, or prints the current settings of the repository. |
| <a id="security-settings"></a>`security-settings` | Checks or updates the security settings defined in `pyproject.toml` (such as secret protection), or prints the current security settings of the repository. |

## Releases

| Command | What it does |
| --- | --- |
| <a id="check-attestations"></a>`check-attestations` | Fails unless every distribution file in `dist/` has a PEP 740 publish attestation. |
| <a id="check-install"></a>`check-install` | Installs a wheel (`--wheel`) or a released version from an index (`--version`) in an isolated environment, and fails unless it has the `build_info.json` file that the `repoutils-build-info` hook writes, with a commit (see [Recording the build commit](builds.md#recording-the-commit-in-a-build)). For a wheel, the commit must be the commit of the checkout, and the file must say whether the checkout has uncommitted changes. For a released version, the command retries while the installation fails, such as while the index does not yet serve the version, and also while a command that it runs exits with a non-zero code, as each one installs the version again, unless another command gives the wrong output. The package needs no command, but for a package with one, `--version-line` requires its `--version` output to give the version and commit as `repoutils --version` does, each `--run` runs it, which must exit with code `0`, and each `--run-with-commit` also requires its output to give the whole commit. |
| <a id="version"></a>`version` | Prints the version of repoutils, the Git commit it was built from, whether that commit is a release, where it is installed, and the Python version. A build is a release only when its commit has a `v` tag and the build has no uncommitted changes. When repoutils runs from a source checkout, it reads the version from `pyproject.toml`, and the commit and the tag from Git. |

## Antigravity

| Command | What it does |
| --- | --- |
| <a id="agy-sandbox"></a>`agy-sandbox` | Initializes the `agy-auth` microsandbox volume with settings, onboarding state, and the local OAuth token if present, then runs Antigravity in `microsandbox`. With `--project`, it mounts the current directory at `/home/agent/repo`, runs the same setup commands as `plan-issue --isolate` there (including `--setup` and `--no-setup`), and then runs the command after `--` (by default `agy`) with the same `UV_PROJECT_ENVIRONMENT` and `PATH`. For example, `repoutils agy-sandbox --project -- bash` opens a shell in the configured microVM. The microVM starts afresh each time, so the setup commands run on every start. It gets the memory that `[tool.repoutils.agy] memory` gives (default 4G), unless you pass `--memory` (or `-m`) for `microsandbox`. It takes `--microsandbox-version` and `REPOUTILS_MICROSANDBOX_VERSION` as `plan-issue` does. |
| <a id="agy-usage"></a>`agy-usage` | Runs Antigravity's `/usage` command on the host, or inside `agy-sandbox` with `--sandbox`, which takes `--microsandbox-version` and `REPOUTILS_MICROSANDBOX_VERSION` as `plan-issue` does. With `--json`, it requests JSON output, validates it, and pretty-prints it. |

## GitHub tokens

These commands require a GitHub token:

- any command that posts to an issue or a pull request, and `find-comment` and `post-coverage-status`
- the `github-settings`, `labels`, `repo-settings`, `actions-settings`, `rulesets`, `environments`, `secrets`, `variables`, `deploy-keys`, `security-settings`, `dependabot-uv`, `dependabot-merge`, `github-releases`, `autofix` and `testpypi` commands
- `bump-version --pr` and `downstream bump --pr`
- `release-tag release`

These commands read the token from `$GITHUB_TOKEN`, or run `gh auth token` when `$GITHUB_TOKEN` is not set.
`push-bundle` also needs a token, and reads it from `$GITHUB_TOKEN` only.
`wait-for-base-coverage` sends `$GITHUB_TOKEN` when it is set, and does not run `gh auth token`.
Of the `secrets` and `variables` subcommands, only `check`, `dump`, `secrets inspect-remote` and `secrets export-remote` use the token.
`autofix merge` needs no token.
`dependabot-uv bump --version <version>` uses the token only with `--pr`.
With `--pr`, `bump-version`, `dependabot-uv bump`, `github-releases bump` and `downstream bump` also need the token to have the Pull requests `write` permission.
`downstream bump --pr` also needs the Contents `read` permission, to compare a pull request with its base branch.
Their `git push` to `origin` uses Git's own credentials, which need the Contents `write` permission.
A push that changes a workflow file also needs the Workflows `write` permission.

`long-files` and `added-strings` read the Git checkout in the current directory by default.
Pass `--directory <dir>` to read another checkout instead.
The command then reads the files, the Git history and the `pyproject.toml` settings of that checkout.
