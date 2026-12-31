# Modules

This page describes what each module of repoutils does, for contributors and coding agents.
[AGENTS.md](../../AGENTS.md) gives the conventions that every change follows.

- `src/repoutils/cli.py` is the entry point.
  `GROUPS` lists every command with its module and one-line summary, and `main()` dispatches to that module's `run(argv) -> int`.
  It puts back the terminal settings that standard input had, using `src/repoutils/terminal.py`, as a program a command runs (such as microsandbox) may turn off echo and be stopped by Ctrl+C before it turns echo back on.
  It leaves Ctrl+C's `KeyboardInterrupt` traceback alone, as it shows where a command that hung was.
- `src/repoutils/commands/<name>.py` is one module per command (`check-pins` is `check_pins.py`).
  Each parses its own arguments in `run()` with `argparse`, using `prog="repoutils <command>"`.
  Most also have a `main()` with plain parameters that the tests call directly.
- `src/repoutils/config.py` reads the project's `[tool.repoutils]` table from `pyproject.toml` in the current directory.
  Every setting has a default, and command-line options override it.
  Its `repo_pyproject` reads the `pyproject.toml` of a repository on GitHub instead, for `secrets copy` and the trusted bots of `plan-issue`, `implement-issue` and `review-pr`.
- `src/repoutils/ruleset_format.py` is the `rulesets` command's pyproject.toml format, and its conversion to and from GitHub's ruleset JSON.
  It's kept apart from the command for length.
  `src/repoutils/ruleset_labels.py` gives the labels GitHub's ruleset page uses, which `dump` writes as comments.
- `src/repoutils/github.py` holds the GitHub API helpers that every GitHub command shares.
  They are a request function that never follows a redirect with the token to another host, and paginated listing of comments and reviews.
  `token` gives `$GITHUB_TOKEN` or else `gh auth token`, which it asks `gh` for once per process.
  `repo` gives the repository a command was given or else the one `gh` defaults to.
  `paginate` reads each page of a list only when it's reached.
  `get_or_none` and `exists` read a URL that GitHub may answer with 404.
  The request function retries a GET or HEAD, or a GraphQL query, a few times after a network error or a 502, 503 or 504, but not a write, as a write whose connection drops may already have happened.
  It retries such a request, or any request passed `retry=True`, when GitHub limits the rate too: a 429, or a 403 with `Retry-After` or `x-ratelimit-remaining: 0`.
  It waits as long as `Retry-After` or `x-ratelimit-reset` asks, but fails at once if that's over `RATE_LIMIT_MAX_WAIT` (60 seconds), so a run doesn't hang until a primary rate limit resets.
  It also holds `react`, which only warns if reacting to a comment fails.
  Its `finished` tells whether a check run, job or workflow run has finished, by its status or its conclusion, as GitHub can leave a finished one's status as `in_progress`.
  `guarded` prints a command's error from the API, the network or `gh`, or its `ValueError` or `RuntimeError`, and returns 1 for it.
- `src/repoutils/github_comments.py` holds the helpers for the commands that post a marked comment and edit or hide it on later runs, kept apart from `github.py` for length.
  They include `upsert_comment`, `post_marked_comment` and `hide_comments`.
- `src/repoutils/settings_modes.py` adds the `check` and `dump` subcommands of the GitHub settings commands, and `ensure` for those that have it.
  It gives each subcommand `--repo`, and gives `check` `--exit-zero` and, if asked, `--fail-on-unexpected`, so that their help reads the same in each command.
