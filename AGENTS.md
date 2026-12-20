# AGENTS.md

This file provides guidance to AI coding assistants working with code in this repository.

**`CLAUDE.md` is a symlink to this file**, not a separate file.
Always edit `AGENTS.md` directly.

This file, `README.md` and the files in `docs/` are written one sentence per line, not wrapped at a fixed width, and `just sentence-per-line-check` enforces it.

## What this is

repoutils is a command-line tool, `repoutils <command>`, that collects the checks and CI helpers several projects used to keep in their own `scripts/` directories.
It's published to PyPI, and projects depend on it as a dev dependency.

It must stay standard library only, with no runtime dependencies.
Projects install it alone in CI jobs that hold write-capable tokens or check out untrusted Dependabot branches.
It supports Python 3.12 and later, so don't use newer syntax or `typing` features (e.g. `TypeIs`, or `except A, B:` without parentheses).

## Layout

- `src/repoutils/cli.py` is the entry point.
  `GROUPS` lists every command with its module and one-line summary, and `main()` dispatches to that module's `run(argv) -> int`.
  It puts back the terminal settings that standard input had, using `src/repoutils/terminal.py`, as a program a command runs (such as microsandbox) may turn off echo and be stopped by Ctrl+C before it turns echo back on.
  It leaves Ctrl+C's `KeyboardInterrupt` traceback alone, as it shows where a command that hung was.
- `src/repoutils/commands/<name>.py` is one module per command (`check-pins` is `check_pins.py`).
  Each parses its own arguments in `run()` with `argparse`, using `prog="repoutils <command>"`.
  Most also have a `main()` with plain parameters that the tests call directly.
- `src/repoutils/config.py` reads the project's `[tool.repoutils]` table from `pyproject.toml` in the current directory.
  Every setting has a default, and command-line options override it.
- `src/repoutils/ruleset_format.py` is the `rulesets` command's pyproject.toml format, and its conversion to and from GitHub's ruleset JSON.
  It's kept apart from the command for length.
  `src/repoutils/ruleset_labels.py` gives the labels GitHub's ruleset page uses, which `dump` writes as comments.
- `src/repoutils/github.py` holds the GitHub API helpers the posting commands share.
  They are a request function that never follows a redirect with the token to another host, paginated comment listing, `upsert_comment` and `hide_comments`.
  The request function retries a GET or HEAD, or a GraphQL query, a few times after a network error or a 502, 503 or 504, but not a write, as a write whose connection drops may already have happened.
  It also holds `react`, which only warns if reacting to a comment fails.
  Its `finished` tells whether a check run, job or workflow run has finished, by its status or its conclusion, as GitHub can leave a finished one's status as `in_progress`.
  `guarded` prints a command's error from the API, the network or `gh`, or its `ValueError` or `RuntimeError`, and returns 1 for it.
- `src/repoutils/secret_inspect.py` is `secrets inspect`, which reports what each secret a workflow passes it is, kept apart from the command for length.
  `src/repoutils/workflow_summaries.py` is `secrets inspect-remote`, which starts the workflow that runs `secrets inspect` and prints the step summaries it keeps as artifacts.
  `src/repoutils/secret_export.py` is `secrets export`, which encrypts those secrets' values with age for a backup.
  `src/repoutils/secret_export_remote.py` is `secrets export-remote`, which starts the workflow that runs `secrets export`, and decrypts the files it keeps as artifacts with age.
  Unless given `--no-secret-names`, both remote commands pass the workflow the secret names set at each level, as the run's own token can't list them.
  With those names, an environment's job tells its own secrets from inherited ones.
  `src/repoutils/secret_levels.py` is the format they pass those names in, which `secrets inspect` and `secrets export` read.
- `src/repoutils/uv_bump.py` is `dependabot-uv bump`'s changes to the files that `check-pins` checks, and its re-lock of `uv.lock`, kept apart from the command for length.
  It changes them only if `check-pins` passes, before and after, and puts them back if re-locking fails.
- `src/repoutils/action_refs.py` scans and rewrites remote `uses:` references in `.github/workflows/*.y*ml` and `.github/actions/**/action.y*ml`, shared by `check-pins` and `downstream bump`.
  It checks that every reference to an action's repository uses the same ref, and its `fix` moves outdated version refs in composite actions to the newest ref while leaving workflow files untouched.
