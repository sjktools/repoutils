# Dependency updates

This page describes the workflows that keep this repository's dependencies up to date, for contributors and coding agents.

## Dependabot pull requests

Windows isn't supported for development, as `[tool.uv] environments` leaves it out of `uv.lock`, though repoutils itself is pure Python.
On Dependabot PRs, the `dependabot-fix` job re-locks with our uv and syncs the dependency minimums, with the `dependabot-fix` action.
The `dependabot-push` job then pushes the result with the `DEPENDABOT_FIX_TOKEN` secret (a Dependabot secret with contents write), so the push triggers CI.
A job that runs a branch's code never references a token that can push to the repository, as code from an earlier step could read it from a later one.
It hands its commits, as a Git bundle artifact, to a separate push job that runs nothing from the branch (`/autofix` does the same).
Both push jobs use the `push-bundle` action, which checks the bundle and pushes it with `repoutils push-bundle`.

## Bump uv

`bump-uv.yml` runs weekly, after Dependabot's uv run, and opens a PR that bumps uv to Dependabot's version with `repoutils dependabot-uv bump --pr`.
Its `bump` job runs the `uv-bump` action, which re-locks with the new uv and no token that can write.
That action hands `uv.lock` to the `push` job as an artifact.
The `push` job runs the `uv-bump-push` action, which makes the other changes for the same version with `--lock-file` and the action's own repoutils.
That action then opens the PR with the `UV_BUMP_TOKEN` secret.
That secret lives in the `uv-bump` environment, which only `main` can deploy to.
It needs Contents and Pull requests write, and Workflows write, as the PR changes the `setup-uv` pins.
Downstreams use both actions too.
The actions don't check the branch, so each workflow's `bump` job checks the default branch in its `if`.

## Bump just

`bump-just.yml` runs weekly and opens a PR that bumps just to its newest minor release past a seven-day cooldown, with `repoutils just-version bump --pr`.
Its one job runs the `just-bump` action, which edits only text and runs the action's own repoutils, so unlike Bump uv it needs no job without the token.
That action opens the PR with the `JUST_BUMP_TOKEN` secret.
That secret lives in the `just-bump` environment, which only `main` can deploy to.
It needs Contents and Pull requests write.
repoutils' workflows don't pin just themselves (its composite actions do), but a downstream's token also needs Workflows write if its workflows pin just.
After merging a bump, upgrade your local just (`brew upgrade just`), as the justfile refuses an older one.

## Merging Dependabot pull requests

`dependabot-merge.yml`, run by hand from `main`, merges the open Dependabot PRs one at a time with `repoutils dependabot-merge`.
Its one job runs the `dependabot-merge` action, which checks out nothing and runs the action's own repoutils.
It uses the `DEPENDABOT_MERGE_TOKEN` secret, which lives in the `dependabot-merge` environment, which only `main` can deploy to.
That token needs Contents, Pull requests and Workflows write, as most Dependabot PRs change workflows, and Actions write, to re-run failed jobs, run PR Fixes on a conflicting PR and find its own run.
A merge with the `GITHUB_TOKEN` would start no CI or release on `main`.
On the default branch, `dependabot-merge` leaves out these GitHub Actions runs:

- runs whose event is `workflow_dispatch`, `schedule`, `repository_dispatch` or `workflow_run`.
- Dependabot's own runs, whose workflow path starts with `dynamic/dependabot/`.
- the jobs of its own run.
