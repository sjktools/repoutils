# Commands

This page describes each command in more detail than the table in the [README](../README.md#commands).
Run `repoutils <command> --help` to show the options for one command.

## New projects

| Command | What it does |
| --- | --- |
| <a id="create"></a>`create` | Makes a new project that uses repoutils in a new directory, whose name is the project's name. The project depends on the latest release of repoutils on PyPI, or with `--repoutils-from running`, on the repoutils that runs the command, and the command warns when the files it writes may not match that release. It checks for its prerequisites and finds the latest release before it changes anything, then runs `git init -b main`, writes the files, locks the dependencies and the actions, stages the files, runs what `just ci` runs except `lock-check`, and commits on `main`. If a step fails, it leaves the directory in place, uncommitted, and exits with code `1`. It does not create the GitHub repository or change its settings, and prints the steps for that instead. With `--kind django`, it makes a Django project. With `--private`, it leaves out the security settings that GitHub offers a private repository only with GitHub Advanced Security, or not at all (see [Making a new project](create.md)). |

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
| <a id="check-workflows"></a>`check-workflows` | Fails unless `.github/workflows` has the standard workflows for the features of the project, each with its standard file name, `name`, jobs and composite actions of `repoutils`, the jobs of `bump-downstream.yml` that need the full history check out with `fetch-depth: 0`, `ci.yml` cancels the earlier run of a pull request, every workflow sets a top-level `env` (`PYTHONUNBUFFERED: "1"`) and top-level `permissions: {}` and lays out its jobs in block style, and `.github/jactionlint.yaml` has the standard contents (comments, whitespace and quoting aside); with `--extras`, also lists the workflows and jobs beyond the standard (see [Standard workflows](checks.md#standard-workflows)). |
| <a id="check-build-hooks"></a>`check-build-hooks` | Fails unless `pyproject.toml` enables and configures the `repoutils-readme` and `repoutils-build-info` hatchling hooks as required by the features of the project (see [Checking pyproject.toml](builds.md#checking-pyprojecttoml)). |
| <a id="check-repoutils-group"></a>`check-repoutils-group` | Fails unless `pyproject.toml` has a `repoutils` dependency group with exactly one entry, a requirement on the `repoutils` package, and `dev` includes that group with `{ include-group = "repoutils" }`. When a rule fails, it prints the TOML that it expects. It passes without checking in `repoutils` itself. With `--exit-zero`, it reports the problems but exits 0, and it still fails if it can't read or parse `pyproject.toml` (see [repoutils dependency group](checks.md#repoutils-dependency-group)). |
| <a id="check-labels"></a>`check-labels` | Fails unless `[[tool.repoutils.labels]]` in `pyproject.toml` defines the label `upgrade:repoutils`, in every project except `repoutils` itself. It does not check the color or the description of the label. With `--exit-zero`, it reports a missing label but exits 0 (see [Checking the labels in pyproject.toml](github-settings.md#checking-the-labels-in-pyprojecttoml)). |
| <a id="check-agents-md"></a>`check-agents-md` | Fails if `AGENTS.md` in the current directory is larger than 32,768 bytes, the most that Codex reads by default, or than the limit that `[tool.repoutils.agents-md] max-bytes` or `--max-bytes` sets in its place, and prints its size and how to shrink it. Passes if the file is absent, and fails if it can't read the file. With `--exit-zero`, it reports a file over the limit but exits 0. It never shortens the file (see [AGENTS.md size](checks.md#agentsmd-size)). |
| <a id="ruff-check"></a>`ruff-check` | Runs `ruff check --no-cache` with the arguments you give it, and fails if `ruff` fails or gives any warning, such as for an invalid `noqa` directive, which `ruff` only warns about. It runs the `ruff` on `PATH`, such as the one in the dev dependency group of the project under `uv run`. |
| <a id="check-duplicate-code"></a>`check-duplicate-code` | Runs the `duplicate-code` checker of pylint alone, and fails if pylint finds a block of more than `min-similarity-lines` lines (default 20) in two places. It checks the paths named on the command line, or else the configured paths (by default `src`). It runs the `pylint` on `PATH`, such as the one in the dev dependency group of the project under `uv run`. With `--exit-zero`, it reports duplicates but exits 0, and still fails if pylint fails for any other reason (see [Duplicate code](checks.md#duplicate-code)). |

## GitHub Actions workflows

| Command | What it does |
| --- | --- |
| <a id="actions-lock"></a>`actions-lock` | Regenerates `.github/workflows/actions.lock` with `gh actions-lock`, verifies the result with `gh actions-lock --verify`, and falls back to `gh actions-lock --relock` if verification fails, or if the plain run fails and says to relock. It restores the previous lock file if `--relock` moves an already-locked action to another commit, unless you pass `--allow-moved`. |
| <a id="check-pins"></a>`check-pins` | Fails unless every `setup-uv` and `setup-just` workflow step pins the versions required by `pyproject.toml` and the justfile (see [Pinning uv and just](checks.md#pinning-uv-and-just)), every remote `uses:` reference to actions in the same repository across workflows and local composite actions uses the same ref (see [One ref per action](checks.md#one-ref-per-action)), the actions that the project uses from the repository of a locked package that is installed come from the commit of that package (or only from the tag of its version if the package does not record its commit), and pinned composite-action references in Markdown files match `uv.lock` (see [Checking actions against a locked package](checks.md#checking-actions-against-a-locked-package)). With `--fix`, updates outdated Markdown action references to match `uv.lock`, moves outdated version refs in local composite actions to the newest version ref (leaving workflow files untouched), and regenerates `actions.lock`, if it exists, when a composite action changes. |
| <a id="just-version"></a>`just-version` | `check` fails if `just` has a release past its cooldown whose minor or major version is newer than the `minimum-version` of the justfile, and `bump` moves the `minimum-version` and every pin of `just` that `check-pins` checks to that release (with `--pr`, in a new pull request, unless one for that version is already open). A release counts only if it is not a draft or a prerelease and was published at least `--cooldown-days` days ago (default `7`). `bump` never lowers the version (see [Bumping just](checks.md#bumping-just)). |
| <a id="check-checkout-credentials"></a>`check-checkout-credentials` | Fails on any `actions/checkout` step that does not set `persist-credentials`. |
| <a id="autofix"></a>`autofix` | Starts the PR Fixes workflow on a pull request, waits for the workflow that pushes its fixes, and prints the new head commit of the branch. `autofix resolve`, `autofix check-branch`, `autofix merge`, `autofix bundle` and `autofix report` are the subcommands of the two workflows (see [Running PR Fixes with a command](autofix.md#running-pr-fixes-with-a-command)). |
| <a id="testpypi"></a>`testpypi` | Starts the Publish workflow on the branch of a pull request, which publishes a dev version of the branch to TestPyPI, and prints the link to the run (see [Starting a TestPyPI release with a command](releasing.md#starting-a-testpypi-release-with-a-command)). |
| <a id="claude-route"></a>`claude-route` | Reads a comment from standard input and prints `review`, `other` or `none` to route between the Claude workflows. |
| <a id="claude-self-test-prompt"></a>`claude-self-test-prompt` | Prints the prompt that a self-test of `claude.yml` or `claude-code-review.yml` gives Claude Code, for the pull request that `--pr` names and its base branch `--base-ref`. `--workflow` names the workflow, as the two prompts differ in a few phrases. The `claude-self-test-prompt` action runs it, so an upgrade of repoutils brings changes to the prompt to each project that uses the action. |
| <a id="claude-self-test-report"></a>`claude-self-test-report` | Prints the report of a self-test of `claude.yml` or `claude-code-review.yml` under a `### Self-test of <workflow>` heading, with the workflow that `--workflow` names. It reads the report from the last result message in `--execution-file`, the execution file of `claude-code-action`. If the file is empty, missing or holds no report, it says that Claude produced no report, with a link to `--run-url`. The `claude-self-test-report` action runs it, adds the report to the step summary, and gives it as the `report` output and in the file that the `report-file` output names. |
| <a id="comment-command"></a>`comment-command` | Reads a comment from standard input and prints `true` if its first non-blank line is the command it is given, such as `/autofix`, followed only by blank lines, or by a `---` line and anything after it. Otherwise it prints `false`. |
| <a id="push-bundle"></a>`push-bundle` | Fetches the head of a Git bundle, checks that it adds commits to a start commit and, optionally, that it changes only the paths you allow, and pushes it to a branch with a lease on the start commit (see [Pushing a Git bundle](autofix.md#pushing-a-git-bundle)). |
| <a id="bump-version"></a>`bump-version` | Bumps `[project] version` in `pyproject.toml` by one patch, minor or major level, and the entry of the project in `uv.lock` to match, without running `uv`. With `--dev <N>`, it bumps both to a dev version of the new version, numbered `N`, such as `0.4.1.devN`. With `--pr`, it opens a pull request into the default branch, unless one for that version is already open (see [Bumping the version](releasing.md#bumping-the-version)). |
| <a id="release-tag"></a>`release-tag` | `push` tags the checked-out commit `v<version>`, with the version from `pyproject.toml`, and pushes the tag over SSH with a deploy key, unless the tag exists. `release` creates the GitHub release for the tag, unless it exists (see [Tagging a release](releasing.md#tagging-a-release)). At version `0.0.0`, which means that the project is not released yet, both do nothing (see [Unreleased projects](releasing.md#unreleased-projects)). |

## uv and Dependabot

| Command | What it does |
| --- | --- |
| <a id="requirements-min-versions"></a>`requirements-min-versions` | Checks or updates the `>=` minimum versions in `pyproject.toml` to match the versions in `uv.lock`. |
| <a id="dependabot-relock"></a>`dependabot-relock` | Re-locks `uv.lock` on a Dependabot branch with the current `uv` version, using the exact package versions from Dependabot (see [Fixing Dependabot pull requests](dependabot.md#fixing-dependabot-pull-requests)). |
| <a id="check-lock-platforms"></a>`check-lock-platforms` | Fails if `uv.lock` contains wheels for platforms that the project does not allow. |
| <a id="dependabot-uv"></a>`dependabot-uv` | `show` prints the `uv` version from the newest successful Dependabot `uv` update run, `check` fails unless the minimum in `[tool.uv] required-version` is that version, and `bump` changes the project to that `uv` version (with `--pr`, in a new pull request, unless one for that version is already open). |
| <a id="check-dependabot"></a>`check-dependabot` | Fails unless `.github/dependabot.yml` has a `github-actions` update, a `uv` update and, when Git tracks a `Dockerfile*`, a `docker` update. Every update must apply the required labels, each of these updates must ignore the dependency that another workflow bumps, and an update that covers more than one directory must have one group, whose only setting is `group-by: dependency-name` (see [Checking the Dependabot configuration](dependabot.md#checking-the-dependabot-configuration)). |
| <a id="dependabot-merge"></a>`dependabot-merge` | Syncs the open Dependabot pull requests with the default branch and squash-merges them, one at a time, oldest first, but only a pull request that has no conflicts, no unresolved review thread, and no failed check (see [Merging Dependabot pull requests](dependabot.md#merging-dependabot-pull-requests)). |
| <a id="downstream"></a>`downstream` | `list` checks the downstream repositories that a variable names, and prints them as JSON for a job matrix. `plan` also works out the version that a run of the workflow bumps to, from the event that started the run. `bump` changes the pins of a downstream project to a release of this package, or to a dev version on TestPyPI, and re-locks it, moves its uses of the actions of this package to the tag of the release (or for a dev version, to the commit that `--commit` names), and for a release updates pinned references to those actions in Markdown files. When bumping `repoutils` itself, it also brings the justfile of the downstream project up to the standard where safe. With `--pr`, it opens a pull request (for a dev version, a draft test pull request), unless one for that release or a newer one is already open, and closes or comments on open pull requests for earlier versions of the same kind (releases, or dev versions), unless one for a newer version of that kind is open. The pull request of a release links the open `upgrade:<name>` issues of the downstream project with `Closes #N`, so that merging it closes them. `finish` waits for the checks on the pull request, and re-runs failed jobs. It closes the test pull request of a dev version if all its checks pass, and leaves the pull request of a release open. `upgrade-issues` makes sure that each downstream repository has an open `upgrade:<name>` issue, creating the label and the issue where they are missing, and prints the URL of each open upgrade issue. With `--list`, it creates nothing, and only prints the URL of each open upgrade issue, or that a repository has none, adding that it lacks the `upgrade:<name>` label if it does. |

## Pinned GitHub releases

| Command | What it does |
| --- | --- |
| <a id="github-releases"></a>`github-releases` | `check` fails if a project whose release assets this project pins has a newer release, and `bump` pins the assets of that release, and rewrites their URLs and digests in the files that the table's `rewrite` setting lists (with `--pr`, in a new pull request, unless one for that release is already open). |

## Choosing an agent

By default, `plan-issue`, `implement-issue` and `review-pr` use Antigravity (`--harness agy`).
To use Codex on the host, sign in with `codex login` and put `codex` and `gh` on `PATH`.

```sh
repoutils plan-issue https://github.com/owner/repo/issues/7 --harness codex --dry-run
repoutils implement-issue https://github.com/owner/repo/issues/7 --on-host --harness codex --plan --dry-run
repoutils review-pr https://github.com/owner/repo/pull/9 --on-host --harness codex --dry-run
```

On the host, Codex runs with the host environment, which can include credentials.
Use it only with trusted code.
Planning and review use a permission profile that extends the Codex `:read-only` profile with network access, as the legacy `read-only` sandbox has no network setting.
If your Codex configuration sets `sandbox_mode`, Codex ignores permission profiles, so planning and review then run in the sandbox mode that it gives.
Implementation uses `workspace-write` in an independent Git checkout, with network access on even if the Codex configuration turns it off.
Codex runs with `approval_policy` set to `never`, whatever the Codex configuration says, as nobody can answer an approval prompt, so a command that the sandbox blocks fails.
In both sandboxes, Codex's commands can't write under the home directory, so a tool that writes a cache there, such as `uv run`, may fail.
The prompt tells Codex this, and for implementation asks it to say which tests and checks it couldn't run.
For implementation, repoutils sets `TMPDIR` for Codex to a private writable directory outside the files it stages and removes the directory when Codex exits.
To protect the separate Git checkout, repoutils clears extra writable roots and excludes the host temporary directories.
Tools that write directly to `/tmp` instead of using `TMPDIR` may fail.
With `--plan`, the same harness writes any new plan, and a current trusted plan from either harness can be reused.
Pass `--model` to request a model or leave it to Codex.
Omit `--effort` to use the Codex default or Antigravity’s usual `medium`.
If the checkout's `pyproject.toml` sets `[tool.repoutils.agents-md] max-bytes` to other than 32,768, Codex gets it as `project_doc_max_bytes`, on the host and with `--isolate`, so Codex reads as much of `AGENTS.md` as `check-agents-md` allows.
`review-pr --include-untrusted` ignores the setting, as it then comes from the pull request.
Plan and review footers label each setting as requested or default when available.
For omitted settings, repoutils asks the local or guest Codex app server for an ephemeral thread’s settings and falls back to the model’s advertised default effort.
The lookup reports defaults at the time of the query and cannot confirm which settings the completed turn used.
It starts no model turn and a failed lookup does not prevent posting.
For Codex, `--effort` accepts `low`, `medium`, `high` or `xhigh`, subject to model support.
Only Antigravity accepts `--agy-cmd`, `--sandbox` and `--dangerously-skip-permissions`.
With `--isolate`, `implement-issue` (including its `--plan` step) and `review-pr` pass `--dangerously-skip-permissions` to Antigravity automatically.
Standalone `plan-issue --isolate` passes that flag only when you request it.
Every agent requires `--isolate` and either `--no-setup` or an explicit `--setup` for `review-pr --include-untrusted`.

### Reading GitHub and the web

The prompt gives the agent the issue or pull request and its trusted comments, and nothing that they refer to, such as a parent issue, another pull request, another repository or a link.
The prompt tells the agent to read what it needs with `gh` or by fetching it, to use `gh` only to read, and to say in the plan, the review or the description of the pull request what it couldn't read, rather than guess.
For `plan-issue` and `implement-issue`, the agent can read the full Git history without fetching it.
Before setup or the agent runs, `plan-issue`, `implement-issue` and `review-pr` each stop in these cases:

- They can't read the clone's `.git/config`.
- `.git/config` has a setting that a fresh clone doesn't write.
- A remote URL in `.git/config` looks like it holds credentials.

What the agent can read depends on where it runs:

- With `--on-host`, every agent runs with the network access, the environment and the credentials of the host, `gh`'s sign-in included.
  Claude Code and Codex reach the network as Antigravity does, as the section on each agent describes.
- With `--isolate`, the VM has network access, and `microsandbox` gets the GitHub token of the command (`$GITHUB_TOKEN` or `gh auth token`) as a secret, with `--secret GH_TOKEN@api.github.com`.
  The agent sees only a placeholder in `GH_TOKEN`, and `microsandbox` puts the token in place of the placeholder only in the headers of requests to `api.github.com`.
  So `gh` can read private repositories through the API, but Git can't fetch a private repository or push over HTTPS with the token, and a request that sends the placeholder to another host is blocked and logged.
  The default setup installs `gh` if the image lacks it.

`microsandbox` can't filter requests by method or path, so for the length of the run an agent in the VM can also write through the API, with the permissions of the token.
The token itself can't leave the VM.
To keep the token out of the VM, pass `--no-github-token`, and the agent can then read only public repositories, without a token, at 60 requests an hour.
`--include-untrusted` also keeps the token out of the VM, as untrusted text could steer the agent to write to GitHub with it.
To pass the secret, `microsandbox` intercepts TLS on port `443` and adds its own certificate authority to the trust store of the VM, so a tool that pins certificates or ships its own trust store may fail in the VM.
To check what an agent can read, run [`agent-self-test`](#agent-self-test).

### Claude Code on the host

To use Claude Code on the host, sign in with `claude auth login` and put `claude` and `gh` on `PATH`.
To run it in a microVM instead, see [Claude Code in microsandbox](#claude-code-in-microsandbox).

```sh
repoutils plan-issue https://github.com/owner/repo/issues/7 --harness claude --dry-run
repoutils implement-issue https://github.com/owner/repo/issues/7 --on-host --harness claude --plan --dry-run
repoutils review-pr https://github.com/owner/repo/pull/9 --on-host --harness claude --dry-run
```

Claude Code runs with the host environment, which can include credentials.
Use it only with trusted code.
Repoutils starts `claude -p` with the prompt on stdin, and with these settings:

- It loads only your user settings (`--setting-sources user`), so the hooks, `env` and `apiKeyHelper` in the repository's `.claude/settings*.json` don't load.
- It connects no `.mcp.json` servers (`--strict-mcp-config`) and runs no slash commands.
- It runs in auto mode, as interactive use can, so a classifier reviews each action, and asks nobody (`--permission-mode auto --permission-prompts none`).
- It runs shell commands without the Bash sandbox, so they can read GitHub and the web, as Antigravity's can.
- For planning and review, it removes the Edit, Write and NotebookEdit tools and denies edits in the checkout, and the prompt tells Claude Code not to write files there by other means.
- For implementation, it allows edits in the independent Git checkout.

It doesn't use `--bare`, which ignores a subscription sign-in and skips `CLAUDE.md`.
Repoutils stops Claude Code unless its `system/init` event reports the permission mode as `auto`, and fails if that event never arrives.
Auto mode needs a model and an account that support it, and an organization administrator can turn it off.

Repoutils always passes `--model`, as Claude Code's default for a fresh configuration can be a small model.
Without `--model`, it asks for the `model` in the checkout's `[tool.repoutils.claude]` table, or `opus` if that isn't set.
`review-pr --include-untrusted` ignores the setting, as it then comes from the pull request.
`--effort` accepts all five values, and repoutils passes it only when given.
The footer names the model that Claude Code reports when it starts, and the effort only when requested, as Claude Code doesn't report it.
Repoutils publishes nothing unless Claude Code exits with code `0`, its result isn't an error, and its answer isn't empty.
It warns when the sign-in expires within 7 days.

### Claude Code in microsandbox

Use `--harness claude --isolate` on Apple Silicon macOS or Linux with KVM.
Install `gh` and `uvx` on the host.
The `sbx/claude:latest` image supplies Claude Code, at `/home/agent/.local/bin/claude`.
The host runs Git and handles GitHub requests.
Repoutils passes its GitHub token to the VM only as [Reading GitHub and the web](#reading-github-and-the-web) describes, and never your host Claude Code sign-in or settings.

```sh
repoutils plan-issue https://github.com/owner/repo/issues/7 --harness claude --isolate --dry-run
repoutils review-pr https://github.com/owner/repo/pull/9 --harness claude --isolate --dry-run
repoutils implement-issue https://github.com/owner/repo/issues/7 --harness claude --isolate --plan --replan --dry-run
```

Run the command you want from a terminal.
On first use, repoutils creates the `claude-auth` volume and starts `claude auth login` in the VM.
The VM mounts the volume at `/mnt/claude-auth` and sets `CLAUDE_CONFIG_DIR` there.
Follow the sign-in instructions on the terminal, and paste the code that the browser shows.
Repoutils checks the new sign-in and continues the same command.

Before each VM runs setup, repoutils deletes everything in the volume except `.credentials.json`, if that is a regular file.
Claude Code reads these from `CLAUDE_CONFIG_DIR`, and code in an earlier VM could have written any of them:

- `settings.json`, which can hold hooks
- `CLAUDE.md`
- skills, agents and plugins
- `.claude.json`, which can name MCP servers

So each run starts with Claude Code's default settings.
Runs that use the volume take turns, so one run's reset can't delete another's state: a run waits for the lock file `~/.cache/repoutils/claude-auth.lock` from before its reset until its VM is removed.
Then repoutils runs `claude auth status` in the VM, which checks the sign-in without using a model turn.
A missing sign-in starts `claude auth login` once per VM.
If the check fails for another reason, the run stops and leaves the sign-in in place.

If standard input or standard error is not a terminal and sign-in is needed, the command stops and prints a sign-in command.
That command first deletes everything in the volume but the sign-in, as a run does.
Run that command interactively on the same machine with the same microsandbox volume, while no other run uses the volume, then retry.
To reset the sign-in, stop all runs and remove the volume with `uvx microsandbox volume remove claude-auth`.
This deletes all Claude Code state stored there.
The next interactive run creates the volume and prompts for sign-in again.

Repoutils always passes `--model`, as on the host, and turns off Claude Code's auto-updater, so each run uses the image's version.
It warns when the sign-in expires within 7 days, and names the sign-in command for the VM.

#### Trust boundary for Claude Code

The VM has network access.
Claude Code runs with `--dangerously-skip-permissions` and without its Bash sandbox inside the VM, as the VM is the boundary.
It still loads only the user settings in the volume, which the reset removed (`--setting-sources user`), and connects no `.mcp.json` servers (`--strict-mcp-config`).
The repository mount is read-only for planning and review.
For implementation, only the independent Git checkout is writable among the repository files.
The same setup, memory and microsandbox version options apply as for Antigravity.
`review-pr --include-untrusted` works with `--isolate`, and needs `--no-setup` or `--setup`, as for the other agents.
Setup commands and code in the VM can read, change or send away the Claude Code credentials in the writable login volume, and so can Claude Code itself.
Only `.credentials.json` persists to the next run, even with `--dry-run`, as each VM first deletes everything else in the volume.
Use a dedicated account where you can, and avoid untrusted code.
If credentials may have leaked, sign out of all sessions on claude.ai before replacing the volume.

### Codex in microsandbox

Use `--harness codex --isolate` on Apple Silicon macOS or Linux with KVM.
Install `gh` and `uvx` on the host.
The `sbx/codex:latest` image supplies Codex.
The host runs Git and handles GitHub requests.
Repoutils passes its GitHub token to the VM only as [Reading GitHub and the web](#reading-github-and-the-web) describes, and never your host Codex directory.

Run the command you want from a terminal.
On first use, repoutils creates the `codex-auth` volume and starts `codex login --device-auth` in the VM.
The VM mounts the volume at `/mnt/codex-auth` and sets `CODEX_HOME` there so the Codex installation under `/home/agent/.codex/packages` stays visible.
Follow the sign-in instructions on the terminal.
Repoutils checks the new login and continues the same command.

Before each VM runs setup, repoutils deletes everything in the volume except `auth.json`, if that is a regular file.
Codex reads instructions, skills, memories, rules and a `.env` file from `CODEX_HOME`, and code in an earlier VM could have written any of them.
Runs that use the volume take turns, with the lock file `codex-auth.lock`, as for [Claude Code](#claude-code-in-microsandbox).
Then repoutils checks for `auth.json` and asks the guest Codex app server for rate limits, as `codex-usage` does.
This checks the login without using a model turn.
A missing or rejected login starts device sign-in once per VM.
A network error, a service outage or a rate limit error stops the run and leaves the login in place.
A valid response showing no quota left still counts as a successful login check.

If standard error is not a terminal and sign-in is needed, the command stops and prints a login command.
That command first deletes everything in the volume but the sign-in, as a run does.
Run that command interactively on the same machine with the same microsandbox volume, while no other run uses the volume, then retry.
To reset the login, stop all runs and remove the volume with `uvx microsandbox volume remove codex-auth`.
This deletes all Codex state stored there.
The next interactive run creates the volume and prompts for sign-in again.

#### Trust boundary

The VM has network access.
Codex runs with `danger-full-access` and no approval prompts inside the VM.
It also runs with `--ignore-user-config` and `--ignore-rules`.
The repository mount is read-only for planning and review.
For implementation, only the independent Git checkout is writable among the repository files.
The same setup, memory and microsandbox version options apply as for Antigravity.
Setup commands and code in the VM can read, change or send away the Codex credentials and other state in the writable login volume.
Only `auth.json` persists to the next run, even with `--dry-run`, as each VM first deletes everything else in the volume.
Use a dedicated login and avoid untrusted code.
If credentials may have leaked, revoke them before replacing the volume.

#### Live smoke test

Replace the sample URLs with a trusted open issue and pull request.
Use an issue that needs an edit and has no existing implementation branch or linked pull request.

```sh
repoutils plan-issue https://github.com/owner/repo/issues/7 --harness codex --isolate --dry-run
repoutils review-pr https://github.com/owner/repo/pull/9 --harness codex --isolate --dry-run
repoutils implement-issue https://github.com/owner/repo/issues/7 --harness codex --isolate --plan --replan --dry-run
```

Also check mount enforcement from inside the guest.
These probes replace the usual setup commands, so run them separately from the tests above.
Run the writable probe without `--plan` because nested planning uses a read-only checkout.

```sh
readonly_probe='python3 -c "
import errno, tempfile
try:
    with tempfile.NamedTemporaryFile(dir=\".\"):
        raise SystemExit(\"Unexpected writable checkout\")
except OSError as exc:
    if exc.errno != errno.EROFS:
        raise
print(\"Read-only mount confirmed\")
"'
writable_probe='test "$(git rev-parse --is-inside-work-tree)" = true && git rev-parse --verify HEAD && probe=$(mktemp ./.probe.XXXXXX) && rm "$probe" && echo "Writable Git checkout confirmed"'
repoutils plan-issue https://github.com/owner/repo/issues/7 --harness codex --isolate --dry-run --setup "$readonly_probe"
repoutils review-pr https://github.com/owner/repo/pull/9 --harness codex --isolate --dry-run --setup "$readonly_probe"
repoutils implement-issue https://github.com/owner/repo/issues/7 --harness codex --isolate --dry-run --setup "$writable_probe"
```

Expect both read-only checks and the writable checkout check to print their confirmation before Codex starts.
Check that each run streams progress and prints the plan, review or proposed diff without posting or pushing.
With a fresh volume, expect one device sign-in on the first command and no further prompts while the login stays valid.
The `implement-issue --plan --replan` example should start two VMs and pass the unposted plan into implementation.
Check `uvx microsandbox list` for leftover VMs after each run.

## Pull request reporting

| Command | What it does |
| --- | --- |
| <a id="post-comment"></a>`post-comment` | Posts a Markdown file to an issue or a pull request, and edits the previous comment (posting nothing with `--update-only` when none exists), hides it when you pass `--hide-previous`, or leaves it as it is when you pass `--keep-previous` (see [Marker comments from an external script](marker-comments.md), and [Posting another job's report](pr-comments.md#posting-another-jobs-report) for its composite action). |
| <a id="find-comment"></a>`find-comment` | Prints JSON that tells whether an issue or a pull request has a comment with the marker of `post-comment`, and exits with `0` whether or not it finds one (see [Marker comments from an external script](marker-comments.md)). |
| <a id="added-strings"></a>`added-strings` | Lists the added lines in a pull request that match strings configured in `pyproject.toml` (such as `# noqa:`), or posts the list to the pull request. |
| <a id="post-patch-coverage"></a>`post-patch-coverage` | Formats the Markdown patch coverage report from `diff-cover`, adds the project coverage and the change from the base commit, posts the report to a pull request, and warns when coverage drops or falls below a limit. |
| <a id="post-coverage-status"></a>`post-coverage-status` | Posts the project and patch coverage of a commit as GitHub commit statuses for information only. |
| <a id="wait-for-base-coverage"></a>`wait-for-base-coverage` | Waits until the base commit of a pull request has a `coverage/project` commit status so that `post-patch-coverage` can compare coverage. |
| <a id="post-screenshots"></a>`post-screenshots` | Uploads PNG files from a directory and posts them to a pull request in a comment, which later runs edit (see [Screenshots](pr-comments.md#screenshots)). |
| <a id="recreate-pr"></a>`recreate-pr` | Recreates a pull request as a draft from the same branch and closes the original pull request. |
| <a id="review-pr"></a>`review-pr` | Clones the repository of an open GitHub pull request, checks out the pull request head commit, reviews the changes with `agy` by default, and posts the review as a marked comment on the pull request (or prints it with `--dry-run`). It needs `gh` on `PATH`. You must pass `--isolate` or `--on-host`. With `--isolate`, the selected agent runs inside a `microsandbox` microVM, as in `plan-issue`, with the cloned repository mounted read-only and with the same setup commands and memory settings. `--on-host` runs the signed-in agent CLI from `PATH` on this machine, with the environment and credentials of the host, `$GITHUB_TOKEN` included. With `--isolate`, the agent gets the GitHub token of the command only as a placeholder for `api.github.com`, as [Reading GitHub and the web](#reading-github-and-the-web) describes. The agent may run the code of the pull request, such as its tests, so `--include-untrusted` needs `--isolate`. `--include-untrusted` also needs `--no-setup` or `--setup`, as the default setup commands come from the pull request, and it ignores the `[tool.repoutils.agy] memory` setting of the pull request. The prompt includes the pull request description, comments, submitted reviews, inline review comments, and any linked closing issues and their comments. The review comment is the part of the output of the agent between a `BEGIN-PR-REVIEW` line and an `END-PR-REVIEW` line, with local `file://` links rewritten to repository-relative inline code. If the output has no `END-PR-REVIEW` line after it, the review runs to the end of the output. If the output has no `BEGIN-PR-REVIEW` line, the command warns and uses all of the output. The posted comment records the reviewed commit in a hidden `<!-- repoutils-review-commit: <sha> -->` line. A second hidden line records the base branch, the time the command read the pull request, and whether it ran with `--include-untrusted`. The footer names the agent and, for Antigravity, the model that `/model` reports for the same options. By default `--post-mode` is `hide-previous`, which posts a new comment and hides earlier marked review comments as outdated (`replace`, `update-only` and `keep-previous` are also supported). Pass `--expect-head` with a full commit SHA to refuse to review a pull request whose head is another commit, such as one pushed after the checks that the caller waited for. Pass `--skip-if-current` to skip reviewing when a trusted comment already holds a review for the current head commit and base branch of the pull request, made with `--include-untrusted` only if this run has it too. Since that review read the pull request, nobody must have edited the description of the pull request or of a linked issue, and none of the comments or reviews it gives the agent may be newer. Unless you pass `--include-untrusted`, it refuses a pull request opened by anyone other than owners, members and collaborators of the repository. It also leaves out linked issues in another repository or opened by anyone else, and comments and reviews from anyone other than those people and the trusted bots. When `[tool.repoutils.agy] trusted-bots` is not set on the default branch, `review-pr` trusts `github-actions[bot]`, `coderabbitai[bot]`, `github-advanced-security[bot]` and `cubic-dev-ai[bot]` by default. Setting `trusted-bots` replaces this default as well as the default of `plan-issue` and `implement-issue`. A review bot such as CodeRabbit can repeat text from anyone who comments on the pull request, so that text can reach the prompt, which matters most with `--on-host`. |

## Issues

| Command | What it does |
| --- | --- |
| <a id="issues"></a>`issues` | `issues check` reads the open issues of the repository, without pull requests, and lists each issue that breaks a rule (see [Checking the labels of issues](github-settings.md#checking-the-labels-of-issues)). Each `[[tool.repoutils.label-groups]]` entry in `pyproject.toml` gives the rules for the labels that start with its `prefix` and a colon. An issue breaks a rule if it has no labels, has a blank body, or breaks a rule of a group. The report is Markdown, or JSON with `--format json`, and `--output` writes it to a file. The command exits with code `1` if an issue breaks a rule. With `--exit-zero`, it lists those issues but exits with code `0`. It still exits with code `1` if it cannot read the issues or if `pyproject.toml` is malformed. |
| <a id="plan-issue"></a>`plan-issue` | Clones the repository of an open GitHub issue with its full history, generates an implementation plan with `agy` by default, and posts it as a marked comment on the issue (or prints it with `--dry-run`). The posted comment records the commit it planned from in a hidden `<!-- repoutils-plan-commit: <sha> -->` line. The footer names the agent and, for Antigravity, the model that `/model` reports for the same options. Pass `--skip-if-current` to skip planning when a trusted comment already holds a plan for the current head of the default branch, with no later edits to the issue description and no newer comments among those it gives the agent (those of owners, members, collaborators and trusted bots, unless you pass `--include-untrusted`). Unless you pass `--include-untrusted`, it refuses an issue opened by anyone other than owners, members and collaborators of the repository, and gives the agent only the comments of those people and trusted bots. The trusted bots are those that `[tool.repoutils.agy] trusted-bots` names in `pyproject.toml` on the default branch of the repository of the issue, by default only `github-actions[bot]`, as a bot can repeat text from anyone. It runs `agy` without `agy`'s host terminal sandbox unless you pass `--sandbox`, and needs `gh` on `PATH`. Without `--isolate`, it also needs the signed-in agent CLI on `PATH`. Pass `--isolate` (recommended with `--include-untrusted`) to run the agent inside a `microsandbox` microVM with the `agy-auth` volume of `agy-sandbox` for Antigravity, [`codex-auth` for Codex](#codex-in-microsandbox) or [`claude-auth` for Claude Code](#claude-code-in-microsandbox), with the cloned repository mounted read-only (requires `uvx` and `microsandbox` on Apple Silicon macOS or KVM-enabled Linux). Before the agent starts, the command runs each setup command in the microVM, with `UV_PROJECT_ENVIRONMENT` set to `/home/agent/.venv`, and `/home/agent/.venv/bin` then `/home/agent/.local/bin` first on `PATH`. By default, it installs `gh` if the image lacks it, from the `cli/cli` release that repoutils pins, checked against the checksums of the release, and `rust-just` at the minimum version in the `justfile` (or the latest version if there is none). If `uv.lock` and `pyproject.toml` are present, it then installs uv at the minimum version in `[tool.uv] required-version` (if set, as the image's uv may be older), and runs `uv sync --locked` (with `--group dev` when defined). `[tool.repoutils.agy] setup` replaces the default setup commands for a project, each `--setup` replaces them, and `--no-setup` runs none. The microVM gets 4G of memory, as `microsandbox`'s default of 512M is too little for `agy` alongside checks such as mypy and pyright. `[tool.repoutils.agy] memory` changes that for a project, and `--memory` changes it for one run. It runs the latest `microsandbox`, unless `--microsandbox-version` or the `REPOUTILS_MICROSANDBOX_VERSION` environment variable names a version, for a machine that can run only some versions. That setting is not in `pyproject.toml`, as it depends on the machine and not on the project. If `agy` exits with code `255` in the microVM, a signal probably killed it, often because the microVM ran out of memory. The agent in the microVM gets the GitHub token only as a placeholder for `api.github.com`, as [Reading GitHub and the web](#reading-github-and-the-web) describes, but the `agy-auth` volume holds the Antigravity sign-in copied from the host, and the microVM has network access, so an injected prompt could still send that sign-in elsewhere. |
| <a id="implement-issue"></a>`implement-issue` | Clones the repository of an open GitHub issue with its full history, implements the issue with `agy` by default in an independent copy of the checkout, and opens a draft pull request that closes the issue (or prints the diff, title and body with `--dry-run`). You must pass `--isolate` or `--on-host`. With `--isolate`, the selected agent runs inside a `microsandbox` microVM, as in `plan-issue`, but with the copy mounted writable, and with the same setup commands. `--on-host` runs the signed-in agent CLI from `PATH` on this machine. Pass `--plan` to run `plan-issue` first in its own clone (and, under `--isolate`, in a separate microVM with a read-only repository mount) unless a trusted comment already holds a current plan for the head of the default branch, as `--skip-if-current` does in `plan-issue`. With `--plan`, pass `--replan` to plan again regardless, or `--reuse-plan` to reuse any existing trusted plan whatever its age; with `--dry-run`, the unposted plan goes directly to the implementation prompt instead of being posted. `--author` names the login that the token comments as, as in `plan-issue`, for a token that can't look itself up. The host deletes the copied `.git` and any other `.git` entries before staging the changes with the original clone's Git directory. It disables hooks and `core.fsmonitor` so no Git configuration from the agent runs on the host. The pull request body is the part of the output of the agent between a `BEGIN-PR-DESCRIPTION` line and an `END-PR-DESCRIPTION` line, which the prompt asks the agent to write, so the progress notes of the agent stay out of it. If the output has no `END-PR-DESCRIPTION` line after it, the body runs to the end of the output. A marker line inside a code fence doesn't count, unless no `BEGIN-PR-DESCRIPTION` line lies outside one, as an unclosed fence in the progress notes would otherwise hide the markers. If the output has no `BEGIN-PR-DESCRIPTION` line, the command warns and uses all of the output. The host pushes the branch with the Git credentials of the host, and opens the pull request with `$GITHUB_TOKEN` or `gh auth token`. With `--isolate`, the agent gets that token only as a placeholder for `api.github.com`, as [Reading GitHub and the web](#reading-github-and-the-web) describes, so Git can't push with it. With `--on-host`, the agent runs with the environment and credentials of the host, `$GITHUB_TOKEN` included. It refuses an issue from untrusted people as `plan-issue` does, unless you pass `--include-untrusted`. It also refuses to continue in these cases: an open pull request closes or mentions the issue, unless you pass `--force`; its branch `repoutils/issue-<number>` already exists; the agent changed nothing; the change is over `--max-files` (default `100`) or `--max-lines` (default `5000`). If it fails once the agent has started, other than because the agent changed nothing, it keeps the copy that the agent worked on, and prints where it is. With `--review`, once it has printed the URL of the pull request, it waits for the checks on the head commit of the pull request, then runs `review-pr` on it, whether the checks passed or failed. If GitHub returns `404` on the first read of the new pull request, the command retries up to three times. The delays count toward `--review-timeout`. If it still can't read the pull request, it says that the pull request is still open, and exits non-zero. The checks have finished once none is pending, every check that the rulesets of the base branch require is there, and no check has appeared or finished for `--review-quiet-period` seconds (default `60`). So a repository with no checks gets its review after that quiet period. If the head of the pull request moves while it waits, it waits for the checks on the new head instead, and if the base branch changes, it waits for the checks that the new base branch requires. It passes `review-pr` the commit whose checks it waited for as `--expect-head`, and if the head moved before `review-pr` read it, it waits for the checks on the new head and tries again, until `--review-timeout`. `review-pr` runs with the same `--harness`, `--isolate` or `--on-host`, `--model`, `--effort`, `--agy-cmd`, `--setup` or `--no-setup`, `--memory`, `--microsandbox-version`, `--no-github-token`, `--sandbox` and `--dangerously-skip-permissions`, and posts the review as it does by default. It also gets `--include-untrusted` if `implement-issue` has it. With `--review`, `--include-untrusted` needs `--isolate`, and `--setup` or `--no-setup`, as it does in `review-pr`, and `implement-issue` refuses to start without them. If the checks don't finish within `--review-timeout` seconds (default `3600`), or the review fails, the command leaves the pull request open, says what failed, and exits non-zero. With `--dry-run`, it opens no pull request, so it neither waits nor reviews. |
| <a id="agent-self-test"></a>`agent-self-test` | Checks what the agent that `plan-issue`, `implement-issue` and `review-pr` run can read, as [Reading GitHub and the web](#reading-github-and-the-web) describes. It takes the same `--harness`, `--isolate` or `--on-host`, model, setup, memory, `microsandbox` and `--no-github-token` options, and runs the agent in the current directory, mounted read-only with `--isolate`. Its only default setup command installs `gh` if the image lacks it, as the agent runs nothing from the project, and `--setup` and `--no-setup` work as they do for `plan-issue`. Each target is an issue or pull request URL, a repository (`owner/repo` or its URL), or another `http` or `https` URL. With no targets, it uses the latest issue and the latest pull request of the current repository that its owner, a member or a collaborator opened, as the agent may hold the GitHub token. The prompt asks the agent to read each target and answer with one JSON line for each, holding a fact that only reading the target gives: the title and author of an issue, the head commit of a pull request, the head commit of the default branch of a repository, or the `<title>` of a page. The command reads each fact itself with `$GITHUB_TOKEN` or `gh auth token`, and checks the answers, so a guessed answer fails. For a head commit that moved while the agent ran, it reads the commit again. It prints `pass`, `fail` or `couldn't read` (with the reason of the agent) for each target, and exits with code `1` if any target fails, including one the agent didn't answer. A target the agent says it couldn't read doesn't fail. |

## GitHub repository

| Command | What it does |
| --- | --- |
| <a id="github-settings"></a>`github-settings` | Runs `check`, `ensure` or `dump` across all GitHub settings commands below. `check` and `ensure` skip commands not configured in `pyproject.toml`, and `dump` runs all commands. |
| <a id="labels"></a>`labels` | Checks or creates the issue labels defined in `pyproject.toml`, or prints the labels that exist in the repository. |
| <a id="repo-settings"></a>`repo-settings` | Checks or updates the repository settings defined in `pyproject.toml`, or prints the current settings of the repository. |
| <a id="environments"></a>`environments` | Checks, creates or updates the deployment environments defined in `pyproject.toml`, or prints the current environments of the repository. |
| <a id="secrets"></a>`secrets` | Checks that the repository has the Actions, Dependabot and environment secrets listed in `pyproject.toml`, or prints the secret names in the repository. Also checks that workflows use only those secrets, inspects token secrets in a workflow (or starts that workflow and prints its report), or exports secret values encrypted with `age` (or starts that workflow and decrypts its backup). Also copies the secrets that another repository lacks from that export. |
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

## AI tools

| Command | What it does |
| --- | --- |
| <a id="agy-sandbox"></a>`agy-sandbox` | Initializes the `agy-auth` microsandbox volume with settings, onboarding state, and the local OAuth token if present, then runs Antigravity in `microsandbox`. With `--project`, it mounts the current directory at `/home/agent/repo`, runs the same setup commands as `plan-issue --isolate` there (including `--setup` and `--no-setup`), and then runs the command after `--` (by default `agy`) with the same `UV_PROJECT_ENVIRONMENT` and `PATH`. For example, `repoutils agy-sandbox --project -- bash` opens a shell in the configured microVM. The microVM starts afresh each time, so the setup commands run on every start. It gets the memory that `[tool.repoutils.agy] memory` gives (default 4G), unless you pass `--memory` (or `-m`) for `microsandbox`. It takes `--microsandbox-version` and `REPOUTILS_MICROSANDBOX_VERSION` as `plan-issue` does. |
| <a id="agy-usage"></a>`agy-usage` | Runs Antigravity's `/usage` command on the host, or inside `agy-sandbox` with `--sandbox`, which takes `--microsandbox-version` and `REPOUTILS_MICROSANDBOX_VERSION` as `plan-issue` does. With `--json`, it requests JSON output, validates it, and pretty-prints it. |
| <a id="codex-usage"></a>`codex-usage` | Spawns `codex app-server`, performs its JSON-RPC handshake, and queries `account/read`, `account/rateLimits/read` and `account/usage/read`. Prints a human-readable summary by default. With `--json`, it prints an object with `ok`, `account`, `rate_limits`, `usage` and `errors`. If a query fails, it keeps successful results, records the failure in `errors`, sets `ok` to `false` and exits with status 1. Pass `--timeout` to set the per-request timeout in seconds (default `10.0`). |

## GitHub tokens

These commands require a GitHub token:

- any command that posts to an issue or a pull request, and `find-comment` and `post-coverage-status`
- the `github-settings`, `labels`, `repo-settings`, `actions-settings`, `rulesets`, `environments`, `secrets`, `variables`, `deploy-keys`, `security-settings`, `dependabot-uv`, `dependabot-merge`, `github-releases`, `just-version`, `autofix` and `testpypi` commands
- `bump-version --pr`, `downstream bump --pr` and `downstream upgrade-issues`
- `release-tag release`

These commands read the token from `$GITHUB_TOKEN`, or run `gh auth token` when `$GITHUB_TOKEN` is not set.
`push-bundle` also needs a token, and reads it from `$GITHUB_TOKEN` only.
`wait-for-base-coverage` sends `$GITHUB_TOKEN` when it is set, and does not run `gh auth token`.
Of the `secrets` and `variables` subcommands, only `check`, `dump`, `secrets inspect-remote` and `secrets export-remote` use the token.
`autofix merge`, `autofix bundle` and `autofix report` need no token.
`dependabot-uv bump --version <version>` and `just-version bump --version <version>` use the token only with `--pr`.
With `--pr`, `bump-version`, `dependabot-uv bump`, `github-releases bump`, `just-version bump` and `downstream bump` also need the token to have the Pull requests `write` permission.
`downstream bump --pr` also needs the Contents `read` permission, to compare a pull request with its base branch.
On each private downstream repository, it also needs the Issues `read` permission, to find the upgrade issues that a release's pull request closes.
`downstream upgrade-issues` needs the Issues `write` permission on each downstream repository (with `--list`, the Issues `read` permission), and the Variables `read` permission on the upstream repository, unless you pass `--repositories`.
Without `--list`, it also reads the latest release of the upstream repository, which needs the Contents `read` permission on it if it is private.
Their `git push` to `origin` uses Git's own credentials, which need the Contents `write` permission.
A push that changes a workflow file also needs the Workflows `write` permission.

`long-files` and `added-strings` read the Git checkout in the current directory by default.
Pass `--directory <dir>` to read another checkout instead.
The command then reads the files, the Git history and the `pyproject.toml` settings of that checkout.