- `src/repoutils/locked_actions.py` is `check-pins`' check that the actions in `actions.lock` from a locked package's repository are at the commit in that package's `build_info.json`, kept apart from the command for length.
  It also checks and fixes pinned composite-action references in Markdown files against `uv.lock`, using `src/repoutils/markdown_actions.py`.
- `src/repoutils/markdown_actions.py` finds and rewrites pinned `owner/repo/.github/actions/<action>@v<version>` references in Markdown files, shared by `check-pins` and `downstream bump`.
- `src/repoutils/autofix_start.py` starts `fix.yml` on a PR and follows it until `fix-push.yml` has pushed its fixes, for `repoutils autofix` and `dependabot-merge`.
- `src/repoutils/autofix_runs.py` is `autofix resolve` and `autofix check-branch`, the checks that `fix-push.yml` and `fix.yml` make of a fix run (or relock run) and its PR, kept apart from the command for length.
  The `autofix-resolve` and `autofix-check` actions run them.
- `src/repoutils/autofix_merge.py` is `autofix merge`, which merges a PR's base branch and resolves conflicts that are only in allowed lock files (`uv.lock` and `.github/workflows/actions.lock`), kept apart from the command for length.
  The `autofix-merge` action runs it in `fix.yml`.
- `src/repoutils/pull_request.py` commits a change to a new branch, pushes it and opens a PR, for `bump-version --pr` and for `bump --pr` in `dependabot-uv`, `downstream` and `github-releases`.
  `implement-issue` uses only its checks and its PR creation, as it commits with `agent_changes.py`.
- `src/repoutils/downstream_pins.py` holds `downstream bump`'s changes to a downstream's pins and its re-lock, kept apart from the command for length.
  It also adds a `[tool.uv.sources]` entry that takes a dev version (a test build) from TestPyPI.
  `src/repoutils/downstream_actions.py` moves a downstream's `uses:` of the upstream's actions to the release's tag, and regenerates its `actions.lock`.
  It moves them to a dev version's commit instead, as a dev version has no tag.
  `src/repoutils/downstream_justfile.py` brings a downstream's `justfile` up to the standard when `downstream bump` bumps `repoutils` itself, using `just --dump --dump-format json` and text-only edits.
  `src/repoutils/downstream_prs.py` finds the open PRs of earlier `downstream bump --pr` runs, rebuilds one for the same version when it is behind its base and untouched, and closes or comments on earlier ones.
  A dev version's bump opens a draft test PR with its own marker and branch prefix, so a release's bump and a test bump never close or comment on each other's PRs.
  It also lists the downstream's open `upgrade:<upstream repository name>` issues, which a release's bump PR closes, but a test PR never does.
  `src/repoutils/downstream_plan.py` is `downstream plan`, which works out the version a Bump downstream run bumps to from the event that started it.
  `src/repoutils/downstream_finish.py` is `downstream finish`, which waits for a bump PR's checks and re-runs failed jobs.
  `src/repoutils/pypi_provenance.py` checks that PyPI's provenance for a release, or TestPyPI's for a dev version, names the upstream's repository as its trusted publisher.
- `src/repoutils/pr_checks.py` holds the check reading and waiting that `downstream finish`, `dependabot-merge` and `implement-issue --review` share.
  It reads the checks that a branch's rulesets require, lists a commit's check runs and statuses, waits for them to settle, and re-runs failed Actions jobs.
  It reads a commit's check runs from GraphQL's `statusCheckRollup`, as `gh pr checks` does, since the REST API also lists check runs that GitHub doesn't count as checks (such as Copilot code review's).
- `src/repoutils/dependabot_merge.py` is `dependabot-merge`'s reads and changes of the PRs (its listing, reviews, sync, PR Fixes run and squash merge), kept apart from the command for length.
  It runs PR Fixes on a conflicting PR that Dependabot won't rebase, with `src/repoutils/autofix_start.py`.
- `src/repoutils/release_pins.py` is the format of the pins file that `github-releases bump` writes, kept apart from the command for length.
- `src/repoutils/workflows.py` reads the workflows in `.github/workflows` for the secrets and variables they use and each job's environment, without a YAML parser.
  `secrets check-workflows` and `variables check-workflows` use it.