- `src/repoutils/secret_inspect.py` is `secrets inspect`, which reports what each secret a workflow passes it is, kept apart from the command for length.
  `src/repoutils/workflow_summaries.py` is `secrets inspect-remote`, which starts the workflow that runs `secrets inspect` and prints the step summaries it keeps as artifacts.
  `src/repoutils/secret_export.py` is `secrets export`, which encrypts those secrets' values with age for a backup.
  `src/repoutils/secret_export_remote.py` is `secrets export-remote`, which starts the workflow that runs `secrets export`, and decrypts the files it keeps as artifacts with age.
  Unless given `--no-secret-names`, both remote commands pass the workflow the secret names set at each level, as the run's own token can't list them.
  With those names, an environment's job tells its own secrets from inherited ones.
  `src/repoutils/secret_levels.py` is the format they pass those names in, which `secrets inspect` and `secrets export` read.
  `src/repoutils/secret_copy.py` is `secrets copy`, which sets the secrets that another repository lacks to the values that `secrets export-remote` exports.
  `src/repoutils/secret_lists.py` reads the secret names that `[tool.repoutils.secrets]` lists and the names that a repository has on GitHub.
  It's kept apart from `secrets.py` so that `secret_copy.py`, which `secrets.py` imports, can use it without an import cycle.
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
- `src/repoutils/autofix_merge.py` is `autofix merge`, which merges a PR's base branch and resolves conflicts that are only in allowed paths (`pyproject.toml`, `uv.lock` and `.github/workflows/actions.lock`), kept apart from the command for length.
  `src/repoutils/toml_merge.py` merges the three versions of a conflicted `pyproject.toml` line by line and allows edits on adjacent lines.
  It accepts the result only if it parses to the same value as a merge of the three parsed files.
  The `autofix-merge` action runs it in `fix.yml`.
- `src/repoutils/autofix_bundle.py` is `autofix bundle`, which commits a job's changes and bundles its commits for a push job, kept apart from the command for length.
  The `autofix-bundle` action runs it in `fix.yml`, and the `autofix-relock` and `dependabot-fix` actions run it too.
- `src/repoutils/autofix_report.py` is `autofix report`, which words the comment that `fix-push.yml`'s `report` job posts, kept apart from the command for length.
  The `autofix-report` action runs it.
- `src/repoutils/pull_request.py` commits a change to a new branch, pushes it and opens a PR, for `bump-version --pr` and for `bump --pr` in `dependabot-uv`, `downstream` and `github-releases`.
  `implement-issue` uses only its checks and its PR creation, as it commits with `agent_changes.py`.
- `src/repoutils/downstream_bump.py` is `downstream bump`, kept apart from the command for length.
  It works out what is stale and reads the open bump PRs.
  Then it changes the files, putting them back if anything fails, and writes the PR's description.
  `src/repoutils/downstream_pins.py` holds `downstream bump`'s changes to a downstream's pins and its re-lock, kept apart from the command for length.
  It also adds a `[tool.uv.sources]` entry that takes a dev version (a test build) from TestPyPI.
  `src/repoutils/downstream_sources.py` removes a Git or TestPyPI source of the package when a release's tag contains its commit, reading a dev build's commit from its wheel's `build_info.json` on TestPyPI.
  `src/repoutils/upstream_history.py` checks that a release's tag contains a commit, with `git merge-base --is-ancestor` in the upstream's checkout.
  `src/repoutils/downstream_actions.py` moves a downstream's `uses:` of the upstream's actions to the release's tag, and regenerates its `actions.lock`.
  It moves them to a dev version's commit instead, as a dev version has no tag.
  For a release, it also moves a `uses:` at a full commit hash that the tag contains.
  `src/repoutils/downstream_justfile.py` brings a downstream's `justfile` up to the standard when `downstream bump` bumps `repoutils` itself, using `just --dump --dump-format json` and text-only edits.
  `src/repoutils/downstream_prs.py` finds the open PRs of earlier `downstream bump --pr` runs, rebuilds one for the same version when it is behind its base and untouched, and closes or comments on earlier ones.
  It also adds notes to an open bump PR's description, and reports a failed comment or edit without stopping the run.
  A dev version's bump opens a draft test PR with its own marker and branch prefix, so a release's bump and a test bump never close or comment on each other's PRs.
  It also lists the downstream's open `upgrade:<upstream repository name>` issues, which a release's bump PR closes, but a test PR never does.
  `src/repoutils/downstream_issues.py` is `downstream upgrade-issues`, which creates that label and an open issue with it in each downstream that lacks them, and lists the open ones, or with `--list` only lists them.
  `src/repoutils/downstream_plan.py` is `downstream plan`, which works out the version a Bump downstream run bumps to from the event that started it.
  `src/repoutils/downstream_finish.py` is `downstream finish`, which waits for a bump PR's checks and re-runs failed jobs.
  `src/repoutils/pypi_provenance.py` checks that PyPI's provenance for a release, or TestPyPI's for a dev version, names the upstream's repository as its trusted publisher.
