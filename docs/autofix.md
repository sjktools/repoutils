# Running PR Fixes with a command

In this repository, a `/autofix` comment on a pull request, from a commenter whose author association is `OWNER` or `MEMBER`, starts the PR Fixes workflow (`fix.yml`) on the branch of the pull request.
That workflow runs `just fix` with no secrets, and uploads its commits as an artifact.
The PR Fixes Push workflow (`fix-push.yml`) on the default branch then checks those commits and pushes them to the branch.

`repoutils autofix <pull request>` does the same from the command line.
Use it when a caller or script starts the workflow directly and waits for the result.

- The command starts `fix.yml` on the branch of the pull request, with the head commit and the number of the pull request as inputs.
  It refuses a pull request that is closed, comes from a fork, or comes from the default branch.
- When that run finishes, the command finds the `fix-push.yml` run for it by the run name `PR Fixes Push for run <run ID>`.
  It does this even if the run failed, because the `report` job of `fix-push.yml` comments on the pull request about a failed run too.
  GitHub starts that run itself, because `fix-push.yml` has a `workflow_run` trigger.
- GitHub starts no `workflow_run` workflow for a run that a `GITHUB_TOKEN` starts.
  For such a run, or when no `fix-push.yml` run appears within two minutes, the command starts `fix-push.yml` on the default branch with the run ID as input.
- The command waits for the `fix-push.yml` run, and then reads the head commit of the pull request.
  If the head commit changed, the command prints the new head commit on standard output.
  Run `git pull` to get the fixes.

The command does not push, so its token needs only the Actions `write` and Pull requests `read` permissions.
`--workflow` and `--push-workflow` name other workflow files, which must work as these two do.
The command fails if either run fails, or if the fixes are not pushed within `--timeout` minutes (default `45`).

Two options are for a workflow that runs the command for a `/autofix` comment:

- `--comment-id <ID>` reacts to the comment with a rocket once the fix run starts.
  The token then needs the Pull requests `write` permission.
  If the reaction fails, the command only warns.
- `--report <file>` writes the Markdown for a comment on the pull request when the command fails, unless the `report` job of the `fix-push.yml` run succeeded.
  The comment says how far the command got, and links to the run of the workflow, which the command reads from `$GITHUB_SERVER_URL`, `$GITHUB_REPOSITORY` and `$GITHUB_RUN_ID`.
  If GitHub refused to start a run, the comment gives the reason from GitHub.

GitHub does not start a workflow whose `uses:` are not all in `.github/workflows/actions.lock`.
So a branch that changes the `uses:` of `fix.yml`, for example to move to a new release of the actions of repoutils, can stop `fix.yml` from starting.
The command and the comment of `--report` recognise this error, and say how to fix it: run `gh actions-lock` on the branch where `gh` is logged in to GitHub, then commit and push `actions.lock`.
A composite action that `fix.yml` uses can also reference an action missing from `actions.lock`.
GitHub then starts `fix.yml`, and its job fails at `Set up job` with `lockfile missing pin`.
The command also says how to fix it: run `repoutils actions-lock` on the branch, then commit and push `actions.lock`.
A plain `gh actions-lock` can't add a pin missing from an action's existing lock entry, but `repoutils actions-lock` relocks when it has to.

A `/autofix` comment updates `actions.lock` on the branch itself, because `autofix-comment.yml` runs from the default branch, with the `actions.lock` of the default branch.
Two more options are for this:

- `--relock <file>` makes the command exit `0` when GitHub refuses to start `fix.yml` for an incomplete `actions.lock`, or when `fix.yml` fails at `Set up job` with `lockfile missing pin`.
  The command then appends `relock=true` and `head_sha=<head commit>` to the file, such as `$GITHUB_OUTPUT`, for a later job that updates `actions.lock`.
- `--relocked <run ID>` is for a job after that later job, in the same run.
  The command starts `fix-push.yml` with that run ID, which pushes the commit of the `relock` job of the run, and then starts `fix.yml` on the new head commit.
  If the `relock` job failed or changed nothing, the command starts `fix.yml` without a push.
  If `fix.yml` is refused or fails again, the comment says so, and nothing updates `actions.lock` a second time.

In `autofix-comment.yml`, the `dispatch` job runs the command with `--relock`.
When GitHub refuses to start `fix.yml` for an incomplete `actions.lock`, or `fix.yml` fails at `Set up job` with `lockfile missing pin`, the `relock` job runs the `autofix-relock` composite action:

- The action checks out the head commit of the pull request, and runs `repoutils actions-lock` with the read-only `GITHUB_TOKEN` of the job.
- If `actions.lock` changed, it commits the file, and uploads the commit as a Git bundle in the `fixes-<head commit>` artifact.
  If the file did not change, it uploads nothing.
- The job has no secrets and only the Contents `read` permission, and runs no code from the branch.
  `gh actions-lock` only reads the workflow files, and reads the actions that they use through the API.
  A private action in another repository may need more access than that token has, and the relock then fails.