- `src/repoutils/issue_agent.py` is the code that `plan-issue`, `implement-issue` and `review-pr` share, kept apart from the commands for length.
  It parses issue and PR URLs, reads issues and comments, and runs agy on the host or in a microsandbox VM.
  For `--harness codex`, `src/repoutils/codex_agent.py` runs Codex on the host and checks the JSON stream in both modes.
  `src/repoutils/codex_sandbox.py` selects the Codex image, creates or reuses the separate `codex-auth` volume and runs Codex in the VM.
  Before setup it resolves the Codex executable, deletes everything in the volume but a regular file `auth.json`, and checks the guest login through the `codex-usage` app-server client.
  If login is needed, it starts device login when stderr is a terminal.
  Otherwise it stops and prints the login command.
  `src/repoutils/agent_trust.py` tells trusted authors from the rest, including the bots that `[tool.repoutils.agy] trusted-bots` names on the repository's default branch.
  `src/repoutils/agent_comments.py` is the format of the marked comments that `plan-issue` and `review-pr` post, with the commit each records and its AI footer.
  In the VM, it sets `UV_PROJECT_ENVIRONMENT` to `/home/agent/.venv` with its `bin` on `PATH`, and first runs the setup commands that `agy_sandbox.setup_steps` gives.
  `src/repoutils/commands/plan_issue.py` also holds the plan-freshness check and planning runner (`ensure_plan`) that `implement-issue --plan` calls.
- `src/repoutils/commands/agy_sandbox.py` holds those setup commands, which `agy-sandbox --project` also runs before the command it's given, such as `bash`.
  They come from `--setup` or `[tool.repoutils.agy] setup`.
  It also gives the VM's memory, from `--memory` or `[tool.repoutils.agy] memory` (default 4G), as microsandbox's default of 512M lets the out-of-memory killer stop agy.
  By default, they install `rust-just` at the `justfile`'s minimum version (or latest).
  When `uv.lock` exists, they also install uv at `[tool.uv] required-version`'s minimum, as the image's uv may be older, and run `uv sync --locked`.
  `agy_sandbox.py` also gives the command that runs microsandbox, `uvx microsandbox`, pinned to the version that `--microsandbox-version` or the `REPOUTILS_MICROSANDBOX_VERSION` environment variable gives.
  That version has no `pyproject.toml` setting, as it depends on the machine and not on the project.
- `src/repoutils/implement_review.py` is `implement-issue --review`, which waits for the checks on the new PR with `pr_checks.settle()` and then runs `review-pr` with the same agent settings, kept apart from the command for length.
- `src/repoutils/agent_output.py` extracts delimited Markdown sections from agy's output and rewrites local `file://` URLs into repository-relative inline code, shared by `implement-issue` and `review-pr`.
- `src/repoutils/agent_changes.py` is how `implement-issue` brings agy's changes back, kept apart from the command for length.
  agy works on a copy of the checkout's files without `.git`.
  The host then stages that copy with the checkout's own Git directory, with hooks and `core.fsmonitor` turned off, so the host never runs Git against a `.git` that agy could write.
  It also refuses a change over a size limit.
- `src/repoutils/commands/variables.py` shares its table format, and most of its workings, with `secrets.py`.
- `src/repoutils/release_versions.py` reads release versions (X.Y.Z) and dev versions (X.Y.Z.devN), for `downstream bump`, `check-pins` and `check-build-hooks`.
  It imports nothing from repoutils, so any module can use it without making an import cycle.
- `src/repoutils/block_yaml.py` reads a small YAML file, such as `.github/dependabot.yml`, for `check-dependabot`, without a YAML parser.
  It reads only block mappings and sequences, one-line flow collections and plain or quoted scalars, and refuses anything else, such as an anchor, with a `YamlError`.
- `src/repoutils/markdown.py` holds the Markdown reading that `check-sentence-per-line`, `check-doubled-spaces`, `check-links` and `check-prose` share.
  It skips code fences, and splits a document's prose into sentences or gives its prose lines.
