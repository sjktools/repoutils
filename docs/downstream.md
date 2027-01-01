# Bumping downstream projects after a release

When one person maintains a package and the projects that depend on it, a release can open a pull request in each of those downstream projects at once.
The `.github/workflows/bump-downstream.yml` workflow in this repository shows how.
A downstream project needs no workflow of its own, but it must use `uv`.

- The `DOWNSTREAM_REPOS` Actions variable lists the downstream repositories as `owner/name`, separated by spaces.
  To add or remove a downstream project, change the variable.
- The workflow runs when the Publish workflow succeeds on a `v*` tag.
  It also runs by hand, with the version as input.
  A `release: published` trigger does not work if a `GITHUB_TOKEN` creates the release, because GitHub starts no workflow for an event that a `GITHUB_TOKEN` causes.
- The workflow has four jobs, and each job runs one composite action from this repository.
  The actions run `repoutils` from their own commit with the `python3` of the runner, and install nothing but `uv`, `just` and the `gh-actions-lock` extension of `gh`.
- The `plan` job runs the `downstream-plan` action, which runs `downstream plan`.
  The command gives the repositories as a job matrix, and works out the version from the event that started the run.
- The `bump` job runs the `downstream-bump` action once for each downstream project.
  It checks out the upstream project with its full history and tags (`fetch-depth: 0`), as the `push` job does, so that `downstream bump` can tell whether a release contains a commit.
  The action checks out the default branch of the downstream project, runs `downstream bump`, and uploads `uv.lock` and `actions.lock`, if the downstream project has them, as an artifact.
  Re-locking runs the build backends of the downstream project, so this job has only a read-only `GITHUB_TOKEN`.
  That token can check out only a public repository, so each downstream repository must be public.
- The `push` job runs the `downstream-push` action once for each downstream project, in an environment that only the default branch can deploy to.
  The action checks out the downstream project with a token from that environment, and runs `downstream bump --pr --lock-file <file> --actions-lock-file <file>`.
  The command copies `uv.lock` and `actions.lock` from the artifact as data, and checks `actions.lock` with `gh actions-lock --verify`.
  It also passes `--lock-commit <commit>`, the commit that the `bump` job checked out.
  The default branch of the downstream project may have changed after the `bump` job.
  Then the command does nothing if the branch already has the bump, or a pull request for the version is open.
  Otherwise it opens the pull request from that commit, behind the default branch, for a later run to rebuild.
  So a re-run of the workflow opens no second pull request, and fails no `push` job whose pull request is open or merged.
- The `finish` job runs the `downstream-finish` action once for each downstream project, in the same environment as the `push` job.
  The action runs `downstream finish`, which waits for the checks on the pull request, and re-runs failed jobs once.
  For a release, it leaves the pull request open for review, and the job fails if any check still fails.
  The command waits up to an hour for the checks, so the job has a 70-minute timeout.
  Later runs of the workflow wait for it, because they share the `bump-downstream` concurrency group.
  The group sets `queue: max`, so that every waiting run waits its turn.
  Without it, a newer waiting run would cancel an older one, even a run for a Publish run on another branch, whose jobs all skip.

The workflow also makes a test run when someone starts the Publish workflow by hand on `main` and the run succeeds.
That run publishes a dev version of `main` to TestPyPI.

- The test run bumps each downstream project to that dev version, with the same `plan`, `bump` and `push` jobs, and opens a draft test pull request.
  It moves the `uses:` of the actions of this repository to the commit that Publish ran on.
- The `finish` job then runs `downstream finish`, which closes the test pull request if all its checks pass.
  It leaves the test pull request open if any check still fails after a re-run.
- The test run succeeds only if it closes every test pull request.
- The workflow makes no test run for a Publish run on another branch.
  The test pull request comes from a branch of the downstream repository.
  The CI of the downstream project would therefore run the unreviewed code of that branch with the secrets of the downstream project.
- To make a test run again, run the workflow by hand with the dev version and the commit that its build came from.
  The workflow fails if that commit is not on `main`.

`downstream finish --repo <owner/name> --version <version>` runs in a checkout of the upstream project, as `downstream bump` does:

- It finds the open pull request for the version by its marker and its branch.
  For a dev version, it finds the test pull request, and fails if there is none.
  For a release, it exits with code `0` if there is none, because a downstream project that already has the release gets no pull request.
