# CI and workflows

This page describes this repository's CI workflow and the rules that every workflow follows, for contributors and coding agents.
[Releases](releases.md), [Comment commands](comment-commands.md) and [Dependency updates](dependencies.md) describe the other workflows.

## ci.yml

`ci.yml` has these jobs:

- The tests, on Linux for each supported Python version, and on macOS for the latest one only.
  An account below GitHub Enterprise runs at most 5 macOS jobs at once, and a macOS job often waits for a runner, so testing every version on macOS held up CI.
  Set the `MACOS_CI` Actions variable to `false` (in any case, as GitHub compares strings without regard to case) to skip the macOS job while GitHub's macOS runners are too scarce.
  Set it to `true` to run the job again instead of deleting it, as `repoutils variables check` fails without it.
  The macOS job is `test-macos` and not part of `test`'s matrix, as GitHub counts a skipped job as passing the check that `main`'s ruleset requires, but a matrix entry left out reports no check at all.
  `check-and-build` waits for the Linux tests only.
- `check-and-build`, which waits for the Linux tests and then runs `just check`, the build and a smoke test of the wheel.
  `check-and-build` runs even when a test job fails, and then fails too, as GitHub counts a skipped job as passing a required check.
  So `main`'s ruleset names `check-and-build` and the macOS job's check `test (macos-latest, 3.15)`, and not each Linux test job.
  A change to the Linux test matrix then needs no ruleset change.
  Moving the macOS job to a newer Python version renames its check, so the ruleset needs the new name.
- Coverage, which doesn't wait for the tests.
- `create`, which builds the wheel and runs `repoutils create` from it, for a library with no features and for an app with every feature.
  It also runs it for a Django project with `pypi-publication`.
  The new project gets repoutils from the run's commit as a Git source, and the composite actions at that commit's SHA.
  On a pull request, that commit is the pull request's head, and not the merge commit that the other jobs test, as `gh actions-lock` refuses a commit that no branch or tag of the repository has.
  So the job skips a pull request from a fork.
  So its `just check` checks the templates against the commit's standards, and a PR that changes a standard and its template together passes.
  The job uses the read-only `github.token` for `gh actions-lock`, and passes `--owner`, as that token can't read the user that `gh api user` reads.
  It needs network access to PyPI and GitHub.
  `main`'s ruleset doesn't require it.

On a Dependabot pull request, the test jobs, `check-and-build` and `coverage` wait for `dependabot-fix`.
They skip when `dependabot-fix` makes a fix, as `dependabot-push` then pushes a new head that its own run tests.
They still run when `dependabot-fix` fails.
If `dependabot-push` then fails, `check-and-build` runs anyway and fails, as nothing tested the PR's head.
- The coverage report (patch, project and the change from the PR's base) and the long files report, posted as PR comments on PRs from this repository that aren't Dependabot's.
- The project and patch coverage, posted as `coverage/project` and `coverage/patch` commit statuses on `main`'s commits and on PRs that get the comments.

A push to a PR cancels the CI run of the PR's earlier commit, through `ci.yml`'s top-level `concurrency`.
Every other run has its own group, `github.run_id`, so each of `main`'s commits gets its coverage status and release job.
A group keeps only one pending run, so `github.ref` would drop some of them.

A workflow sets `PYTHONUNBUFFERED: "1"` in its top-level `env:`, which `check-workflows` checks in every workflow, standard or not, so a Python step's output appears in the log as it runs and not when the step ends.
`cli.main()` also makes repoutils' standard output line-buffered, so a command needs no `flush=True`.
A workflow also sets `permissions: {}` at the top level, which `check-workflows` checks too, and gives each job its own `permissions:`.
So a job added later without its own block gets no `GITHUB_TOKEN` permissions, rather than the repository's default ones.

Each job that posts to a PR runs the action of the same name (`post-patch-coverage`, `post-coverage-status`, `long-files` or `added-strings`) with `$/`.
On a PR, `$/` names the PR's own commit, like the workflow file itself, as `actions.lock` can't cover a `./` action.
So a PR that breaks one of these commands fails that job, which is a required check.
The coverage jobs read the base commit's `pyproject.toml`.
The `long-files` and `added-strings` actions check out the PR's head into `head/`, and read it only as data, with `--directory`.

## Claude workflows

`claude.yml` and `claude-code-review.yml` run Claude Code when a comment starts with `@claude` (with the `CLAUDE_CODE_OAUTH_TOKEN` secret).
`claude.yml` also runs it when a new issue's description starts with `@claude`, but not when an issue is assigned, as `claude-code-action` checks the description for `@claude` only when the issue is opened.
Their `route` jobs run `repoutils claude-route` through the `claude-route` action, with the runner's `python3`, installing nothing.
On a PR that changes either workflow, its self-test posts its report with the `post-comment` action, which hides the earlier reports.
The self-test's prompt comes from `repoutils claude-self-test-prompt` through the `claude-self-test-prompt` action, in the same way as `claude-route`.
So a downstream project gets the prompt of the repoutils release it uses, and a repoutils PR's self-test uses that PR's prompt.
Its report comes from `repoutils claude-self-test-report` through the `claude-self-test-report` action, which reads it from the `claude-code` action's `execution_file` output and adds it to the step summary.
Both workflows run Claude Code with the `claude-code` action, which holds their shared options.
It pins `anthropics/claude-code-action`, so Dependabot bumps it in one place.
It also installs bubblewrap and socat and sets `CLAUDE_CODE_SUBPROCESS_ENV_SCRUB`, which makes a best-effort scrub of secrets from the environment of Claude's commands.
It passes `append-system-prompt` in a file, as `claude-code-action` drops each line of `claude_args` that starts with `#`.
Both workflows' `pull_request` `paths` list the modules of both commands and all three actions as well.
So a PR that changes only the prompt, the report or the `claude-code` action runs the self-tests too.
A downstream project's copy lists only its own workflow file, as it has none of them.

## Secrets and variables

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

## Step summaries

GitHub's API doesn't serve step summaries, so every job that writes one also uploads it as an artifact.
A step that writes to `$GITHUB_STEP_SUMMARY`, itself or through a command such as `secrets inspect`, starts with a `trap` that copies that file to `$RUNNER_TEMP/step-summaries/<name>.md` when the step exits.
The trap copies it even when the step fails, so a failed step's summary is kept as well.
The job's last step is `Upload the step summaries`.
It uploads that directory as the artifact `step-summaries-${{ github.job }}`, with `if: always()` and `if-no-files-found: ignore`.
Copy both from an existing job, such as `long-files` in `ci.yml`.
A matrix job adds its matrix values to the artifact's name, as each artifact in a run needs its own name.