The `retry` job then runs the command with `--relocked`.
`fix-push.yml` pushes that commit only if it is one commit on the head commit of the pull request, and changes only `actions.lock`.
The `actions.lock` change shows in the diff of the pull request, and the push triggers CI, as a push of fixes does.

In GitHub Actions, the command prints its errors and warnings as annotations.

The `autofix-start` composite action is the job of `autofix-comment.yml`.
It does nothing unless the first non-blank line of the comment is `/autofix`, ignoring whitespace.
Only blank lines, or a `---` line and an optional footer, may follow.
It runs `repoutils autofix` with `--comment-id` and `--report`, and posts the report with `repoutils post-comment`, with the marker of the comment that the `report` job of `fix-push.yml` posts.
With its `relock` input set to `true`, it also passes `--relock`, and with its `relocked-run` input, it passes `--relocked` instead.
The `post-comment` composite action runs `repoutils post-comment`, and is the last step of that `report` job.
Each report, of a success or a failure, is a new comment below the `/autofix` comment, because GitHub notifies the subscribers of the pull request about a new comment but not about an edit.
The report hides the earlier reports as outdated.

The two workflows run five subcommands through the `autofix-check`, `autofix-merge`, `autofix-bundle`, `autofix-resolve` and `autofix-report` composite actions, each from its own commit with the `python3` of the runner:

- `repoutils autofix check-branch` is the first step of `fix.yml`.
  It fails unless the run is on a branch other than the default branch, at `--head-sha` if given.
  It then finds the pull request, with `--pr-number` if given, and prints its base branch as `base_branch`.
- `repoutils autofix merge <base ref>` merges the base branch in `fix.yml` (after `uv` is installed) and needs no GitHub token.
  When every conflicted path is an allowed path (`pyproject.toml`, `uv.lock` and `.github/workflows/actions.lock`, or only those of the three that you pass with `--allow-conflict-path`), it resolves the conflict instead of failing.
  It resolves `pyproject.toml` first, so that `uv lock` uses the merged `pyproject.toml`.
  The `push-bundle` step of `fix-push.yml` sets `allow-autofix-conflicts`, which allows conflicts in the same paths, so the workflow does not list them.
  For `pyproject.toml`, it applies the line edits of both branches, and allows edits on adjacent lines, which Git reports as a conflict.
  Different edits that change the same line conflict.
  When both branches insert lines at the same point, it tries both orders.
  It accepts the result only if the result parses to the same value as a merge of the three parsed files, key by key.
  That merge takes a change that only one branch made, and fails on a key that both branches changed to different values, or that one branch deleted and the other changed.
  It merges an array of dependencies (PEP 508 strings) with distinct package names by package name, so the order of the array doesn't matter, and two branches can add or change different packages.
  The dependency arrays are `build-system.requires`, `project.dependencies`, each array in `project.optional-dependencies` and `dependency-groups`, and the dependency arrays in `tool.uv`.
  The result keeps the comments and formatting of the file, because repoutils doesn't write TOML.
  For `.github/workflows/actions.lock`, it takes the copy from the base branch so `just fix` can regenerate it for the merged workflows.
  For `uv.lock`, it starts from the copy of the base branch and runs `uv lock` with `--upgrade-package` only for packages that the pull request branch changed relative to the merge base.
  It aborts the merge and fails in these cases:
  - Any other path conflicts.
  - It can't merge a `pyproject.toml` conflict.
  - A conflict is a modify/delete or mode conflict.
  - Both branches changed a package to different versions in `uv.lock`.
  - `uv lock` fails, or does not keep a package at the versions that a branch changed it to.
- `repoutils autofix bundle <bundle> --start <commit>` is the last step of `fix.yml`, through the `autofix-bundle` action.
  It stages every tracked file that changed, or only each `--path` that you pass, and commits it with `--message` if anything is staged.
  If the head then differs from `--start`, it writes the commits from `--start` to the head to the bundle, and prints `head`.
  So the bundle holds the merge of the base branch even when `just fix` changed nothing.
  It fails, and writes no bundle, if the head does not descend from `--start`.
  The action uploads the bundle as the artifact `fixes`, and uploads nothing when the head is still `--start`.
  The `autofix-relock` and `dependabot-fix` actions run the same subcommand.
- `repoutils autofix resolve --run-id <run ID>` is the `resolve` job of `fix-push.yml`.
  It fails unless the run is a finished `workflow_dispatch` run of `fix.yml` on a branch of the repository other than the default branch, or a relock run.
  It finds the pull request, even if the run failed, so that the `report` job can comment on it.
  If the run succeeded, it fails if the branch moved on from the commit where the run started, unless another `fix-push.yml` run for the same fix run already pushed the fixes.
  It prints `kind` (`fix` or `relock`), `run_id`, `pr_number`, `branch`, `start_sha`, `conclusion`, `url`, `number`, `head_sha` and `base`.
  If the run succeeded, it also prints `fixes`, `already_pushed` and `artifact`, the name of the artifact with the bundle to push.
