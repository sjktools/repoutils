# Pull request comments

## Posting from a trusted checkout

A workflow job that posts to a pull request holds a token that can write.
Do not run code from the pull request in that job, because that code can use the token.
That code includes the `justfile`, the scripts and any `repoutils` source that the pull request changes.
Instead, check out the base commit of the pull request (`github.event.pull_request.base.sha`), and run `repoutils` from that checkout.

- `post-patch-coverage` and `post-coverage-status` read the coverage reports, and the `pyproject.toml` settings of the base checkout (see [Coverage actions](#coverage-actions)).
  A change to `[tool.repoutils.coverage]` in a pull request therefore reaches what these commands post only after the pull request merges.
  Make the reports in a job without write permission, and pass them to the posting job as artifacts.
- `long-files` and `added-strings` read the files of the pull request.
  Check out the head of the pull request into a subdirectory, and pass that subdirectory with `--directory`.
  The command then reads that checkout only as data, and runs no code from it.
  The [long files and added strings actions](#long-files-and-added-strings-actions) do both.

On a `pull_request` run, the workflow file itself still comes from the pull request.
These steps therefore do not protect against a pull request that changes the workflow.
The `ci.yml` workflow in this repository shows these jobs.
That workflow runs the actions of `repoutils` with `$/`, which on a pull request names the commit of the pull request, like the workflow file itself.
A pull request to `repoutils` therefore runs its own `repoutils` source beside the token.
In another project, refer to each action at a release tag of `repoutils`, so that the posting jobs run no code from the pull request.

## Posting another job's report

A job that makes a report, such as one that runs the project's own analysis, needs no write permission, so it can run code from the pull request.
Upload the report as an artifact from that job, and post it from a second job that holds `pull-requests: write` and runs no code from the pull request.
The `post-comment` action does the posting job's work, and runs `repoutils post-comment` from the commit of the action with the `python3` of the runner, installing nothing.
Its inputs work like this:

- `artifact` names the artifact to download, and `body` names the Markdown file inside it.
  With `artifact` empty, `body` names a file that is already on the runner.
- `name` names the marker of the comment.
- `pr` defaults to the number of the pull request in the `pull_request` event.
- `commit` defaults to the head of that pull request, and the action posts nothing unless that commit is still the head just before it posts, so an older commit's slow run cannot overwrite a newer report.
  GitHub has no way to edit a comment only if the head is unchanged, so a push in the moment between that check and the post can still let the older report through.
  Set it to an empty string to post whatever the head.
- `post` has the same default as in `post-patch-coverage`, and with `false` the action checks its inputs and does nothing else.
- `update-only`, `hide-previous` and `keep-previous` pass the options of `repoutils post-comment` with the same names, and the action fails if more than one is `true`.

The posting job checks out the base commit of the pull request only for the `comment-prefix` setting in `pyproject.toml`, which the marker of the comment uses.
Queue that job for each pull request, so two runs cannot both find no earlier comment and both post one.
For example:

```yaml
  analyze:
    runs-on: ubuntu-latest
    permissions:
      contents: read
    timeout-minutes: 30
    steps:
      - uses: actions/checkout@...
        with:
          persist-credentials: false
      - run: ./analyze > report.md
      - uses: actions/upload-artifact@...
        with:
          name: analysis
          path: report.md

  post-analysis:
    needs: analyze
    if: ${{ !cancelled() && needs.analyze.result == 'success' && github.event_name == 'pull_request' }}
    runs-on: ubuntu-latest
    permissions:
      contents: read
      pull-requests: write
    concurrency:
      group: post-analysis-${{ github.event.pull_request.number }}
      cancel-in-progress: false
    timeout-minutes: 10
    steps:
      # The base commit's pyproject.toml, for its comment-prefix setting.
      - uses: actions/checkout@...
        with:
          persist-credentials: false
          ref: ${{ github.event.pull_request.base.sha }}
          sparse-checkout: pyproject.toml
          sparse-checkout-cone-mode: false
      - uses: sjktools/repoutils/.github/actions/post-comment@v...
        with:
          artifact: analysis
          body: report.md
          name: analysis
```

## Added strings

`repoutils added-strings` searches the lines added in the working tree since the merge base of `--base` and `HEAD`.
It lists every added line that matches any configured pattern in `strings`.
Each entry in `strings` specifies either `string` (a literal substring) or `regex` (a Python regular expression).
The default `message` asks the author to verify that the matched text is necessary.
Unlike a literal substring, a regular expression can match code syntax without matching documentation or test strings that mention that syntax.
For example, `^\s*if TYPE_CHECKING\b` matches only the `if TYPE_CHECKING` statement, and `repoutils` uses a regular expression in its own `pyproject.toml` for `# noqa`, `# type: ignore` and `# pragma: no cover` comments.
For a `regex` entry, `name` sets the label shown in the report instead of the raw regular expression.

The `include` and `exclude` settings take glob patterns for file paths, where `*` matches across `/`.
The patterns in `[tool.repoutils.added-strings]` apply to all entries, and the patterns on a single entry narrow the search for that entry.
Exclude `pyproject.toml` and documentation files because those files often mention the configured strings.

The report is for information only, so the command exits with code `0` even when it finds matches.
The command exits non-zero when it cannot run the check, such as on an invalid setting, failed `git` command or failed GitHub request.
When you pass `--post <PR>`, the command posts a pull request comment only when the pull request adds a matching string.
If a later push removes all matches, the command updates the previous comment to state that none remain.

## Coverage status

`repoutils post-coverage-status <sha>` posts two commit statuses (`coverage/project` and `coverage/patch`) on the specified commit.
The command reads the project coverage from `coverage.xml` for the whole project.
It reads the patch coverage from the `diff-cover` JSON report (`--patch-report`) for the lines changed in the pull request or commit.

Run this command in CI on every default-branch commit and on the head commit of every pull request.
The default branch statuses then record the coverage history of the project.
Skip this step on pull requests from forks and Dependabot, because their tokens lack write permission.
Pass `--base` with the pull request base or parent commit to include the coverage change in the project status.
If the base commit has no `coverage/project` status, the status omits the coverage change.

Both statuses always use the `success` state because they record coverage without failing the commit.
Their description strings use a fixed format so that other tools can parse them:

```text
96.52% (2114/2172 lines, 610/650 branches), +0.12 points from 1a2b3c4
92.30% (12/13 lines)
```

The project coverage number is the total from `coverage.py`, which combines covered lines and covered branches.
The command truncates this number to two decimal places instead of rounding it, so `100.00%` appears only when coverage is complete.
The branch count appears only when `coverage.xml` includes branch coverage.
The change is the difference between the two displayed percentages.
The patch coverage number counts lines in the same way as `diff-cover`, and shows `no changed lines to cover` when the diff has no executable lines.

A token with permission to post commit statuses can post a status with any context name, including the name of a required check.
Therefore, run this command in a separate job that installs no other packages and receives the coverage reports as artifacts.
That job requires the `statuses: write` permission, which GitHub does not grant to pull requests from forks or from Dependabot.
Pass `--dry-run` to print the statuses without posting them to GitHub.

## Patch coverage comment

`repoutils post-patch-coverage <PR>` posts the Markdown report from `diff-cover` to the pull request, and updates that existing comment on subsequent runs.
When you pass `--coverage-report coverage.xml`, the comment also shows the project coverage.
When you also pass `--base <sha>`, the comment shows the `coverage/project` status of that base commit and the change from it.
The command never compares against an older commit, because an older commit would include changes from other merged pull requests.
When the base commit has no coverage status, the comment notes that fact and shows only the coverage of the pull request.

The comment includes a warning and prints a `::warning::` workflow command in two cases:

- Project coverage dropped from the base commit by more than `warn-project-drop` percentage points (default 2).
- Patch coverage is more than `warn-patch-below` points (default 1) below the base project coverage, or the pull request project coverage when the base has no status.

These conditions only produce warnings, so low coverage never causes the command to fail.
The command exits non-zero only when it cannot produce or post the report, such as on a bad file, bad setting or failed request.
Pass `--output <file>` to append the comment text to a file (such as `$GITHUB_STEP_SUMMARY`) instead of posting it.
Use `--output` on pull requests from forks and Dependabot, where the workflow token cannot post pull request comments.

The CI workflow on the base commit can still be in progress when the pull request finishes its coverage run.
Run `repoutils wait-for-base-coverage <owner/repo> <base>` before `post-patch-coverage`.
This command polls the `coverage/project` commit status on the base commit and exits as soon as that status exists.
While the status is absent, the command checks the `post-coverage-status` check run (`--check-name`) on that commit, exiting when that check run finishes.
The command also stops after 10 minutes (`--timeout`).
A failed request counts as an absent status, and the command tries again at the next poll.
If the check run finishes or the wait times out without a status, the command prints a warning and exits with code `0`.
A broken base commit therefore does not fail the checks on the pull request.
This command requires the `checks: read` and `statuses: read` permissions.

## Coverage actions

Two composite actions post the coverage of a CI run, and `repoutils check-workflows` requires `ci.yml` to use both:

- `post-patch-coverage` runs `repoutils post-patch-coverage` to post the patch coverage comment.
- `post-coverage-status` runs `repoutils post-coverage-status` to post the `coverage/project` and `coverage/patch` commit statuses.

Each action runs `repoutils` from the commit of the action with the `python3` of the runner, and installs nothing.
Each action reads the reports from artifacts that a job without write permission uploads:

- The `patch-coverage` artifact holds the Markdown report of `diff-cover` as `patch-coverage.md`.
- The `coverage-status` artifact holds `coverage.xml`, and the JSON report of `diff-cover` as `patch-coverage.json`.

The `patch-artifact` and `coverage-artifact` inputs of `post-patch-coverage`, and the `artifact` input of `post-coverage-status`, change the names of the artifacts.
By default, the actions read the pull request number and its head and base commits from the `pull_request` event.
Each action posts only when its `post` input is `true`, and does nothing when it is `false`.
By default, `post` is `true` in these cases:

- In `post-patch-coverage`, on a `pull_request` run for a pull request from the same repository.
- In `post-coverage-status`, on a run for any other event, and on a `pull_request` run for a pull request from the same repository.

In both actions, `post` is also `false` by default when the author of the pull request, `github.actor` or `github.triggering_actor` is `dependabot[bot]`.
On a run for a fork, or a run that Dependabot started, `GITHUB_TOKEN` is read-only.
The default skips the other runs that involve Dependabot as well, so that one rule covers all of them.
The `if` of a posting job can still skip the job on those runs, to save starting a runner, but a different `if` does not change whether the action posts.
On a push, `post-coverage-status` posts on the pushed commit, and compares it with the first parent of that commit.
Before either action, check out the base commit of the pull request, or the pushed commit on a push.
The commands read `[tool.repoutils.coverage]` from the `pyproject.toml` of that checkout.
The `ci.yml` workflow in this repository shows the coverage job and both posting jobs.
In a project other than `repoutils`, the posting jobs look like this example:

```yaml
  post-patch-coverage:
    needs: coverage
    if: ${{ !cancelled() && needs.coverage.outputs.patch-report == 'success' && github.event_name == 'pull_request' && github.event.pull_request.head.repo.full_name == github.repository && github.actor != 'dependabot[bot]' }}
    runs-on: ubuntu-latest
    permissions:
      contents: read
      pull-requests: write
      statuses: read
    concurrency:
      group: post-patch-coverage-${{ github.event.pull_request.number }}
      cancel-in-progress: false
    timeout-minutes: 10
    steps:
      - uses: actions/checkout@...
        with:
          persist-credentials: false
          ref: ${{ github.event.pull_request.base.sha }}
      - uses: sjktools/repoutils/.github/actions/post-patch-coverage@v...

  post-coverage-status:
    needs: coverage
    if: ${{ !cancelled() && needs.coverage.outputs.coverage-report == 'success' && (github.event_name == 'push' || (github.event.pull_request.head.repo.full_name == github.repository && github.actor != 'dependabot[bot]')) }}
    runs-on: ubuntu-latest
    permissions:
      contents: read
      statuses: write
    timeout-minutes: 10
    steps:
      - uses: actions/checkout@...
        with:
          persist-credentials: false
          ref: ${{ github.event.pull_request.base.sha || github.sha }}
      - uses: sjktools/repoutils/.github/actions/post-coverage-status@v...
```

The `coverage-report` action uploads both artifacts, and `repoutils check-workflows` requires `ci.yml` to use it as well.
Run it in the coverage job after the tests write `coverage.xml`, with the project synced, as the action runs `just diff-cover` with the `diff-cover` of the project.
The action does these steps:

- It runs `just diff-cover` to write `patch-coverage.md` and `patch-coverage.json`, comparing with the base branch of the pull request, or on a push with the first parent of the commit.
  A root commit, such as the first push of a new repository, has no parent, so its patch is empty.
- It uploads the `coverage-status` artifact, and on a `pull_request` run the `patch-coverage` artifact.
- On a pull request, it runs `repoutils wait-for-base-coverage` for the base commit, for up to `wait-timeout` seconds (default 600).
- It runs `repoutils post-patch-coverage --output` to write the patch coverage comment to the job summary, so the job summary has the comment on a pull request from a fork or from Dependabot as well.
  The `summary` input set to `false` skips this step.

The action runs `repoutils` from its own commit with the `python3` of the runner.
Its `coverage-artifact` and `patch-artifact` inputs change the names of the artifacts, which must differ.
Its `coverage-report` and `patch-report` outputs give the outcomes of the two uploads, which the `if` of each posting job reads from the outputs of the coverage job.
The coverage job looks like this example:

```yaml
  coverage:
    runs-on: ubuntu-latest
    permissions:
      contents: read
      checks: read
      statuses: read
    timeout-minutes: 45
    outputs:
      patch-report: ${{ steps.report.outputs.patch-report }}
      coverage-report: ${{ steps.report.outputs.coverage-report }}
    steps:
      - uses: actions/checkout@...
        with:
          persist-credentials: false
          fetch-depth: 0
      - uses: sjktools/repoutils/.github/actions/setup-uv-just@v...
        with:
          sync: "true"
      - run: just coverage
      - id: report
        uses: sjktools/repoutils/.github/actions/coverage-report@v...
      - if: always()
        uses: actions/upload-artifact@...
        with:
          name: step-summaries-${{ github.job }}
          path: ${{ runner.temp }}/step-summaries/
          if-no-files-found: ignore
```

## Long files and added strings actions

Two composite actions report on the files of a pull request, and `repoutils check-workflows` requires `ci.yml` to use both:

- `long-files` runs `repoutils long-files` to list the files over the line limit.
- `added-strings` runs `repoutils added-strings` to list the added lines that match the configured strings.

Each action runs `repoutils` from the commit of the action with the `python3` of the runner, and installs nothing.
Each action checks out the head of the pull request into `head/` with its full history, and passes that directory with `--directory`.
The command reads the files, the Git history and the `pyproject.toml` settings of that checkout, and runs no code from it.
The job therefore needs no other checkout.
The `path` input changes the directory.

Each action writes its list to the job summary, and copies the summary to `$RUNNER_TEMP/step-summaries/` as `long-files.md` or `added-strings.md`.
When the `post` input is `true`, each action also posts the list to the pull request, or edits the comment that an earlier run posted.
The action posts nothing in these cases:

- The commit is no longer the head of the pull request.
- The list is empty, and the pull request has no earlier comment.

By default, `post` is `true` only on a `pull_request` run for a pull request from the same repository.
It is also `false` by default when the author of the pull request, `github.actor` (the user whose event started the run) or `github.triggering_actor` (the user that started or re-ran the run) is `dependabot[bot]`.
The reasons are the same as for the coverage actions.
By default, the actions read the pull request number, its head commit and its base branch from the `pull_request` event.
On a push, `long-files` reports on the pushed commit, and compares no files with a base branch.
`added-strings` needs a pull request, or the `commit` and `base` inputs.
The `ci.yml` workflow in this repository shows both jobs.
In a project other than `repoutils`, the jobs look like this example:

```yaml
  long-files:
    runs-on: ubuntu-latest
    permissions:
      contents: read
      pull-requests: write
    concurrency:
      group: long-files-${{ github.event.pull_request.number || github.run_id }}
      cancel-in-progress: false
    timeout-minutes: 10
    steps:
      - uses: sjktools/repoutils/.github/actions/long-files@v...
      - name: Upload the step summaries
        if: always()
        uses: actions/upload-artifact@...
        with:
          name: step-summaries-${{ github.job }}
          path: ${{ runner.temp }}/step-summaries/
          if-no-files-found: ignore

  added-strings:
    if: github.event_name == 'pull_request'
    runs-on: ubuntu-latest
    permissions:
      contents: read
      pull-requests: write
    concurrency:
      group: added-strings-${{ github.event.pull_request.number }}
      cancel-in-progress: false
    timeout-minutes: 10
    steps:
      - uses: sjktools/repoutils/.github/actions/added-strings@v...
      - name: Upload the step summaries
        if: always()
        uses: actions/upload-artifact@...
        with:
          name: step-summaries-${{ github.job }}
          path: ${{ runner.temp }}/step-summaries/
          if-no-files-found: ignore
```

## Screenshots

`repoutils post-screenshots <PR>` uploads the PNG files in the screenshots directory and posts them to the pull request in one comment.
Later runs edit that comment instead of posting another.
The directory is `dir` in `[tool.repoutils.screenshots]` (default `screenshots`), and `--dir` overrides it.
GitHub accepts attachment uploads only from a user token, so the command uploads with `$SCREENSHOTS_TOKEN`.
It posts the comment with `$GITHUB_TOKEN`.
Each token defaults to the output of `gh auth token`.
With `--commit`, the command posts nothing unless that commit is still the head of the pull request.
An older commit's slow run then cannot overwrite newer screenshots.

A project that posts screenshots lists `screenshots` in the `features` setting of `[tool.repoutils]`.
With that feature, `repoutils check-justfile` requires the `screenshots`, `screenshots-dir-check` and `screenshots-post` recipes, and `check` must depend on `screenshots-dir-check`.
The standard text of the `screenshots` recipe is a placeholder that fails, so replace its body with the commands that take the project's screenshots into the screenshots directory, before the job below runs it.
`repoutils check-workflows` requires `ci.yml` to have the `screenshots` and `post-screenshots` jobs, and to use the `take-screenshots` and `post-screenshots` actions.

Take the screenshots in a job without write permission, with the `take-screenshots` action.
After the job checks out the commit, the action does the rest:

1. It installs uv and just, at the versions of its `uv-version` and `just-version` inputs.
2. It installs Chromium with `uv run --group screenshots playwright install chromium`, so the `screenshots` dependency group must hold Playwright.
3. It runs `just screenshots`.
4. It uploads the PNG files in the screenshots directory as the `screenshots` artifact, even if a screenshot test failed.

The action gives `just screenshots` the commit that the screenshots are of in `SCREENSHOTS_COMMIT_ID`.
On a `pull_request` event, `github.sha` is a merge commit, so the action gives the head of the pull request instead.
On other events, it gives `github.sha`.
The project's `screenshots` recipe passes `SCREENSHOTS_COMMIT_ID` on to whatever the app reads.
The action's `dir` input must match the screenshots directory if `[tool.repoutils.screenshots]` sets `dir`.

A second job posts that artifact with the `post-screenshots` action, which runs `repoutils` from the action's own commit and installs nothing.
By default, it reads the pull request number and head commit from the `pull_request` event.
The action posts only when its `post` input is `true`, with the same default as in `post-patch-coverage`.
When `post` is `true`, the action fails if its `screenshots-token` input is empty.
Queue the posting job for each pull request, so two runs cannot both post a new comment.
The `if` of the job below skips it on runs for forks and runs that Dependabot started, which get none of the repository's Actions secrets, to save starting a runner.
For example:

```yaml
  screenshots:
    runs-on: ubuntu-latest
    permissions:
      contents: read
    timeout-minutes: 30
    steps:
      - uses: actions/checkout@...
        with:
          persist-credentials: false
      - uses: sjktools/repoutils/.github/actions/take-screenshots@v...
        with:
          uv-version: "..."
          just-version: "..."

  post-screenshots:
    needs: screenshots
    if: ${{ !cancelled() && needs.screenshots.result == 'success' && github.event_name == 'pull_request' && github.event.pull_request.head.repo.full_name == github.repository && github.actor != 'dependabot[bot]' }}
    runs-on: ubuntu-latest
    permissions:
      contents: read
      pull-requests: write
    concurrency:
      group: post-screenshots-${{ github.event.pull_request.number }}
      cancel-in-progress: false
    timeout-minutes: 10
    steps:
      # The base commit's pyproject.toml, for its comment-prefix setting.
      - uses: actions/checkout@...
        with:
          persist-credentials: false
          ref: ${{ github.event.pull_request.base.sha }}
          sparse-checkout: pyproject.toml
          sparse-checkout-cone-mode: false
      - uses: sjktools/repoutils/.github/actions/post-screenshots@v...
        with:
          screenshots-token: ${{ secrets.SCREENSHOTS_TOKEN }}
```

`SCREENSHOTS_TOKEN` can be a fine-grained personal access token for the repository with only the `Pull requests` permission, set to `read and write`.
List it in `[tool.repoutils.secrets]`, as `repoutils secrets check-workflows` requires.