- It waits for the checks that the rulesets of the downstream repository require on the base branch to appear.
  GitHub adds a check some time after a pull request opens.
  It also waits for at least one check to appear.
- It then waits for every check run and commit status on the head commit of the pull request to finish.
  It reads the check runs from the status check rollup of GitHub's GraphQL API, as the pull request page and `gh pr checks` do.
  So it leaves out the check runs that GitHub does not count as checks of the pull request, such as that of Copilot code review.
  A check run passes if its conclusion is `success`, `neutral` or `skipped`, and a commit status passes if its state is `success`.
  It decides only when two reads in a row find the same finished checks, because a workflow can add its check after the checks of another workflow finish.
- A required check that names an app counts only as a check run from that app, because the API does not say which app posted a commit status.
- If all the checks pass on a test pull request, it comments on the pull request, closes it without merging it, and deletes its branch.
  It never closes the pull request of a release, which it leaves open for review.
- If only GitHub Actions jobs fail, it re-runs the failed jobs of their workflow runs, and waits for the checks again.
  It does this once, or `--retries` times (from `0` to `9`).
  A check can fail for a short-lived reason, such as a package index server that does not yet list the new version.
  It re-runs nothing if a commit status or a check run of another app fails, because the pull request cannot pass then.
  The re-runs count toward the same `--timeout`, so a re-run gets only the time that is left, and it re-runs nothing once no time is left.
- If any check still fails, it leaves the pull request open, lists the checks that failed, and exits with code `1`.
- If the pull request of a release closes or merges while the command waits, it stops waiting and exits with code `0`.
  If a test pull request closes, the command fails.
- It fails if the checks do not finish within `--timeout` seconds (default `3600`).
  It reads the checks every `--interval` seconds (default `30`).
- To close a test pull request, its token needs the Contents `write` and Pull requests `write` permissions on the downstream repository.
  To re-run failed jobs, it also needs the Actions `write` permission, and without it the command prints a warning and does not re-run them.
  It reads the checks and the rules with the same token.
  So the downstream repository must be public, or the token must also be able to read them.

`downstream bump` runs in a checkout of the upstream project, and changes the downstream checkout that `--directory` names:

- It takes the package name from `[project] name` in the `pyproject.toml` of the upstream project, unless you pass `--package`.
- It changes the `==` pins of the package in `[build-system] requires`, and the `>=` minimums in the dependencies, optional dependencies and dependency groups.
  It changes nothing else in `pyproject.toml`, except for a dev version, as described below.
- It then re-locks `uv.lock`, and upgrades only the package.
  It uses the `uv` version that `[tool.uv] required-version` of the downstream project names, or the `uv` on the `PATH` if the project names none.
  PyPI can be a minute or two late to list a release, so the command tries the re-lock again for about two minutes.
- Before it changes anything, it checks the provenance that PyPI has for each file of the release.
  Each file must name the upstream repository (`--upstream`, default `$GITHUB_REPOSITORY`) as its trusted publisher.
  The pull request skips any Dependabot cooldown of the downstream project, so this check replaces the delay of the cooldown.