- `src/repoutils/coverage_status.py` writes and parses the descriptions of the project and patch coverage commit statuses (`coverage/project` and `coverage/patch` unless `[tool.repoutils.coverage]` renames them), and posts and reads those statuses.
  `post-coverage-status`, `post-patch-coverage` and `wait-for-base-coverage` share it.
- `src/repoutils/pr_checks.py` holds the check reading and waiting that `downstream finish`, `dependabot-merge` and `implement-issue --review` share.
  It reads the checks that a branch's rulesets require, lists a commit's check runs and statuses, waits for them to settle, and re-runs failed Actions jobs.
  It reads a commit's check runs from GraphQL's `statusCheckRollup`, as `gh pr checks` does, since the REST API also lists check runs that GitHub doesn't count as checks (such as Copilot code review's).
- `src/repoutils/dependabot_merge.py` is `dependabot-merge`'s reads and changes of the PRs (its listing, reviews, sync, PR Fixes run and squash merge), kept apart from the command for length.
  It runs PR Fixes on a conflicting PR that Dependabot won't rebase, with `src/repoutils/autofix_start.py`.
- `src/repoutils/release_pins.py` is the format of the pins file that `github-releases bump` writes, kept apart from the command for length.
- `src/repoutils/workflows.py` reads the workflows in `.github/workflows` for the secrets and variables they use and each job's environment, without a YAML parser.
  `secrets check-workflows` and `variables check-workflows` use it.
- `src/repoutils/issue_agent.py` is the code that `plan-issue`, `implement-issue`, `review-pr` and `agent-self-test` share, kept apart from the commands for length.
  Both issue commands clone the full history.
  They and `review-pr` use `check_git_config` to refuse a clone whose `.git/config` has a setting that a fresh clone doesn't write, or credentials in a remote URL, before setup or the agent runs.
  It parses issue and PR URLs, reads issues and comments, and runs the selected harness on the host or in a microsandbox VM.
  `src/repoutils/agent_harness.py` holds the `HARNESSES` table and the `--harness` option.
  The table gives each harness's names, CLI limits, prompt notes and execution hooks.
  `agent_harness.py` also holds `--no-github-token` and the prompt's note on reading references.
  Its `vm_github_token` says whether the VM gets the GitHub token as a `microsandbox` secret for `api.github.com`.
  For `--harness agy`, `src/repoutils/agy_agent.py` builds agy's command and logs the progress in its stream-json output.
  It also asks agy which model it runs.
  For `--harness claude`, `src/repoutils/claude_agent.py` runs Claude Code on the host in auto mode, and checks its stream-json output, including that it started in auto mode.
  For `--harness codex`, `src/repoutils/codex_agent.py` runs Codex on the host and checks the JSON stream in both modes.
  `src/repoutils/codex_sandbox.py` selects the Codex image, creates or reuses the separate `codex-auth` volume and runs Codex in the VM.
  Before setup it resolves the Codex executable, deletes everything in the volume but a regular file `auth.json`, and checks the guest login through the `codex-usage` app-server client.
  If login is needed, it starts device login when stderr is a terminal.
  Otherwise it stops and prints the login command.
  `src/repoutils/claude_sandbox.py` does the same for Claude Code, with the `claude-auth` volume, a regular file `.credentials.json` and `claude auth status`.
  `src/repoutils/sandbox_volume.py` creates and resets the login volumes for both, and holds a host lock on each volume for a whole run.
  `src/repoutils/agent_trust.py` tells trusted authors from the rest, including the bots that `[tool.repoutils.agy] trusted-bots` names on the repository's default branch.
  `src/repoutils/agent_comments.py` is the format of the marked comments that `plan-issue` and `review-pr` post, with the commit each records and its AI footer.
  In the VM, it sets `UV_PROJECT_ENVIRONMENT` to `/home/agent/.venv` with its `bin` on `PATH`, and first runs the setup commands that `agy_sandbox.setup_steps` gives.
  `src/repoutils/commands/plan_issue.py` also holds the plan-freshness check and planning runner (`ensure_plan`) that `implement-issue --plan` calls.
