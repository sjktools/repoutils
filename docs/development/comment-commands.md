# Comment commands

This page describes the `/testpypi` and `/autofix` comments and the workflows behind them, for contributors and coding agents.
[Running PR Fixes with a command](../autofix.md) describes the same workflows for projects that use them.

Two comments act on an open PR from this repository, when the comment is the command.
Whitespace aside, the command may be followed only by a `---` line and a footer.
The commenter's author association must be `OWNER` or `MEMBER`, so outside collaborators and contributors can't use them.
## /testpypi

`/testpypi` publishes a dev build of the PR's branch to TestPyPI only.
`testpypi-comment.yml` starts the Publish run with the `testpypi-dispatch` action, which runs `repoutils testpypi`.
A caller that wants to start the workflow directly can run `repoutils testpypi` itself.
## /autofix

`/autofix` runs `just fix` on the PR's branch and pushes the result (with the `AUTOFIX_TOKEN` secret).
It dispatches `fix.yml` on the PR's branch, which runs `just fix` with no secrets and uploads its commits as a Git bundle.
Then `fix-push.yml` checks that the bundle only adds commits to the branch, and pushes them.
`fix-push.yml` always runs from `main`.
The bundle may hold only a merge of the PR's base and one commit that changes nothing in `.github/workflows` but `actions.lock`.
That merge must be clean, or conflict only in `pyproject.toml`, `uv.lock` and `.github/workflows/actions.lock` and differ from Git's merge only in the conflicted paths.
`autofix-comment.yml` runs the `autofix-start` action, which runs `repoutils autofix`.
That waits for the fix run and dispatches `fix-push.yml` itself, as a run dispatched with a `GITHUB_TOKEN` starts no `workflow_run` workflow.
A `workflow_run` trigger covers a fix run that a person starts by hand.
`repoutils autofix` passes the PR's number to `fix.yml`, which puts it in the run's name.
`fix-push.yml` reads the number from there, as GitHub's API gives a run's name but not its inputs.
A fix run started by hand without a number needs the branch to have exactly one open PR in this repository.
Each fix run gets one new comment on the PR saying how it went: whether it pushed fixes, found nothing to fix, failed or couldn't start.
The new comment hides the earlier ones, as GitHub notifies nobody of an edit.
If GitHub refuses to start a run, the comment gives GitHub's reason, and says how to fix an `actions.lock` that doesn't list every action `fix.yml` uses.
`fix-push.yml`'s `report` job writes it with the `autofix-report` action and posts it with the `post-comment` action, and `autofix-start` posts it only if that job didn't succeed.
`autofix-comment.yml` runs from `main` with `main`'s lock, so it relocks the branch itself in two cases.
One is when GitHub refuses to start `fix.yml` for an incomplete `actions.lock`.
The other is when `fix.yml` fails at `Set up job` on a missing lockfile pin.
Then:

- Its `relock` job runs the `autofix-relock` action, with no secrets and contents `read`, which uploads a bundle only if `actions.lock` changed.
- Its `retry` job runs the `autofix-start` action, which runs `repoutils autofix --relocked <run ID>`.
  That has `fix-push.yml` push the bundle, if there is one, then starts `fix.yml` again on the head the branch is then at.
- `fix-push.yml` tells that relock run by its workflow, event and run name (`Comment on #<PR>`), and pushes only one commit that changes only `actions.lock`.

The fix runs on the branch rather than on `main` because code in a run can write to the Actions cache of the run's branch.
On `main`, that would reach the jobs that publish, tag or bump a release.
Those jobs use no cache either, as a second line of defence.
`AUTOFIX_TOKEN` lives in the `autofix` environment, which only `main` can deploy to, as with `release`.
It needs Workflows write as well as Contents write, as a fix may change `actions.lock`.
So only `fix-push.yml`'s path rule keeps a bundle from changing the workflows themselves.
`fix.yml` checks its own run with the `autofix-check` action, merges the base with the `autofix-merge` action, and commits and uploads its fixes with the `autofix-bundle` action.
`fix-push.yml`'s `resolve` job checks the fix run with the `autofix-resolve` action.
`repoutils autofix <PR>` starts a fix run as the comment does, for a caller that wants to start the workflow directly and wait for the result.
It finds the push run that GitHub starts by `fix-push.yml`'s run name, which names the fix run.
So keep the command and the workflow in step.
`tests/test_autofix_workflows.py` checks that the run names of `fix.yml`, `fix-push.yml` and `autofix-comment.yml` are the ones that `autofix_runs.py` parses or builds, and that `fix.yml` and `fix-push.yml` declare the inputs that `autofix_start.py` starts them with.
If the fix run was started by `github-actions[bot]`, or no push run appears within two minutes, the command starts `fix-push.yml` on `main` itself.
`fix-push.yml` runs one at a time for each fix run.
So if GitHub's own push run also turns up late, the second run finds the fixes pushed and stops without a comment.