- It moves each `uses:` that names the upstream repository, in `.github/workflows` and in local actions, to the tag `v<version>`.
  For example, it moves `uses: owner/name/.github/actions/downstream-bump@v0.3.0` to `@v0.4.0`.
  It changes nothing else in those files.
  It fails if a `uses:` of the upstream repository has a ref that is not a tag of the form `vX.Y.Z`, or has a newer tag.
  For a release, it also moves a `uses:` at a full commit hash, if the tag of the release contains that commit (see [Pins at a commit](#pins-at-a-commit)).
- If it moved a `uses:`, it then regenerates `.github/workflows/actions.lock` with `gh actions-lock`, which also locks the actions that the actions of the upstream use.
  It then checks the file with `gh actions-lock --verify`.
  If that check fails, it regenerates the file with `gh actions-lock --relock` and checks it again.
  A plain `gh actions-lock` cannot repair a lock entry that leaves out an action that an action of the upstream uses.
  It fails if the relocked file locks an action at another commit than `actions.lock` did before the regeneration, for an action whose ref the bump does not change.
  With `--actions-lock-file <file>`, it copies the file over `actions.lock` instead, and checks it with `gh actions-lock --verify`.
  It fails if the file locks an action at another commit than `actions.lock` does, for an action whose ref the bump does not change.
  Both need `gh` with the `gh-actions-lock` extension, and a token that can read the repositories of the actions.
- When bumping `repoutils` itself, it reads the justfile of the downstream project with `just --dump --dump-format json`, which evaluates no assignments or recipes.
  It then applies safe text-only edits to bring the justfile up to the new standard.
  It does this only when the justfile has a `check-justfile` recipe that `[tool.repoutils.justfile]` `omit` doesn't list, and leaves a justfile that is a symbolic link as it is.
  It needs `just` on the `PATH`, or the one that `--just` names, and prints each problem that it leaves in the justfile.
  It adds the standard `repoutils` variable before the first recipe if the justfile has no `repoutils` variable, adds missing standard recipes, adds missing standard dependencies to `check`, `fix`, `ci` and `patch-coverage`, and replaces an unmodified outdated standard recipe, while respecting `[tool.repoutils.justfile]` settings.
  An outdated recipe counts as unmodified only when its attributes and header are those of the standard recipe, and its body is one that an earlier standard recipe had, such as `uv run repoutils check-pins` for `{{ repoutils }} check-pins`.
  It leaves a hand-edited recipe or other unsafe change as it is.
  It lists both the applied changes and any remaining `check-justfile` problems in the body of the pull request.
- It does nothing if every pin and every `uses:` of the upstream repository is already at the version, and fails if any pin is newer.
- A dev version, such as `0.4.1.dev123`, is a test build on TestPyPI, and the command handles it as a release, with these differences:
  - It checks the provenance that TestPyPI has, not the provenance that PyPI has.
  - It adds to `pyproject.toml` an explicit `[[tool.uv.index]]` for TestPyPI, unless one is there, and a `[tool.uv.sources]` entry that takes the package from that index.
    The index must be explicit, because an index that is not explicit would let any package on TestPyPI replace the package from PyPI.
    `uv` applies the source to `[build-system] requires` too.
    A build that `pip` or `python -m build` runs does not see the source.
  - No tag exists for a dev version, so the command moves each `uses:` of the upstream repository to the commit that `--commit` names, the commit that the build came from.
    `--commit` is needed only if the downstream project uses the actions of the upstream repository.
  - A dev version `X.Y.Z.devN` is older than `X.Y.Z` and newer than any earlier version.
- The bump of a release removes a `[tool.uv.sources]` entry that takes the package from a commit, if the tag of the release contains that commit (see [Pins at a commit](#pins-at-a-commit)).
  It fails for any other source of the package.
- With `--pr`, it commits only `pyproject.toml`, `uv.lock`, the files with a `uses:` or Markdown reference that it moved, `actions.lock` and any updated justfile, to a new branch.
  For a release, the branch is `downstream/<package>-<version>`, and the body of the pull request starts with a hidden marker, `<!-- <comment-prefix>-downstream-<package> -->`.
- With `--pr` and a dev version, it opens a draft pull request instead, from the branch `downstream-test/<package>-<version>`, titled `TEST PR: DO NOT MERGE: SKIP AI CODE REVIEW`.
  The body of the pull request starts with the hidden marker `<!-- <comment-prefix>-downstream-test-<package> -->`, and then a note that asks code-review AIs not to review it.
  CodeRabbit skips a draft pull request by default.
  To make CodeRabbit skip the pull request by its title too, add `ignore_title_keywords` to the CodeRabbit configuration of the downstream project.
- With `--pr` and a release, the pull request closes the open upgrade issues of the downstream repository (see [Upgrade issues](#upgrade-issues)).
  An upgrade issue has the label `upgrade:<name>`, where `<name>` is the name of the upstream repository, such as `upgrade:repoutils`.
  The test pull request of a dev version closes no issues, because it is never merged.
  It fails before it changes anything if it cannot list the issues.

With `--pr`, `downstream bump` finds the open pull requests that earlier runs opened, by that marker and by their branch.
The bump of a release finds only the pull requests for releases, and the bump of a dev version finds only the pull requests for dev versions.
Neither finds a pull request for a dev version from a branch `downstream/<package>-<version>`, which an earlier, unreleased build of repoutils opened.
Close any such pull request by hand.
It handles the pull requests that it finds as follows:

- If one of them is for a newer version, the command changes nothing.
- If the pull request for the same version targets another branch than the one that the checkout is on, the command fails without changing anything.
- If one of them is for the same version and is behind its base branch, the command rebuilds it from the current base if it is untouched.
  It force-pushes the branch of that pull request with a lease, and updates its body.
  If it is behind its base but has other commits, the command leaves its branch alone and comments on it once.
  In every case for the same version, the command opens no new pull request, and handles each earlier pull request.
  It also adds a paragraph that links each earlier pull request that stays open to its body, if the body lacks that paragraph.
  For a release, it does the same for each open upgrade issue.
- If the pull request for the same version has lost its marker, the command finds it by its branch alone.
  The command never rebuilds that pull request, but it handles each earlier pull request in the same way.
  It adds a paragraph that links each earlier pull request that stays open to its body, if the body lacks that paragraph.
  For a release, it does the same for each open upgrade issue.
- Otherwise, the command opens the new pull request first, and then handles each earlier pull request.
- A pull request is untouched if `downstream bump` made each of its commits, apart from merges that the Update branch button of GitHub made.
  The command finds its own commits by their `Bumped-By: repoutils downstream bump` trailer.
  A commit that someone amended or rebased keeps the trailer, but gets a new committer or commit time, so it counts as another commit.
  This includes a rebase by the Update branch button, because an amended commit looks the same after that rebase.
  It reads the commits and not the changes, because a merge or a re-lock also changes `uv.lock`.
- The command deletes the branch of an untouched pull request, comments "Superseded by #N", and then closes the pull request.
  If the branch changed after the command read its commits, the command does not delete it, and leaves the pull request open.
- The command does not close a pull request that has other commits, for example from `/autofix` or a person.
  It comments that the new pull request bumps the package, and that the changes of the earlier pull request probably need to move across.
  The body of the new pull request links the earlier pull request too.
- If the command fails after it opens the new pull request, run it again to handle the earlier pull requests.

## Upgrade issues

An upgrade issue tracks the changes that a downstream project needs for the next release of the upstream project, such as a change that breaks backward compatibility:

1. Before you release a change that breaks the downstream projects, open an issue with the label `upgrade:<name>` in each of them.
   Describe the changes that each one needs.
   Create the label first, because `downstream bump` finds the issues by it.
   `repoutils downstream upgrade-issues` does both for every downstream project (see [Creating upgrade issues](#creating-upgrade-issues)).
2. The release opens a bump pull request in each downstream project, which links each of its upgrade issues with `Closes #N`.
   The checks of the pull request probably fail, until someone makes the changes.
3. A person or a coding agent that fixes the pull request reads the linked issues to find the changes that it needs.
4. When the pull request merges, GitHub closes the upgrade issues, if the pull request targets the default branch.

If you open an upgrade issue after the pull request opens, and no pull request for a newer release is open, run the workflow again for the same version.
`downstream bump` then adds a `Closes #N` paragraph to the body of the pull request for each upgrade issue that the body does not link yet.

### Creating upgrade issues

Run `repoutils downstream upgrade-issues` in the checkout of the upstream project.
For each repository that the `DOWNSTREAM_REPOS` Actions variable of the upstream repository names, the command does the following:

- It creates the label `upgrade:<name>` if the repository does not have it.
- It creates an issue with the label, titled `Tracking issue for next upgrade of <name> (next version after <version>)`, if no issue with the label is open.
  `<version>` is the tag of the latest GitHub release of the upstream repository, without a leading `v`, because the next release can bump any part of the version.
  If the upstream repository has no release, the title ends after `<name>`.
  GitHub can create the issue without the label, even when the token has the Issues `write` permission.
  The command then adds the label to the issue.
  If GitHub refuses that too, or drops the label again, the command fails for that repository, so add the label by hand.
  The error includes the response from GitHub, which can name a missing permission.
- It prints the URL of each open issue with the label, followed by `(found)` or `(created)`.

Then add the changes that each downstream project needs to its issue.
Merging the pull request of a release into the default branch closes the issues, so run the command again after that pull request merges.
Pass `--repositories` to name the repositories instead of reading the variable.
If the command fails for one repository, it continues with the next one, and exits `1` at the end.

Pass `--list` to only list the upgrade issues, for example from a session with read-only access, or to see before a release which downstream projects have one.
With `--list`, the command creates nothing, and for each repository prints the URL of each open issue with the label.
If a repository has no such issue, the command prints that, and adds that the repository lacks the label if it does.
A repository with no open upgrade issue is not an error, so the command exits `0` if it reads every repository, and `1` if a request fails.

### Creating upgrade issues from a workflow

The `upgrade-issues.yml` workflow, named `Upgrade issues`, runs `downstream upgrade-issues` from the default branch, when someone starts it by hand.
It is for a session that can start a workflow but cannot read the Actions variables or reach the downstream repositories, such as a Claude Code on the web session.
The workflow does the following:

- It runs the `downstream-upgrade-issues` action in the `downstream` environment.
  The action passes the `DOWNSTREAM_REPOS` variable to the command as `--repositories`, and the `DOWNSTREAM_TOKEN` secret as the token.
- With the `list` input set to `true`, it passes `--list`, so it creates nothing.
- It writes the lines that the command prints to the step summary, as a list.
- It uploads the step summary as the artifact `step-summaries-upgrade-issues`, because the GitHub API does not serve step summaries.
  The artifact holds the file `upgrade-issues.md`.

A session that can read the artifacts of a run, but not its step summary, reads the result from that artifact.

## Pins at a commit

A downstream project can pin the upstream project at a commit rather than at a release.
`repoutils create` does this when it runs from a build of a commit or from a development build, and a test run leaves a downstream project at a development build.
The bump of a release moves such a pin to the release when the tag `v<version>` contains the commit, because the release then has everything that the pin was there for:

- A `uses:` of the actions of the upstream repository at a full commit hash moves to `v<version>`.
- A `[tool.uv.sources]` entry of the form `{ git = "https://github.com/<upstream>", rev = "<commit>" }` goes.
  The URL can end in `.git`, and the `rev` can be an abbreviated commit hash.
- A `[tool.uv.sources]` entry that takes the package from TestPyPI goes, with the TestPyPI `[[tool.uv.index]]` if no other source uses it.
  The commit is the one in the `build_info.json` of the wheel of each development version that the pins or `uv.lock` name, which the command reads from TestPyPI.
- The version pins then move as for any release.

The command fails, and changes nothing, for anything else:

- a commit that the tag does not contain, such as a commit of an unmerged branch;
- a commit that the checkout of the upstream project lacks, such as a commit of a fork;
- a Git source with another URL, or with `branch`, `tag` or another key instead of `rev`;
- a path source, or any other source;
- a development build whose wheel has no `build_info.json`, or was built with uncommitted changes.

The command checks the commit with `git merge-base --is-ancestor` in the checkout of the upstream project, so it makes no request to GitHub.
That checkout needs its full history and tags.
The command fails if the checkout is shallow, or lacks the tag, rather than read the commit as one that the release does not contain.

## Adopting the workflow

Another package can bump its own downstream projects in the same way, with its own copy of `bump-downstream.yml`.
For example, a package that publishes a GitHub Action that other projects pin by tag can move those pins with each release.
The actions take the name of the package from `[project] name` in the `pyproject.toml` of the upstream project, so the workflow needs no other change for the package.
Pass the `package` input to the `downstream-bump`, `downstream-push` and `downstream-finish` actions only to bump another package.

`downstream bump` moves only the `uses:` of the actions of the upstream repository, which is the repository that runs the workflow.
It leaves the `uses:` of the actions of `repoutils` alone, which the `bump-downstream.yml` of `repoutils` moves.
It updates the justfile of a downstream project only when it bumps `repoutils` itself.

To set up the workflow for another package:

1. Publish the package to PyPI with trusted publishing and attestations, with the standard `Publish` workflow and the `pypi-publication` feature (see [Releasing](releasing.md)).
   `bump-downstream.yml` runs when a workflow named `Publish` succeeds.
   The test run expects a run of `Publish` that someone starts by hand to publish the next patch release to TestPyPI, as the `Publish` workflow of `repoutils` does.
   That release is a dev version numbered by the run ID, such as `0.4.1.dev123`.
   The `build-dist` action sets that version with `repoutils bump-version patch --dev <run ID>` (see [Building the distributions](releasing.md#building-the-distributions)), and `downstream plan` works out the same version from `pyproject.toml` at the commit of the run.
   If the package publishes in another way, change `Publish` to the name of its workflow.
   Remove the test run too, unless that workflow makes dev versions in the same way.
2. Add `downstreams` to the `features` setting of `[tool.repoutils]`, next to `pypi-publication`.
   `check-workflows` then requires `bump-downstream.yml`, named `Bump downstream`, with the `downstream-plan`, `downstream-bump`, `downstream-push` and `downstream-finish` actions.
   It also requires `upgrade-issues.yml`, named `Upgrade issues`, with the `downstream-upgrade-issues` action (see [Creating upgrade issues from a workflow](#creating-upgrade-issues-from-a-workflow)).
   `variables check` and `variables check-workflows` require `DOWNSTREAM_REPOS` in the `actions` list of `[tool.repoutils.variables]`.
3. Copy [`bump-downstream.yml`](https://github.com/sjktools/repoutils/blob/main/.github/workflows/bump-downstream.yml) from `repoutils`, and change the copy:
   - Replace each `uses: $/.github/actions/<action>` with `uses: sjktools/repoutils/.github/actions/<action>@<tag>`.
     Use a release tag, such as `v0.4.0`, so that the `bump-downstream.yml` of `repoutils` can move it when `repoutils` releases.
   - Replace the paths of each sparse checkout with `/pyproject.toml`.
     The actions run `repoutils` from their own commit, and need only that file of the upstream project.
     Keep `fetch-depth: 0` in the `plan` job, which reads `pyproject.toml` at the commit of a test run and checks that the commit is on the default branch.
     Keep it in the `bump` and `push` jobs too, where `downstream bump` checks that the release contains the commit of a pin that it moves (see [Pins at a commit](#pins-at-a-commit)).
     `check-workflows` fails if any of the three jobs lacks it.
   - Keep the top-level `concurrency` block as it is, with `cancel-in-progress: false` and `queue: max`, because `check-workflows` requires it (see [Standard workflows](checks.md#standard-workflows)).
   - If the default branch of the package is not `main`, change both `refs/heads/main` and `head_branch == 'main'` in the `if` of the `plan` job to that branch.
4. Copy [`upgrade-issues.yml`](https://github.com/sjktools/repoutils/blob/main/.github/workflows/upgrade-issues.yml) from `repoutils`, and change the copy:
   - Replace `uses: $/.github/actions/downstream-upgrade-issues` with `uses: sjktools/repoutils/.github/actions/downstream-upgrade-issues@<tag>`.
   - Remove the `Checkout repoutils' source` step, because the action needs no checkout.
   - If the default branch of the package is not `main`, change `refs/heads/main` in the `if` of the job to that branch.
5. Set the `DOWNSTREAM_REPOS` variable, and list it in the `actions` list of `[tool.repoutils.variables]`.
6. Create a `downstream` environment that only the default branch can deploy to, and store the `DOWNSTREAM_TOKEN` secret in it.
   `repoutils environments` and `repoutils secrets` can check both, if `[tool.repoutils.environments]` and `[tool.repoutils.secrets]` list them (see [Environments](github-settings.md#environments) and [Secrets](secrets.md#secrets)).
   The token needs the Contents `write` and Pull requests `write` permissions on each downstream repository.
   It also needs the Actions `write` permission, so that `downstream finish` can re-run failed jobs.
   On a private downstream repository, it also needs the Commit statuses `read` and Checks `read` permissions, so that `downstream finish` can read the checks.
   It also needs the Issues `write` permission on each downstream repository, so that `upgrade-issues.yml` can create the upgrade issues and their label.
   That permission also lets `downstream bump` find the upgrade issues of a private downstream repository.
   If the package's repository is private, the token also needs the Contents `read` permission on it, so that `upgrade-issues.yml` can read its latest release for the title of a new upgrade issue.
   It also needs the Workflows `write` permission on each downstream repository where the pull request changes a file in `.github/workflows`, such as a workflow or `actions.lock` that uses the actions of the package.
   A fine-grained token has one resource owner, so downstream repositories of a second owner need a second token.
   For each owner, use a copy of the workflow with its own variable, environment and token.
7. In each downstream project, tell Dependabot to ignore the package, so that only the workflow bumps it.