- `src/repoutils/commands/agy_sandbox.py` holds those setup commands, which `agy-sandbox --project` also runs before the command it's given, such as `bash`.
  They come from `--setup` or `[tool.repoutils.agy] setup`.
  It also gives the VM's memory, from `--memory` or `[tool.repoutils.agy] memory` (default 4G), as microsandbox's default of 512M lets the out-of-memory killer stop agy.
  By default, they install `gh` from a pinned release checked against its checksums if the image lacks it.
  They then install `rust-just` at the `justfile`'s minimum version (or latest).
  When `uv.lock` exists, they also install uv at `[tool.uv] required-version`'s minimum, as the image's uv may be older, and run `uv sync --locked`.
  `agy_sandbox.py` also gives the command that runs microsandbox, `uvx microsandbox`, pinned to the version that `--microsandbox-version` or the `REPOUTILS_MICROSANDBOX_VERSION` environment variable gives.
  That version has no `pyproject.toml` setting, as it depends on the machine and not on the project.
- `src/repoutils/pr_conversation.py` reads a PR's comments, reviews and closing issues for `review-pr`.
  Unless given `--include-untrusted`, it keeps only the linked issues and comments from trusted authors.
  It formats it all for the prompt.
  `review_pr.py` filters the PR's own comments and reviews with `agent_trust.py`.
  `src/repoutils/pr_review_comment.py` is the format of `review-pr`'s marked comment, and the check that `--skip-if-current` makes of it.
  Both are kept apart from the command for length.
- `src/repoutils/commands/agent_self_test.py` is `agent-self-test`, which asks the agent for a fact about each target that only reading it gives, and checks the answers against what it reads itself.
- `src/repoutils/implement_review.py` is `implement-issue --review`, which waits for the checks on the new PR with `pr_checks.settle()` and then runs `review-pr` with the same agent settings, kept apart from the command for length.
- `src/repoutils/agent_output.py` extracts delimited Markdown sections from agy's output and rewrites local `file://` URLs into repository-relative inline code, shared by `implement-issue` and `review-pr`.
- `src/repoutils/agent_changes.py` is how `implement-issue` brings the agent's changes back, kept apart from the command for length.
  The agent works on an independent copy of the prepared checkout, including `.git`.
  The host deletes every `.git` entry from the copy when the agent finishes.
  The host then stages that copy with the checkout's own Git directory, with hooks and `core.fsmonitor` turned off, so the host never runs Git against a `.git` that the agent could write.
  It also refuses a change over a size limit.
- `src/repoutils/commands/variables.py` shares its table format, and most of its workings, with `secrets.py` and `secret_lists.py`.
- `src/repoutils/release_versions.py` reads release versions (X.Y.Z) and dev versions (X.Y.Z.devN), for `downstream bump`, `check-pins` and `check-build-hooks`.
  It imports nothing from repoutils, so any module can use it without making an import cycle.
- `src/repoutils/text_files.py` reads and writes the text files that commands edit, as UTF-8 with `newline=""`, so a file written back keeps its own line endings.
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
- `src/repoutils/justfile_standard.py` is the standard justfile recipes that `check-justfile` checks for, with the text it prints for a missing one, and the standard `repoutils` variable.
  A test checks that this repository's `justfile` has each recipe's text, so change the two together.
- `src/repoutils/justfile_expressions.py` reads the expressions in the output of `just --dump --dump-format json`, and tells `check-justfile` whether the eager `git-config-setup` assignment runs a `uv run` that can update `uv.lock`.
  It splits the command into words with `shlex`, and into shell commands at `;`, `&`, `|`, parentheses, redirections and line breaks.
  It is a guard against mistakes, not against a justfile written to get past it, so it reads no command substitution.