- `src/repoutils/checkout.py` gives the environment for the Git commands that `long-files` and `added-strings` run.
  Its `head_commit` reads the commit a checkout has, and its `nearest_tag` reads the tag that commit comes from.
  It leaves out the Git variables (such as a hook's `GIT_DIR`) that would point them at another repository than the checkout they read.
- `src/repoutils/build_info_hook.py` is a hatchling build hook that writes the commit a build comes from, and its distance from the nearest tag, to `build_info.json`, which `repoutils version` reads with `src/repoutils/build_info.py`.
  Only hatchling and the hook's tests import it, so the runtime stays standard library only.
  repoutils' own build runs the file by path, and other projects use it through the `repoutils-build-info` entry point.
  As hatchling runs it by path, it loads `checkout.py` from beside itself rather than importing `repoutils`.
- `src/repoutils/readme_hook.py` is a hatchling metadata hook that makes `README.md` the long description, with its relative links pointed at the build's tag or commit on GitHub.
  It reads the commit with `build_info_hook.py`, which it loads from beside itself, for the same reason.
  repoutils' own build runs it by path, and other projects use it through the `repoutils-readme` entry point.
- `src/repoutils/justfile_standard.py` is the standard justfile recipes that `check-justfile` checks for, with the text it prints for a missing one.
  A test checks that this repository's `justfile` has each recipe's text, so change the two together.
- `src/repoutils/workflows_standard.py` is the standard workflows that `check-workflows` checks for: each one's file name, `name` and the composite actions it uses.
  It also gives each one's job IDs, which `check-workflows` requires, and which `--extras` reads to list the jobs beyond them.
  It also marks `ci.yml` as a workflow that must cancel a PR's superseded runs, which `check-workflows` checks in its top-level `concurrency`.
  It also requires every standard workflow to set `PYTHONUNBUFFERED: "1"` in its top-level `env`, and `permissions: {}` at the top level.
  A test checks that this repository's workflows meet it and have exactly its jobs, so change the two together.
  `bump-github-releases.yml` is the exception, as repoutils pins no GitHub releases, so its copy is the example in `docs/github-releases.md`, which you change with the standard instead.
- `src/repoutils/docstrings.py` gives the summary a command's `--help` shows, the first paragraph of its module docstring.
  It returns None under `python -OO`, which strips docstrings.
- `README.md` gives a one-line summary of each command, and the files in `docs/` describe the commands in more detail.
  `docs/commands.md` has the full description of each command, in the same groups as `cli.GROUPS`.
  `README.md` links to each of them.
- `docs/configuration.md` shows an example of each `[tool.repoutils]` table.
- `docs/marker-comments.md` is a how-to for scripts outside a repoutils project that use `find-comment` and `post-comment`.
- `tests/test_<module>.py` tests each module, and `tests/test_cli.py` runs every command through `cli.main()`.
- `tests/test_imports.py` imports every module, and runs every command's `--help`, in a fresh Python process without site-packages.
  So an import cycle or a third-party import still fails it, even when `tests/conftest.py` has already loaded the modules in an order that works.
  mutmut skips these tests, as its mutated modules need site-packages.

To add a command:

1. Add its module, with a `run()`.
2. Add it to `cli.GROUPS`.
3. Add its tests, and a case in `tests/test_cli.py` if it needs one.
4. Add it to the table of its group in `README.md` with a one-line summary, and to the same table in `docs/commands.md` with its full description.
   Describe it in more detail in another file in `docs/` if it needs more than the table gives.

Run repoutils' code as a command, `repoutils <command>` or `python -m repoutils <command>`, even from a workflow or action.
Don't give a module its own entry point, such as `if __name__ == "__main__":` or a new `[project.scripts]` entry, when a command will do.
The hatchling hooks are the exception, as hatchling loads them by path.

A command that enforces a rule can take `--exit-zero`, which makes it report what breaks the rule but exit 0.
The option forgives a broken rule and nothing else.
If the command can't tell whether the rule holds, it still exits non-zero, as it does without the option.
That covers a file it can't read, a bad setting in `pyproject.toml`, and a failed request to GitHub.
Give a new `--exit-zero` a test that an error still fails with it.

A command that posts a PR comment finds its earlier comment by a hidden marker, `<!-- <comment-prefix>-<name> -->`.
`comment-prefix` comes from `[tool.repoutils]` (default `repoutils`), so projects that switch from their own scripts keep finding the comments those posted.

## Commands

CI (`.github/workflows/ci.yml`) delegates each step to the `justfile`.
Run `just ci` to run everything CI's test, build and coverage jobs run, or `just --list` for the recipes.
`just check` runs every check except `lock-check` (which `just ci` runs first) without fixing anything.
`just fix` reformats, applies lint autofixes, collapses doubled spaces in prose, updates outdated Markdown action references and regenerates `actions.lock`.
Both need `gh`, logged in, with the gh-actions-lock extension.
By design, `just fix` fixes what `just check` finds, so whatever `just fix` fixes, `just check` must check.
When you add a fix to `just fix`, add the check that goes with it to `just check`.
`just test` runs the tests, and `just coverage` runs them with a coverage report and writes `coverage.xml`.
Before opening a PR, run `just patch-coverage` too, which reports the changed lines the tests miss, and cover them where a test is worth it.
`uv run --group mutation mutmut run` runs mutation testing with mutmut, which copies the project into `mutants/` and runs the tests there.
mutmut copies only `src/`, `tests/`, `pyproject.toml` and `uv.lock`, so a test that reads any other file of the repository needs that file in `[tool.mutmut] also_copy`, or it fails under mutmut.

The justfile runs repoutils' own checks (`whitespace-check`, `check-pins` and so on) from this checkout, so CI dogfoods them.
Recipes that CI runs with a write-capable token or on a Dependabot branch use the justfile's `repoutils` variable.
It runs `python -m repoutils` from `src/` with `uv run --no-project`, installing nothing (not even the project, whose build backend would otherwise run alongside the token).

`just prose-check` runs `check-prose`, which fails if the prose in this file, `README.md` or a file in `docs/` is over a limit.
Its limits are ceilings and not targets, so reword the sentences it lists and leave the rest alone.
A file cut up into very short sentences fails too, and reads no better than one made of long ones.

When you reword documentation, keep every condition and reason it gives.
Dropping a "when" or "only" clause can make a true sentence false.
Use one verb for one action.
Don't use a subcommand's name, such as `ensure` or `check`, as an ordinary verb.
Name the command or setting wherever "it" or "that" could mean more than one thing.
Write exact values as code: exit codes, `true` and `false`, and permission names such as `read`.
Turn a sentence that lists several conditions into a bulleted list.
`README.md` and the files in `docs/` are public, so they spell out "pull request", though this file can say "PR".

`just lint` runs `repoutils ruff-check`, which runs ruff without its cache, and fails on any warning from ruff, such as an invalid noqa directive, which ruff itself only warns about.

`just mypy` type-checks `src` and `tests` in strict mode, so all new code, tests included, needs full type annotations.
`just pyright`, part of `just check`, type-checks them again with pyright in strict mode, as it catches some mistakes that mypy and ruff miss.
Its checks for unknown types are off, as they mostly flag JSON values and code that mypy infers fully.
`[tool.pytest.ini_options]` sets `filterwarnings = ["error"]`, so a warning fails its test.
Fix its cause, or assert it with `pytest.warns` around the call that raises it.

CI pins its tools, and `just check-pins` fails if a pin differs.
Every `setup-uv` step sets `version` to the minimum in `pyproject.toml`'s `[tool.uv] required-version`, and every `setup-just` step sets `just-version` to the justfile's `minimum-version`.
The `prepare-publish` and `setup-uv-just` actions take both versions as inputs, so their steps use `${{ inputs.uv-version }}` and `${{ inputs.just-version }}`, and `check-pins` checks the inputs' defaults instead.
The `build-dist` action takes the uv version in the same way.
Most jobs that run the justfile install uv and just with `setup-uv-just`.
`.github/workflows/actions.lock` pins every action the workflows use to a commit.
After changing any `uses:`, regenerate it with `just fix` or `just actions-lock`, and never edit it by hand.
Those recipes run `repoutils actions-lock`, which wraps `gh actions-lock` (the [github/gh-actions-lock](https://github.com/github/gh-actions-lock) extension) and relocks if `--verify` fails.
`just actions-lock-check`, part of `just check`, verifies it.
CI's `check-and-build` job and `fix.yml` install the extension with the `.github/actions/install-gh-actions-lock` action, which pins its release by version and SHA-256.
That pin lives in the action's `install.sh`, which the `downstream-bump` and `downstream-push` actions run by path.

## CI and releases

`ci.yml` has these jobs:

- The tests, on Linux and macOS for each supported Python version.
- Once the tests pass, `just check`, the build and a smoke test of the wheel.
- Coverage, which doesn't wait for the tests.
- The coverage report (patch, project and the change from the PR's base) and the long files report, posted as PR comments on PRs from this repository that aren't Dependabot's.
- The project and patch coverage, posted as `coverage/project` and `coverage/patch` commit statuses on `main`'s commits and on PRs that get the comments.

A push to a PR cancels the CI run of the PR's earlier commit, through `ci.yml`'s top-level `concurrency`.
Every other run has its own group, `github.run_id`, so each of `main`'s commits gets its coverage status and release job.
A group keeps only one pending run, so `github.ref` would drop some of them.

A workflow sets `PYTHONUNBUFFERED: "1"` in its top-level `env:`, which `check-workflows` checks, so a Python step's output appears in the log as it runs and not when the step ends.
`cli.main()` also makes repoutils' standard output line-buffered, so a command needs no `flush=True`.
A workflow also sets `permissions: {}` at the top level, which `check-workflows` checks too, and gives each job its own `permissions:`.
So a job added later without its own block gets no `GITHUB_TOKEN` permissions, rather than the repository's default ones.

The jobs that post to a PR run no `justfile` and install nothing, as their `GITHUB_TOKEN` can write.
Each runs the action of the same name (`post-patch-coverage`, `post-coverage-status`, `long-files` or `added-strings`) with `$/`, which on a PR names the PR's own commit, like the workflow file itself, as `actions.lock` can't cover a `./` action.
So a PR that breaks one of these commands fails that job, which is a required check.
The coverage jobs read the base commit's `pyproject.toml`.
The `long-files` and `added-strings` actions check out the PR's head into `head/`, and read it only as data, with `--directory`.

Windows isn't supported for development, as `[tool.uv] environments` leaves it out of `uv.lock`, though repoutils itself is pure Python.
On Dependabot PRs, the `dependabot-fix` job re-locks with our uv and syncs the dependency minimums, with the `dependabot-fix` action.
The `dependabot-push` job then pushes the result with the `DEPENDABOT_FIX_TOKEN` secret (a Dependabot secret with contents write), so the push triggers CI.
A job that runs a branch's code never references a token that can push to the repository, as code from an earlier step could read it from a later one.
It hands its commits, as a Git bundle artifact, to a separate push job that runs nothing from the branch (`/autofix` does the same).
Both push jobs use the `push-bundle` action, which checks the bundle and pushes it with `repoutils push-bundle`.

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

Two comments act on an open PR from this repository, when the comment is the command (whitespace aside, optionally followed by a `---` line and a footer).
The commenter's author association must be `OWNER` or `MEMBER`, so outside collaborators and contributors can't use them.
`/testpypi` publishes a dev build of the PR's branch to TestPyPI only.
`testpypi-comment.yml` starts the Publish run with the `testpypi-dispatch` action, which runs `repoutils testpypi`.
A caller that wants to start the workflow directly can run `repoutils testpypi` itself.
`/autofix` runs `just fix` on the PR's branch and pushes the result (with the `AUTOFIX_TOKEN` secret).
It dispatches `fix.yml` on the PR's branch, which runs `just fix` with no secrets and uploads its commits as a Git bundle.
Then `fix-push.yml` checks that the bundle only adds commits to the branch, and pushes them from `main`, where it always runs.
The bundle may hold only a merge of the PR's base and one commit that changes nothing in `.github/workflows` but `actions.lock`.
That merge must be clean, or conflict only in `uv.lock` and `.github/workflows/actions.lock` and differ from Git's merge only in the conflicted paths.
`autofix-comment.yml` runs the `autofix-start` action, which runs `repoutils autofix`.
That waits for the fix run and dispatches `fix-push.yml` itself, as a run dispatched with a `GITHUB_TOKEN` starts no `workflow_run` workflow.
A `workflow_run` trigger covers a fix run that a person starts by hand.
`repoutils autofix` passes the PR's number to `fix.yml`, which puts it in the run's name, as GitHub's API gives a run's name but not its inputs, and `fix-push.yml` reads it from there.
A fix run started by hand without a number needs the branch to have exactly one open PR in this repository.
Each fix run gets one new comment on the PR saying how it went, whether it pushed fixes, found nothing to fix, failed or couldn't start, and hides the earlier ones, as GitHub notifies nobody of an edit.
If GitHub refuses to start a run, the comment gives GitHub's reason, and says how to fix an `actions.lock` that doesn't list every action `fix.yml` uses.
`fix-push.yml`'s `report` job posts it with the `post-comment` action, and `autofix-start` posts it only if that job didn't succeed.
When GitHub refuses to start `fix.yml` for an incomplete `actions.lock`, or `fix.yml` fails at `Set up job` on a missing lockfile pin, `autofix-comment.yml` relocks the branch itself, as it runs from `main` with `main`'s lock:

- Its `relock` job runs the `autofix-relock` action, with no secrets and contents `read`, which uploads a bundle only if `actions.lock` changed.
- Its `retry` job runs the `autofix-start` action, which runs `repoutils autofix --relocked <run ID>`.
  That has `fix-push.yml` push the bundle, if there is one, then starts `fix.yml` again on the head the branch is then at.
- `fix-push.yml` tells that relock run by its workflow, event and run name (`Comment on #<PR>`), and pushes only one commit that changes only `actions.lock`.

The fix runs on the branch rather than on `main` because code in a run can write to the Actions cache of the run's branch.
On `main`, that would reach the jobs that publish, tag or bump a release, which use no cache either, as a second line of defence.
`AUTOFIX_TOKEN` lives in the `autofix` environment, which only `main` can deploy to, as with `release`.
It needs Workflows write as well as Contents write, as a fix may change `actions.lock`.
So only `fix-push.yml`'s path rule keeps a bundle from changing the workflows themselves.
`fix.yml` checks its own run with the `autofix-check` action and merges the base with the `autofix-merge` action, and `fix-push.yml`'s `resolve` job checks the fix run with the `autofix-resolve` action.
`repoutils autofix <PR>` starts a fix run as the comment does, for a caller that wants to start the workflow directly and wait for the result.
It finds the push run that GitHub starts by `fix-push.yml`'s run name, which names the fix run, so keep the command and the workflow in step.
If the fix run was started by `github-actions[bot]`, or no push run appears within two minutes, the command starts `fix-push.yml` on `main` itself.
`fix-push.yml` runs one at a time for each fix run, so if GitHub's own push run also turns up late, the second run finds the fixes pushed and stops without a comment.

`bump-uv.yml` runs weekly, after Dependabot's uv run, and opens a PR that bumps uv to Dependabot's version with `repoutils dependabot-uv bump --pr`.
Its `bump` job runs the `uv-bump` action, which re-locks with the new uv and no token that can write.
That action hands `uv.lock` to the `push` job as an artifact.
The `push` job runs the `uv-bump-push` action, which makes the other changes for the same version with `--lock-file` and the action's own repoutils.
That action then opens the PR with the `UV_BUMP_TOKEN` secret.
That secret lives in the `uv-bump` environment, which only `main` can deploy to.
It needs Contents and Pull requests write, and Workflows write, as the PR changes the `setup-uv` pins.
Downstreams use both actions too.
The actions don't check the branch, so each workflow's `bump` job checks the default branch in its `if`.

`dependabot-merge.yml`, run by hand from `main`, merges the open Dependabot PRs one at a time with `repoutils dependabot-merge`.
Its one job runs the `dependabot-merge` action, which checks out nothing and runs the action's own repoutils.
It uses the `DEPENDABOT_MERGE_TOKEN` secret, which lives in the `dependabot-merge` environment, which only `main` can deploy to.
That token needs Contents, Pull requests and Workflows write, as most Dependabot PRs change workflows, and Actions write, to re-run failed jobs, run PR Fixes on a conflicting PR and find its own run.
A merge with the `GITHUB_TOKEN` would start no CI or release on `main`.
On the default branch, `dependabot-merge` leaves out these GitHub Actions runs:

- runs whose event is `workflow_dispatch`, `schedule`, `repository_dispatch` or `workflow_run`.
- Dependabot's own runs, whose workflow path starts with `dynamic/dependabot/`.
- the jobs of its own run.

`bump-downstream.yml` runs when Publish succeeds on a `v*` tag.
It opens a PR in each repository that the `DOWNSTREAM_REPOS` variable names, with `repoutils downstream bump --pr`.
Each of its jobs runs one composite action in `.github/actions/`: `downstream-plan`, `downstream-bump`, `downstream-push` or `downstream-finish`.
The actions find repoutils' source relative to `${{ github.action_path }}`, so other projects can use them too.
For the same reason, they run other files of this repository by that path, and never with `uses: ./`, which names the caller's repository.
As in Bump uv, the `bump` job re-locks with no token that can write.
It also moves each `uses:` of repoutils' actions to the release's tag, updates pinned references to those actions in Markdown files, and regenerates `actions.lock` with `gh actions-lock`.
If `gh actions-lock --verify` then fails, it relocks with `gh actions-lock --relock` and verifies again, as a plain run can leave an action that repoutils' actions use out of their lock entry, and can't repair that.
The bump fails if the relock moves an action already in the old lock to another commit, as relocking can advance floating refs.
The `push` job opens the PR with the `DOWNSTREAM_TOKEN` secret, and takes `uv.lock` and `actions.lock` from the `bump` job as data.
It moves the `uses:` again itself.
Before it commits `actions.lock`, it checks the file with `gh actions-lock --verify`, and checks that no other action's commit changed.
That secret lives in the main-only `downstream` environment, and needs Contents and Pull requests write on each downstream.
It also needs Workflows write on each downstream where the PR changes a file in `.github/workflows`, such as a workflow or `actions.lock` that uses repoutils' actions.
It also needs Actions write, so that `downstream finish` can re-run failed jobs.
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

`claude.yml` and `claude-code-review.yml` run Claude Code when a comment starts with `@claude` (with the `CLAUDE_CODE_OAUTH_TOKEN` secret).
Their `route` jobs run `repoutils claude-route` through the `claude-route` action, with the runner's `python3`, installing nothing.
On a PR that changes either workflow, its self-test posts its report with the `post-comment` action, which hides the earlier reports.
`[tool.repoutils.secrets]` in `pyproject.toml` lists the secrets these workflows use, which `repoutils secrets check` confirms the repository has.
Update it when a workflow starts or stops using one, as `just secrets-workflows-check` fails if the two differ.
A workflow that uses an Actions variable (`vars.NAME`) needs it listed in `[tool.repoutils.variables]` in the same way, which `just variables-workflows-check` checks.
`inspect-secrets.yml`, run by hand from `main`, reports what each of them is with `repoutils secrets inspect`.
Its `plan` job lists the environments that `[tool.repoutils.secrets]` gives secrets to, with the `secrets-environments` action, which runs `repoutils secrets environments`.
Its matrix then has a job for the repository and one for each of those environments.
Each of them runs the `inspect-secrets` action, which also uploads the job's step summary.
`export-secrets.yml` is run the same way, and backs up their values with `repoutils secrets export`, encrypted to the GitHub key that the `SECRETS_EXPORT_KEY` variable names.
Each of its matrix jobs runs the `export-secrets` action, which uploads the encrypted file and the step summary.
`ci.yml`'s `secrets-export` job checks on every PR that this still works, with the `export-secrets-test` action, which runs `secrets export --self-test` to round-trip made-up secrets.
Both actions install age with `.github/actions/export-secrets/install-age.sh`, which pins its release by version and SHA-256.
Downstreams use both actions too, so the `main` check stays in each workflow's `if`, and out of the actions.

GitHub's API doesn't serve step summaries, so every job that writes one also uploads it as an artifact.
A step that writes to `$GITHUB_STEP_SUMMARY`, itself or through a command such as `secrets inspect`, starts with a `trap` that copies that file to `$RUNNER_TEMP/step-summaries/<name>.md` when the step exits.
The trap copies it even when the step fails, so a failed step's summary is kept as well.
The job's last step, `Upload the step summaries`, uploads that directory as the artifact `step-summaries-${{ github.job }}`, with `if: always()` and `if-no-files-found: ignore`.
Copy both from an existing job, such as `long-files` in `ci.yml`.
A matrix job adds its matrix values to the artifact's name, as each artifact in a run needs its own name.

## Issue labels

`pyproject.toml`'s `[[tool.repoutils.labels]]` defines the labels, as exolot and taxtracker use them.
`repoutils labels check` reports any the repository lacks, and `repoutils labels ensure` creates them.

Issues are labelled `dimension:value`.
When you file an issue, give it one `type:` and one `priority:` label, a `size:` label unless it's a parent issue, and any `concern:` labels that apply.

`type:` (exactly one):

- `bug`: something behaves wrongly.
- `feature`: a new capability, such as a new command.
- `improvement`: makes something that already works better.
- `maintenance`: refactors, dead code, CI or dependencies, with no visible change.
- `docs`: documentation only.

`priority:` (exactly one), defined by what to do about it:

- `p0`: drop everything, as a release is broken, or a check passes or fails wrongly.
- `p1`: do next.
- `p2`: worth doing when convenient.
- `p3`: someday/maybe.

`size:` (exactly one, except on parent issues), by how many PRs it takes rather than hours:

- `s`: one small PR.
- `m`: one PR that needs some design.
- `l`: several PRs.

An `l` issue should become a parent issue with sub-issues.
Parent issues get no `size:` label, but their sub-issues do.

`concern:` (zero or more):

- `security`: a security risk or hardening.
- `breaking`: changes commands, options, config or exit codes that projects rely on.

`question` is for issues that ask something rather than report or request something.
`dependencies` marks Dependabot's PRs, which also get `type:maintenance` (`.github/dependabot.yml` sets both).
Close duplicates and things that won't be done with GitHub's "duplicate" and "not planned" close reasons, as there are no labels for them.
Use only these labels: applying a label that doesn't exist creates a new grey one, so a typo or a new value silently adds to the scheme.