- A relock run is an `issue_comment` run of `autofix-comment.yml` (`--relock-workflow`) on the default branch, with the run name `Comment on #<pull request>`.
  Its `relock` job must have finished, though the run itself has not.
  Its `conclusion` and `url` are those of the `relock` job.
  Its `start_sha` is the commit in the name of its `fixes-<commit>` artifact, because the head commit of the run is on the default branch.
  Without that artifact, it is the head commit of the pull request.
- `repoutils autofix report` is the `report` job of `fix-push.yml`, through the `autofix-report` action.
  It takes the outputs of the `resolve` job and the results of the `resolve` and `push` jobs, and prints the comment for the pull request.
  The comment says whether the fixes were pushed, whether there was nothing to fix, or whether the fix run failed.
  It fails if `--number` is empty, as the `resolve` job then could not tell which pull request to report to.

`autofix check-branch` and `autofix resolve` print their outputs as `name=value` lines, for `$GITHUB_OUTPUT`.
Both find the pull request in the same way.
With a pull request number, the pull request must be open, and come from the branch in the same repository.
Without a number, the branch must have exactly one open pull request from the same repository, counted over every page of results.

A project that uses these actions must keep these names:

- The workflow files are `fix.yml` and `fix-push.yml`, and their workflow names are `PR Fixes` and `PR Fixes Push`.
- The run name of `fix.yml` is `PR Fixes #<number>`, or `PR Fixes` without a number.
- The run name of `fix-push.yml` is `PR Fixes Push for run <fix run ID>`, its job that pushes the fixes is `push`, and its job that comments on the pull request is `report`.
- The artifact that holds the bundle is `fixes`.
- The workflow file of the relock run is `autofix-comment.yml`, its run name is `Comment on #<number>`, its job that relocks `actions.lock` is `relock`, and the artifact of that job is `fixes-<commit>`.

## Pushing a Git bundle

A job that runs the code of a branch must not hold a token that can push.
So the job commits its changes, and uploads them as a Git bundle artifact.
A separate push job, which runs no code from the branch, checks the bundle and pushes it.
The `push-bundle` composite action does this push job's work:

```yaml
  push:
    needs: fix
    runs-on: ubuntu-latest
    permissions:
      contents: read
    steps:
      - uses: actions/checkout@v7.0.1
        with:
          ref: ${{ github.event.pull_request.head.sha }}
          persist-credentials: false
      - uses: sjktools/repoutils/.github/actions/push-bundle@v<version>
        with:
          token: ${{ secrets.PUSH_TOKEN }}
          artifact: fix
          branch: ${{ github.head_ref }}
          start: ${{ github.event.pull_request.head.sha }}
          single-commit: "true"
          allow-paths: |
            pyproject.toml
            uv.lock
```

The action downloads the artifact, and runs `repoutils push-bundle` from its own commit with the `python3` of the runner.
With `run-id`, it downloads the artifact from that workflow run, and the job needs the Actions `read` permission.
Check out the start commit first, without persisted credentials.
If the bundle contains a merge, check out the full history (`fetch-depth: 0`).

The command fails, and pushes nothing, unless all of these are true:

- The head of the bundle adds commits to `--start`.
- With `--expected-head`, the head is that commit.
- With `--single-commit`, the head is one commit on `--start`.
- With `--clean-merge-of <base>`, the head is at most one merge of a commit on the base (or a fast-forward to one), and then at most one other commit.
  The merge must be exactly the merge that Git makes, unless you pass `--allow-conflict-path <path>` (or `allow-conflict-paths` on the `push-bundle` action).
  `--allow-autofix-conflicts` (or `allow-autofix-conflicts: true` on the action) allows each path that `repoutils autofix merge` resolves by default.
  With either option, a conflicted merge is accepted only when every conflicted path is an exact match for an allowed path and the merge commit differs from Git's merge result only in the paths that conflicted.
- No changed path is under a `--deny-path` unless it is also under an `--allow-path`.
  With `--allow-path` and no `--deny-path`, every path outside the `--allow-path` paths is denied.
  With `--clean-merge-of`, these rules apply only to the commit after the merge.

The command reads the token from `$GITHUB_TOKEN`, and gives it to Git in an HTTP header from the environment, not in an argument.
It pushes with `--force-with-lease` on `--start`, so the push fails if the branch moved.
It runs no Git hooks.
Push with a token other than a `GITHUB_TOKEN` if the push must start workflow runs.
A workflow that a branch can change, such as a `pull_request` workflow, can expose the token to anyone who can push to the branch.
For a token that can push to other branches, put the push job in a workflow that runs from the default branch, and keep the token in an environment that only the default branch can deploy to, as the PR Fixes Push workflow does.
The token needs the Contents `write` permission, and also the Workflows `write` permission if the bundle changes a file in `.github/workflows`, such as `actions.lock`.