- `src/repoutils/workflows_standard.py` is the standard workflows that `check-workflows` checks for: each one's file name, `name` and the composite actions it uses.
  It also holds the standard `.github/jactionlint.yaml`, which `check-workflows` requires too.
  It also gives each one's job IDs, which `check-workflows` requires, and which `--extras` reads to list the jobs beyond them.
  It also marks `ci.yml` as a workflow that must cancel a PR's superseded runs, which `check-workflows` checks in its top-level `concurrency`.
  It also gives `ENV`, the top-level `env` entry (`PYTHONUNBUFFERED: "1"`) that `check-workflows` requires of every workflow, standard or not, along with `permissions: {}` at the top level.
  A test checks that this repository's workflows meet it and have exactly its jobs, so change the two together.
  `bump-github-releases.yml` is the exception, as repoutils pins no GitHub releases, so its copy is the example in `docs/github-releases.md`, which you change with the standard instead.
- `src/repoutils/skeleton.py` renders the files of a new project that uses repoutils, for `repoutils create`.
  The files come from the templates in `src/repoutils/templates/`, which have a `.tmpl` suffix so that this repository's own checks don't read them.
  A template's `# @if <flag>` and `# @endif` lines keep the lines between them only for a project with that feature, kind or author, and `@name@` stands for a value.
  A Django project's own files are the templates in `templates/django/`.
  The justfile isn't a template, as it's the standard recipes of `justfile_standard.py` for the project's features.
  The workflow templates are adapted copies of this repository's workflows, so change a standard workflow's template with the workflow.
  A test renders every combination of features with the `app` and `library` kinds, and a Django project, and runs the offline checks on it, such as `check-workflows` and `check-justfile`.
  The new project takes its versions of uv, just and Python, its dev group's minimums and its actions' refs from this repository's `pyproject.toml`, `justfile` and workflows.
  So Bump uv, Bump just and Dependabot keep them current, with nothing to change in the templates.
  A build has copies of those files in `repoutils/_repo/`, which `[tool.hatch.build.targets.wheel.force-include]` adds.
- `src/repoutils/commands/create.py` is `repoutils create`, which writes the files that `skeleton.py` renders into a new directory and runs the steps that make them a commit.
  It finds the latest release of repoutils on PyPI with `pypi_provenance.get_json()`, unless `--repoutils-from running` makes the project depend on the running repoutils.
  It runs every external command through one runner function that the tests replace.
  That function hides `PYTHONPATH`, `VIRTUAL_ENV` and Git's repository variables from the command.
  `source()` chooses where the new project gets repoutils from, by the build info of the repoutils that runs it.
  The commit comes before `just build smoke`, as `smoke` compares the wheel's commit with the checkout's.
  A failed `smoke` deletes the branch again and leaves the files staged.
  For a Django project, `cooldown_lock()` gives the second `uv lock`, which leaves out the last seven days' releases of every package but repoutils and the dev tools whose minimums come from repoutils' own lock, with what those need.
  A third `uv lock` then takes the cutoff out of `uv.lock` again, and keeps the versions.
- `src/repoutils/docstrings.py` gives the summary a command's `--help` shows, the first paragraph of its module docstring.
  It returns None under `python -OO`, which strips docstrings.
- `README.md` gives a one-line summary of each command, and the files in `docs/` describe the commands in more detail.
  `docs/commands.md` has the full description of each command, in the same groups as `cli.GROUPS`.
  `README.md` links to each of them.
- `docs/configuration.md` shows an example of each `[tool.repoutils]` table.
- `docs/marker-comments.md` is a how-to for scripts outside a repoutils project that use `find-comment` and `post-comment`.
- `tests/test_<module>.py` tests each module, and `tests/test_cli.py` runs every command through `cli.main()`.
  A module with many tests has several files, such as `tests/test_downstream_bump_prs.py`, which share helpers in a module such as `tests/downstream_support.py`.
- `tests/test_imports.py` imports every module, and runs every command's `--help`, in a fresh Python process without site-packages.
  So an import cycle or a third-party import still fails it, even when `tests/conftest.py` has already loaded the modules in an order that works.
  mutmut skips these tests, as its mutated modules need site-packages.
