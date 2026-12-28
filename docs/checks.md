# Checks

## Prose

`repoutils check-prose` measures the prose in each configured Markdown file.
It fails when the sentences in a file are too long or contain too many joined clauses.
Machine-generated text often uses that style, which is difficult to read.

The command also fails when a file has too many very short sentences.
Authors sometimes split sentences into fragments only to stay below the word limit, which is also difficult to read.
One limit therefore caps the percentage of short sentences in a file.
That limit excludes list items, because short sentences are normal in lists.
That limit also excludes sentences that end with a colon before a list or a code block.
Treat all limits as maximum values rather than targets, and do not edit sentences when the file already passes.

The command skips code blocks, headings, tables, block quotes, HTML comments, and HTML blocks.
An HTML block starts with a line that starts with an HTML block tag, such as `<div>`, and ends at the next blank line.
A block that starts with `<pre>`, `<script>`, `<style>` or `<textarea>` ends at the closing tag instead.
A block quote continues until the next blank line, list item or heading.
The command counts an inline code span as one word and a URL as one word.
It ignores text that has no closing punctuation or has fewer than three words, such as a short list item.

The command splits sentences according to standard English punctuation.
A sentence ends at a full stop, question mark or exclamation mark when the next sentence starts with an uppercase letter, digit or inline code.
A colon at the end of a paragraph or list item also ends a sentence.
A newline after any of those punctuation marks always starts a new sentence, regardless of the first character on the next line.
In a wrapped paragraph, a sentence that starts mid-line with a lowercase word (such as `uv`) is counted as part of the previous sentence.

| Setting | Default | What it limits |
|---|---|---|
| `max-words-per-sentence` | 18 | Mean number of words per sentence. |
| `max-long-sentences` | 12 | Percentage of sentences with more than `long-sentence-words` words (default 30). |
| `max-short-sentences` | 25 | Percentage of sentences with fewer than `short-sentence-words` words (default 8), excluding list items and sentences ending with a colon. |
| `max-commas-per-sentence` | 1.3 | Mean number of commas per sentence. |
| `max-semicolons-per-sentence` | 0.05 | Mean number of semicolons per sentence. |
| `max-joints-per-sentence` | 0.6 | Mean number of clause joints per sentence. |

A clause joint is a semicolon, a colon, a dash, or a comma before a conjunction such as "and", "but", "because" or "which".
Set any limit to `false` to disable that limit.
A file with fewer than `min-sentences` sentences (default 15) is too short to measure and always passes.
The settings `min-sentences`, `long-sentence-words` and `short-sentence-words` must be integers.

The limits apply to the average rates across the whole file rather than to individual sentences.
A file can contain a few long sentences and still pass.
For each limit that a file exceeds, the command prints the five sentences that contribute the most to that rate.
The two limits for long sentences share one list of sentences under the first exceeded limit.
Pass `--exit-zero` to print the same output and exit with code `0`.
Pass `--stats` to print all rates for every file.
`--stats` also prints the sentence-length CV, which no setting limits: the standard deviation of sentence length divided by the mean sentence length.

When the command cannot read a file (for example, when the file is not valid UTF-8), it prints `<file>: cannot read (<reason>)`.
The command still reads the remaining files, and exits with code `1` even when you pass `--exit-zero`.
`repoutils check-sentence-per-line`, `repoutils check-doubled-spaces` and `repoutils check-links` handle unreadable files in the same way.

The `files` settings of `[tool.repoutils.sentence-per-line]`, `[tool.repoutils.doubled-spaces]`, `[tool.repoutils.links]` and `[tool.repoutils.prose]` can hold glob patterns, such as `docs/**/*.md`, in which `**` matches any number of directories.
A pattern that matches no file, such as one for a directory that does not exist, adds no file.

The default limits for long sentences come from a sample of 17 documents, both pre-LLM README files and recent machine-generated documents.
The default limit for short sentences comes from a smaller sample of rewrites of the README of `repoutils`, so adjust the limits to fit your project.

## Doubled spaces

`repoutils check-doubled-spaces` fails when the prose in a configured Markdown file has two or more spaces between two characters that are not spaces.
Such spaces are easy to miss, as Markdown shows them as one space.
A rewrite that removes words or commas often leaves them behind.
The command lists each line that has them, with its line number.
Pass `--fix` to make each of them one space, which the standard `doubled-spaces-fix` recipe does.

The command skips the parts of a file where extra spaces are often deliberate, or change what a reader sees:

- the parts that `repoutils check-prose` skips, such as code blocks, tables, block quotes and HTML blocks (see [Prose](#prose))
- link definitions, inline code spans, inline HTML tags, and the destinations of links and images

The command ignores the indent and the list marker at the start of a line.
By default, it also reports two spaces after the end of a sentence.
To allow them, set `allow-after-sentence` to `true`, or pass `--allow-after-sentence`.

## Links

`repoutils check-links` fails when a relative link in a configured Markdown file is broken.
The command lists each broken link with its line number.
It reads inline links, images and link reference definitions.
It does not read links in fenced code blocks, inline code spans or HTML comments.

The command resolves a link from the directory of the file that has the link.
It resolves a link that starts with `/` from the current directory, as GitHub resolves it from the root of the repository.
The file or directory that the link names must exist.

A link with a `#heading` part must name a heading of the Markdown file that it points at.
A link that is only `#heading` must name a heading of its own file.
The command makes the anchor of a heading as GitHub does:

- It makes the text of the heading lower case.
- It removes punctuation, except `-` and `_`.
- It changes each space to `-`.
- It adds `-1`, `-2` and so on to a repeated anchor.

An `id` or `name` attribute of an HTML tag is also an anchor.
The command reads only headings that start with `#`, not headings underlined with `=` or `-`.
It reads a link reference definition only when its label is on one line.

The command does not check these links:

- a link with a scheme, such as `https:` or `mailto:`, or with a host, such as `//example.com`
- the `#` part of a link to a file that is not Markdown, such as `src/cli.py#L10`
- the `#` part of a link with a query, such as `README.md?plain=1#L10`

## AGENTS.md size

Codex loads at most 32,768 bytes of project instructions, which is the default of its `project_doc_max_bytes` setting.
That budget covers all the `AGENTS.md` files that it loads, from the root of the project down to the working directory, with the root file first.
Codex cuts off what doesn't fit, so an agent works without the instructions at the end of a larger file.
`repoutils check-agents-md` fails if the root `AGENTS.md` is larger than that limit, and prints the size of the file and the limit.
It passes if the file is within the limit, or if there is no `AGENTS.md`.
The limit is 32,768 bytes, unless `max-bytes` sets another, as below.
It counts bytes and not characters, so a character outside ASCII counts as two to four bytes.
The command checks only the root file, so a root file within the limit can still leave too little of the budget for nested `AGENTS.md` files.

A project that raises `project_doc_max_bytes` in its Codex configuration can raise the limit of the command to match, with `max-bytes` in `pyproject.toml`:

```toml
[tool.repoutils.agents-md]
max-bytes = 65536
```

The `--max-bytes` option overrides that setting for one run.
When the `max-bytes` setting isn't 32,768, `plan-issue`, `implement-issue` and `review-pr` pass it to Codex as `project_doc_max_bytes`, so other Codex runs need the same setting in the Codex configuration.
`review-pr --include-untrusted` doesn't pass it, as the setting then comes from the pull request.
The `--max-bytes` option of `check-agents-md` doesn't reach Codex.

The command never shortens the file.
To bring the file under the limit, move material that only some changes need into topic documents, such as one for the modules and one for CI and releases.
Link to each topic document from `AGENTS.md`, and say when an agent should read it.
This repository's own `AGENTS.md` does this with the documents in [`docs/development/`](development/).

The standard `check-agents-md` justfile recipe runs the command as part of `just check`.
When `downstream bump` brings a project up to a version of `repoutils` with this recipe, it adds the recipe to the justfile of the project.
It does so only where it syncs the justfile at all (see [Bumping downstream projects](downstream.md)).
The bump pull request then fails until the `AGENTS.md` of the project is small enough.

## repoutils dependency group

The standard `eager` assignment of the justfile runs `repoutils` with `uv run --frozen --only-group repoutils`, and `just` evaluates it before it runs any recipe.
`uv` fails if the project has no `repoutils` dependency group, so `just` fails, and so does every workflow that runs `just`.
`repoutils check-repoutils-group` fails unless `pyproject.toml` has the group, laid out like this:

```toml
[dependency-groups]
repoutils = ["repoutils>=0.6.5"]
dev = [
    { include-group = "repoutils" },
    "pytest>=9",
]
```

The command verifies these rules:

- `[dependency-groups] repoutils` has exactly one entry, which is a requirement on the `repoutils` package.
  The requirement can have any version specifier.
  `downstream bump` moves only a `>=` minimum, so a project that uses `downstream bump` should give the requirement a `>=` minimum.
- The `repoutils` group has nothing else, because CI jobs that hold write-capable tokens install only that group.
- `[dependency-groups] dev` includes the `repoutils` group with `{ include-group = "repoutils" }`.

The command compares the names of groups after it normalizes them, as uv does, so `RepoUtils` is the same group as `repoutils`.

When a rule fails, the command prints the `[dependency-groups]` TOML that it expects, ready to paste.
That TOML keeps the requirement on `repoutils` and the other entries of `dev` from `pyproject.toml`, where they exist.
It holds only the `repoutils` and `dev` groups, so merge it into the existing `[dependency-groups]` table, in place of those two groups, and keep the other groups of the table.
Then run `uv lock`, because `just lock-check` fails until `uv.lock` matches `pyproject.toml`.
The command passes without checking anything in `repoutils` itself (`[project] name = "repoutils"`), because `repoutils` runs from `src/` and has no such group.

With `--exit-zero`, the command prints any problems that it finds and exits with `0`.
It still exits with `1` if it cannot read or parse `pyproject.toml`.

The standard `check-repoutils-group` justfile recipe runs the command as part of `just check`.
Without the group, `just` fails at the `eager` assignment before the recipe can run.
In that case, run the command without `just`, such as with `uvx repoutils check-repoutils-group`, to print the TOML that it expects.
When `downstream bump` brings a project up to a version of `repoutils` with this recipe, it adds the recipe to the justfile of the project.
It does so only where it syncs the justfile at all (see [Bumping downstream projects](downstream.md)).

## Duplicate code

`repoutils check-duplicate-code` fails if the code has a block of copy-pasted lines.
It runs the `duplicate-code` checker of pylint (`R0801`) and no other checker.
The command fails if pylint finds a block of more than `min-similarity-lines` lines in two places, which is what the option means to pylint.
By default, pylint leaves comments, docstrings, imports and function signatures out of the comparison.

The check works as a ratchet.
A project sets `min-similarity-lines` to a value that passes, and lowers it as it removes the duplicates:

```toml
[tool.repoutils.duplicate-code]
min-similarity-lines = 20
paths = ["src"]
```

The defaults are 20 lines and the `src` directory.
The `--min-similarity-lines` option and paths on the command line override these settings for one run.
Pylint also reads the `[tool.pylint]` settings of the project, such as `ignore-paths`.
The command line still selects the checker and the threshold.
The command reads the JSON report of pylint rather than its exit code alone.
So an `exit-zero` or `fail-under` setting in `[tool.pylint]` doesn't let duplicates or an unparsable file pass.

The command runs the `pylint` on `PATH`, so `repoutils` itself does not depend on pylint.
The standard `duplicate-code-check` justfile recipe runs the command with `uv run --group dev` as part of `just check`.
So the project needs pylint in its `dev` dependency group.

When pylint finds a duplicate, move the shared code into one function.
If the copies should stay apart, put a `# pylint: disable=duplicate-code` comment in one of the files.
Don't raise `min-similarity-lines` for one copy, as the higher threshold lets other new copies in too.
With `--exit-zero`, the command reports duplicates but exits 0.
It still fails if pylint can't run, or fails for any other reason, such as a file that pylint can't parse.

## Justfile

`repoutils check-justfile` checks the justfile in the current directory against the standard justfile of `repoutils`.
It reads the justfile with `just --dump --dump-format json`, which evaluates no assignments, so the command runs nothing from the justfile.
Pass `--just <path>` to run a `just` that is not on `PATH`, and `--justfile <path>` to check a justfile that `just` does not find from the current directory.
A recipe passes `--just {{ quote(just_executable()) }} --justfile {{ quote(justfile()) }}`, so it checks the justfile that runs it.
The settings always come from the `pyproject.toml` in the current directory, as with every other command, even with `--justfile`.

The command fails in these cases:

- A standard recipe is not in the justfile as a recipe or an alias.
- `check`, `fix`, `ci` or `patch-coverage` does not run one of its standard dependencies, directly or through another recipe.
- `fix` runs a recipe that fixes something, but `check` does not run the recipe that checks the same thing.
  The pairs are `fmt` and `fmt-check`, `just-fmt` and `just-fmt-check`, `lint-fix` and `lint`, `actions-lock` and `actions-lock-check`, `requirements-fix` and `requirements-check`, `doubled-spaces-fix` and `doubled-spaces-check`, `pins-fix` and `check-pins`, and `templates-fmt` and `templates-fmt-check`.
- The justfile has no `repoutils` variable.
- A standard recipe whose standard text runs the `repoutils` variable runs plain `uv run repoutils` instead, which installs the whole project and its `dev` group.
  Options between `uv run` and `repoutils`, as in `uv run --group dev repoutils ruff-check`, do not count, because a recipe can need them.
- No `eager` assignment in the justfile runs `repoutils git-config-setup` with `shell()`.
- The `eager` assignment that runs `repoutils git-config-setup` runs `uv run` in a way that can update `uv.lock` (see [The eager assignment and `uv.lock`](#the-eager-assignment-and-uvlock)).
- The directory of the justfile has no `.git-blame-ignore-revs` file.
  Create an empty one, which `repoutils check-blame-ignore-revs` accepts.
- The `actions-lock` recipe does not run `repoutils actions-lock`, directly or through another recipe (unless `omit` lists `actions-lock`).

The command does not compare the body or the doc comment of any other recipe with the standard recipe, because a project can have a reason to change them.
It does not check the value of the `repoutils` variable either, because projects run `repoutils` in different ways.
The standard variable runs `repoutils` from the `repoutils` dependency group alone, without the project or its `dev` group:

```just
repoutils := "uv run --project " + quote(justfile_directory()) + " --only-group repoutils repoutils"
```

The justfile of `repoutils` itself runs `uv run --no-dev repoutils` instead, because `repoutils` has no `repoutils` dependency group.

Pass `--extras` to also list what the justfile has beyond the standard:

- each recipe that is not standard for the project, with the path of its module, such as `tools::list`, when it is in a module.
  The list says when the recipe is standard only with a feature that the project does not have, or when `omit` lists it.
- each alias whose own name is not the name of a standard recipe, with the path of its module when it is in a module.

A recipe that an alias with a standard name points to counts as standard.
The output of `just` gives the target of an alias without the path of its module, so an alias can point to more than one recipe of the same name.
The list then gives each of those recipes, and names the alias that may point to it.
The list is for information, so it never changes the exit code.
For each missing recipe, for a standard recipe that runs plain `uv run repoutils`, and for an `actions-lock` recipe that does not run `repoutils actions-lock`, the command prints the standard text of the recipe, with the `default-branch` of the project, so that you can paste it into the justfile.
The command also prints the standard `repoutils` variable when the justfile has none.
The command also prints the standard `eager` assignment when the justfile has none that runs `repoutils git-config-setup`, or has one that can update `uv.lock`.
The command matches that assignment loosely, because projects run `repoutils` in different ways.
The command accepts the `repoutils` variable followed by a string that starts with ` git-config-setup`, or a single string that runs `repoutils git-config-setup`.
The command accepts an assignment of any name, though the standard name is `_`.

### The eager assignment and `uv.lock`

`just` evaluates an `eager` assignment before it runs any recipe, even `lock-check`.
`uv run` updates a `uv.lock` that does not match `pyproject.toml`, unless it has `--frozen`, `--locked`, `--no-project` or `--no-sync`.
So if the assignment runs `uv run` without any of those options, `uv lock --check` sees the updated lock, and `just lock-check` passes on a stale lock.
The standard assignment runs `uv run --frozen --only-group repoutils repoutils git-config-setup`, which never writes the lock:

```just
eager _ := shell('uv run --frozen --only-group repoutils repoutils git-config-setup')
```

It does not run the `repoutils` variable, because adding `--frozen` to that variable would also change the recipes that use it after they update the lock, such as `requirements-fix`.

The command fails when an `eager` assignment that runs `repoutils git-config-setup` runs `uv run` without one of those four options in the same shell command, or when a later `--no-frozen` or `--no-locked` undoes the option.
The command reads the command with the value of each variable that it uses, such as `repoutils`, and splits it into words and shell commands as the shell does, without comments.
So a `repoutils` variable with `uv run --no-project` passes.

The `pypi-publication` feature in the `features` setting of `[tool.repoutils]` adds the standard recipes `build`, `check-attestations`, `smoke` and `check-release`, and makes `ci` depend on `build` and `smoke`.
The `screenshots` feature adds the standard recipes `screenshots`, `screenshots-dir-check` and `screenshots-post`, and makes `check` depend on `screenshots-dir-check` (see [Screenshots](pr-comments.md#screenshots)).
The standard text of `screenshots` is a placeholder that fails, because each project takes its screenshots in its own way.
The `djlint` feature adds the standard recipes `templates-lint`, `templates-fmt` and `templates-fmt-check`, which run [djlint](https://djlint.com/) on the templates of the project.
It makes `check` depend on `templates-lint` and `templates-fmt-check`, and `fix` depend on `templates-fmt`.
The recipes run djlint from the `dev` dependency group, so add `djlint` to that group.
They run djlint on the whole checkout, so set its profile and the files it excludes in `[tool.djlint]` in `pyproject.toml`.
`djlint --reformat` exits with code `1` when it changes a file, so `templates-fmt` then runs `djlint --check`, which fails only if something is still not formatted.
A table in `[tool.repoutils.github-releases]` adds the standard recipes `github-releases-check` and `github-releases-bump` (see [GitHub releases](github-releases.md)), without an entry in `features`.

Some standard recipes are not in any aggregate recipe, because they need a token that CI does not have:

- `github-settings-check` and `github-settings-ensure` run `repoutils github-settings`, which needs an admin token (see [GitHub settings](github-settings.md)).
- `inspect-secrets` and `export-secrets` run `repoutils secrets inspect-remote` and `repoutils secrets export-remote`, which need a token with the Actions `write` permission to start a run (see [Secrets](secrets.md)).
  To read an earlier run with `--run-id`, `inspect-secrets` needs only Actions `read`, and so does `export-secrets` with `--keep-artifacts` as well.

They run the `repoutils` variable, so that a project can run them without installing the project itself next to that token.

The `downstreams` feature adds no recipes, but adds a standard workflow (see [Standard workflows](#standard-workflows)).

An unknown feature name is an error, so a typo does not turn a feature off.
A feature that needs another feature is an error without it: `downstreams` needs `pypi-publication`.
List a standard recipe that the project leaves out on purpose in `omit`, and a standard dependency that it leaves out in `omit-dependencies`.
An omitted recipe or dependency does not excuse a missing pair, so if `fix` runs `fmt`, `check` must run `fmt-check`, even when `fmt-check` is in `omit`.
When `omit` lists `blame-ignore-revs-check`, the command does not check the `eager` assignment or `.git-blame-ignore-revs`, because `git-config-setup` only sets up `git blame` to read that file.
Pass `--exit-zero` to print the same output and exit with code `0`.
The command exits with code `1` even with `--exit-zero` when it cannot run `just` or read the output of `just`, or when a setting is not valid.

A new release of `repoutils` can add a standard recipe.
The `just check` of a project then fails until you add the recipe, or list it in `omit`.

The standard `blame-ignore-revs-check` recipe, which `check` runs, needs the full Git history to check that each commit is an ancestor of the target.
`check` cannot pass the recipe an argument, so `repoutils check-blame-ignore-revs` picks the target itself:

- the `BLAME_IGNORE_REVS_TARGET` environment variable, when it is not empty.
- `origin/<branch>` on a pull request, where `<branch>` is the `GITHUB_BASE_REF` environment variable that GitHub Actions sets.
  A commit from the pull request is not on the base branch after a squash merge.
- `HEAD` otherwise.

`long-files` and `added-strings` read the pull request's base from `GITHUB_BASE_REF` in the same way.
The standard `diff-cover` recipe compares with its `base` argument when the argument is not empty.
Otherwise it compares with `origin/<branch>` on a pull request, from `GITHUB_BASE_REF`, or else with `origin/<default-branch>`, from the `default-branch` setting.
The standard `patch-coverage` recipe passes its `base` argument to `diff-cover` unchanged.
The CI job that runs `just check` needs the full history:

```yaml
      - uses: actions/checkout@...
        with:
          persist-credentials: false
          # Full history, for `just check`'s blame-ignore-revs-check.
          fetch-depth: 0
```

## Standard workflows

`repoutils check-workflows` checks the workflows in `.github/workflows` of the current directory against the standard workflows of `repoutils`.
It reads them as text, without a YAML parser.
It fails when a standard workflow breaks one of these rules:

- The workflow is in `.github/workflows` under its standard file name, because commands such as `repoutils autofix` start some workflows by file name.
- Its top-level `name` is the standard name, because workflows such as `fix-push.yml` start after other workflows by name.
- It uses each composite action of `repoutils` that its jobs need, as `sjktools/repoutils/.github/actions/<action>@<ref>`.
  A workflow that does not use one of these actions is usually a copy of an older version of the standard workflow.
- It has a job with the ID of each standard job of the workflow.
  The standard jobs are the jobs of the same workflow in `repoutils` itself.
  In `ci.yml`, the `release` job is standard only with `pypi-publication`, and the `screenshots` and `post-screenshots` jobs only with `screenshots`.
  `repoutils` takes no screenshots, so its `ci.yml` has neither job: copy them from the example in [Screenshots](pr-comments.md#screenshots).
- In `bump-downstream.yml`, the `plan`, `bump` and `push` jobs each have a step with `fetch-depth: 0`, so that their checkouts have the full history and tags of the upstream project.
  The `plan` job checks that the commit of a test run is on the default branch.
  The `bump` and `push` jobs check that a release contains the commit of a pin that they move (see [Bumping downstream projects](downstream.md)).

The command also fails when a standard workflow's top-level `concurrency` block is not its standard block, the block of the same workflow in `repoutils` itself.
When concurrency is wrong, no check or test fails: runs are cancelled or dropped without a word.
The command cannot evaluate an expression, so it requires the text of each key's value, apart from quotes and spacing.
A folded or multi-line value counts as its lines joined.
The block must set every standard key and no other key.
`inspect-secrets.yml`, `export-secrets.yml` and `bump-version.yml` have no standard block, so the command does not check theirs.

The standard blocks are of three kinds:

- `ci.yml`, `attestations.yml`, `claude.yml` and `claude-code-review.yml` cancel the earlier run of a pull request when a new commit is pushed to it.
  A macOS job, for example, waits for one of few runners, so a run that nobody needs any more holds up the run of the new commit.
  The block of `ci.yml` is:

  ```yaml
  concurrency:
    group: ${{ github.event_name == 'pull_request' && format('ci.yml-{0}', github.event.pull_request.number) || github.run_id }}
    cancel-in-progress: true
  ```

  On a pull request, the group is the number of the pull request, so a push cancels the run of the earlier commit.
  A group that also names `github.run_id` would never match the earlier run's group, and would cancel nothing.
  Any other run, such as a run on the default branch, has a group of its own, and always finishes.
  A group such as `github.ref` would drop the runs of default-branch commits that merge close together, with their coverage statuses and releases.
- `publish-pypi.yml`, `testpypi-comment.yml`, `autofix-comment.yml`, `bump-downstream.yml` and `upgrade-issues.yml` run one at a time, and keep every run that waits:

  ```yaml
  concurrency:
    group: bump-downstream
    cancel-in-progress: false
    queue: max
  ```

  A group keeps only one waiting run unless it sets `queue: max`, and a newer waiting run cancels the older one.
  For example, every completed Publish run starts a run of `bump-downstream.yml`, even a Publish run on another branch, whose jobs all skip.
  Without `queue: max`, that run would cancel the waiting run of a release, which would then never be bumped.
- The other workflows set only a `group`, such as `group: bump-uv`, so that two runs never work at once.

Every group names its workflow, because every workflow of a repository shares its concurrency groups.
A group copied from another workflow without its file name changed would cancel or hold up that workflow's runs.

The command also fails when any workflow, standard or not, breaks one of these rules:

- It sets `PYTHONUNBUFFERED: "1"` in a top-level `env` block.
  On a runner, standard output is a pipe rather than a terminal, so Python buffers it until the buffer fills or the step ends.
  Setting `PYTHONUNBUFFERED: "1"` at the top level keeps the output of Python tools (such as `pytest`, `mypy` and `hatchling`) appearing live in the log.
- It sets `permissions: {}` at the top level, so each job needs its own `permissions` block to get any `GITHUB_TOKEN` permissions.
  Without the top-level block, a job without its own block gets the default permissions of the repository, which can include write access.
  This matters most in workflows that run on comments, which anyone can post.
  The command checks only the top-level block, not the blocks of the jobs.
- It lays out its jobs in the block style of YAML.
  The command fails if the workflow has no top-level `jobs:` on a line of its own, such as `jobs: {build: {runs-on: ubuntu-latest}}`, or if a job is a flow mapping on one line, such as `build: {runs-on: ubuntu-latest}`.
  The commands of `repoutils` read workflows without a YAML parser, so they cannot read the jobs of any other layout.

A workflow that `[tool.repoutils.workflows] omit` lists is not standard, but it must still meet these rules.

The command does not compare anything else in a workflow, because projects differ in their branches, steps and other jobs.

The command also fails unless `.github/jactionlint.yaml` has the same contents as the [standard copy](https://github.com/sjktools/repoutils/blob/main/.github/jactionlint.yaml) in `repoutils`.
`just lint-workflows` runs jactionlint with this file, so a project without the standard file lints its workflows with the defaults of jactionlint or with its own profile and rules, and its findings differ from those of the standard.
The command parses both files and compares the results, so comments, whitespace and quoting can differ, but any other difference in keys or values fails:

- When the file is missing, the command reports it and names the standard file to copy.
- When the command cannot read or parse the file, it exits `1`, even with `--exit-zero`.

No setting accepts a different file.
To skip a finding, add an inline `# jactionlint ignore=<rule>` comment to the workflow, and give the reason in the comment.

Pass `--extras` to also list what the workflows have beyond the standard:

- each workflow that is not standard for the project, with the IDs of its jobs.
  The list says when the workflow is standard only with a feature that the project does not have, or when `omit` lists it.
- each job of a standard workflow whose ID is not the ID of a standard job of that workflow.

The list is for information, so it never changes the exit code.

| File | `name` | Actions |
| --- | --- | --- |
| `ci.yml` | `CI` | `install-gh-actions-lock`, `export-secrets-test`, `push-bundle`, `coverage-report`, `post-patch-coverage`, `post-coverage-status`, `long-files`, `added-strings`, `dependabot-fix`, `setup-uv-just`, `release-tag` with `pypi-publication`, and `take-screenshots` and `post-screenshots` with `screenshots` |
| `fix.yml` | `PR Fixes` | `autofix-check`, `autofix-merge`, `install-gh-actions-lock`, `setup-uv-just`, `autofix-bundle` |
| `fix-push.yml` | `PR Fixes Push` | `autofix-resolve`, `push-bundle`, `autofix-report`, `post-comment` |
| `autofix-comment.yml` | `PR Fixes on comment` | `autofix-start`, `autofix-relock` |
| `claude.yml` | `Claude Code` | `claude-route`, `claude-self-test-prompt`, `claude-code`, `claude-self-test-report`, `post-comment` |
| `claude-code-review.yml` | `Claude Code Review` | `claude-route`, `claude-self-test-prompt`, `claude-code`, `claude-self-test-report`, `post-comment` |
| `bump-uv.yml` | `Bump uv` | `uv-bump`, `uv-bump-push` |
| `bump-just.yml` | `Bump just` | `just-bump` |
| `dependabot-merge.yml` | `Dependabot merge` | `dependabot-merge` |
| `inspect-secrets.yml` | `Inspect Secrets` | `secrets-environments`, `inspect-secrets` |
| `export-secrets.yml` | `Export Secrets` | `secrets-environments`, `export-secrets` |
| `publish-pypi.yml` (with `pypi-publication`) | `Publish` | `build-dist`, `prepare-publish` |
| `bump-version.yml` (with `pypi-publication`) | `Bump Version` | `bump-version` |
| `testpypi-comment.yml` (with `pypi-publication`) | `TestPyPI comment` | `testpypi-dispatch` |
| `attestations.yml` (with `pypi-publication`) | `Attestations` | `build-dist`, `prepare-publish` |
| `bump-downstream.yml` (with `downstreams`) | `Bump downstream` | `downstream-plan`, `downstream-bump`, `downstream-push`, `downstream-finish` |
| `upgrade-issues.yml` (with `downstreams`) | `Upgrade issues` | `downstream-upgrade-issues` |
| `bump-github-releases.yml` (with a table in `[tool.repoutils.github-releases]`) | `Bump GitHub releases` | `github-releases-bump` |

The standard workflows are the workflows of `repoutils` itself, in [its `.github/workflows`](https://github.com/sjktools/repoutils/tree/main/.github/workflows).
They use the actions as `$/.github/actions/<action>`, which names their own repository.
In a copy, replace each of them with `sjktools/repoutils/.github/actions/<action>@<tag>`.
In a copy of `claude.yml` or `claude-code-review.yml`, the `pull_request` `paths` list only the workflow's own file, as the other paths name files of `repoutils`.
The `claude-code` action in both workflows runs `anthropics/claude-code-action` with the options that the standard workflows share, such as the Bash commands that Claude may run.
To give Claude a project's own instructions, pass them as the action's `append-system-prompt` input, which appends them to Claude Code's system prompt.
`repoutils` pins no GitHub releases, so it has no `bump-github-releases.yml`: copy that workflow from [Bumping pinned GitHub releases](github-releases.md#bumping-pinned-github-releases) instead.
A copy of `bump-downstream.yml` needs a few more changes, which [Adopting the workflow](downstream.md#adopting-the-workflow) lists.
The command accepts `$/` and `./` references only in `repoutils` itself, where the `name` in `[project]` is `repoutils`.

`[tool.repoutils.workflows]` lists the standard workflows (`omit`), and the standard actions (`omit-actions`) and jobs (`omit-jobs`) of each workflow, that the project leaves out on purpose.
`omit-checks` turns off a check for a standard workflow, such as `omit-checks = { "ci.yml" = ["concurrency"] }`, for a project whose workflow does something else on purpose.
`concurrency` is the only check that it can turn off.
Pass `--exit-zero` to print the same output and exit with code `0`.
The command exits with code `1` even with `--exit-zero` when it cannot read a workflow, or when a setting is not valid.

A new release of `repoutils` can add a standard workflow, action or job.
The `just check` of a project then fails until you add it, or list it in `omit`, `omit-actions` or `omit-jobs`.

## Pinning uv and just

`check-pins` finds the version of uv and just that each step in `.github/workflows` and in the composite actions in `.github/actions` installs.
It fails unless each version is the minimum that the project requires:

- For uv, the minimum is the lower bound of `required-version` in the `[tool.uv]` table of `pyproject.toml`.
- For just, the minimum is the `minimum-version` setting of the justfile.

It reads the version from these steps:

- A step that uses `astral-sh/setup-uv` gives the version of uv as its `version` input.
- A step that uses `extractions/setup-just` gives the version of just as its `just-version` input.
- A step that uses the `prepare-publish`, `setup-uv-just` or `take-screenshots` action of this repository gives the version of uv as its `uv-version` input, and the version of just as its `just-version` input.
- A step that uses the `build-dist` action of this repository gives the version of uv as its `uv-version` input.
  If the step does not set an input, the action installs the version that repoutils pins, and `check-pins` fails.

In a composite action, a step can take the version from an input of the action, as `${{ inputs.<name> }}`.
`check-pins` then reads the version from the `default` of that input.
A step that uses that local action and sets the input must give the same version.

`dependabot-uv bump` changes the version of uv in each of these places, and `just-version bump` changes the version of just in each of them (see [Bumping just](#bumping-just)).

### Setting up uv and just

The `setup-uv-just` composite action installs uv and just at the versions that the project pins.
The standard `ci.yml` and `fix.yml` use it in each job that runs the justfile, and `repoutils check-workflows` requires both workflows to use it.
The job checks out the project before this step.
The action takes these inputs:

- `uv-version`: the version of uv, which `check-pins` checks.
- `just-version`: the version of just, which `check-pins` checks.
- `python-version`: the version of Python for uv to use, passed to `astral-sh/setup-uv`.
  Leave it empty to use the `.python-version` file of the project.
- `enable-cache`: `auto` (the default), `true` or `false`, passed to `astral-sh/setup-uv`.
  Pass `false` in a job that builds or checks what the project publishes, so that nothing in a cache entry can reach it.
- `sync`: `true` to run `just sync` after installing the tools.
  The default is `false`, as a job such as `check-and-build` runs `just lock-check` before `just sync`.

```yaml
      - uses: actions/checkout@v<version>
        with:
          persist-credentials: false

      - name: Set up uv and just
        uses: sjktools/repoutils/.github/actions/setup-uv-just@v<version>
        with:
          uv-version: "0.13.7"
          just-version: "1.58.0"
          python-version: ${{ matrix.python-version }}
          sync: "true"
```

A job that needs more setup, such as another tool, adds its own steps after this step.

### Bumping just

Dependabot does not update just, so `repoutils just-version` does.
It looks for the newest release of just that meets all of these conditions:

- It is not a draft or a prerelease.
- It was published at least 7 days ago, so that Homebrew and other package managers have it before the pull request arrives.
  `--cooldown-days` changes the number of days.
- Its minor or major version is newer than the `minimum-version` of the justfile.
  A patch release of the minor version in use does not count, so that contributors upgrade their local just less often.

`just-version check` fails if there is such a release.
Do not run it in pull request CI, because a new release of just would then make unrelated pull requests fail.

`just-version bump` moves the `minimum-version` of the justfile and every pin of just that `check-pins` checks to that release.
It fails if a version of uv or just that `check-pins` checks is wrong before the bump, and it never lowers the version.
`--version` bumps to the version that you give without asking GitHub for the releases of just, and then a patch release counts too.
With `--pr`, `bump` commits the change to a new branch, `just-<version>`, pushes the branch to `origin`, and opens a pull request into the current branch.
If a pull request from that branch into the current branch is already open, it changes nothing.
A pull request from that branch into another branch does not count, so `bump` then fails, as the branch already exists.

CI pins the `minimum-version` of the justfile, so CI tests the oldest just that the justfile accepts.
After you merge a bump, upgrade your local just, such as with `brew upgrade just`, because the justfile refuses an older version.

`repoutils check-workflows` requires the standard `bump-just.yml`, which runs `just-version bump --pr` every week.
The `just-bump` composite action of this repository runs the one job of this workflow:

```yaml
name: Bump just

on:
  schedule:
    - cron: "41 6 * * 1"
  workflow_dispatch:

concurrency:
  group: bump-just

permissions: {}

env:
  PYTHONUNBUFFERED: "1"

jobs:
  bump:
    if: github.ref == format('refs/heads/{0}', github.event.repository.default_branch)
    runs-on: ubuntu-latest
    environment: just-bump
    permissions:
      contents: read
    timeout-minutes: 5

    steps:
      - uses: sjktools/repoutils/.github/actions/just-bump@v<version>
        with:
          token: ${{ secrets.JUST_BUMP_TOKEN }}
```

- The action checks out the default branch with the token, and opens the pull request into the default branch.
  Make the action the only step of the job.
- The action runs `repoutils` from its own commit with the `python3` of the runner, so the project needs no `repoutils` installed.
  It runs no code from the project, so the job that holds the token can make the change itself, unlike Bump uv.
- The action does not check the branch of the run, so the `if` of the job must.
- Store the token in an environment that only the default branch can deploy to, and list it in `[tool.repoutils.secrets]`.
  The token needs the Contents `write` and Pull requests `write` permissions.
  If a workflow in `.github/workflows` pins just, the token also needs the Workflows `write` permission.
- Do not use the `GITHUB_TOKEN` of the workflow to open the pull request, because GitHub starts no CI for a pull request that a `GITHUB_TOKEN` opens.

## One ref per action

`check-pins` scans every remote `uses:` reference in `.github/workflows/*.yml`, `.github/workflows/*.yaml`, `.github/actions/**/action.yml` and `.github/actions/**/action.yaml`.
It fails when two references to actions in the same repository do not use the same ref, as a ref names a commit of the whole repository.
So `github/codeql-action/init` and `github/codeql-action/analyze` must use the same ref.
Local actions (`./...` and `$/...`), `docker://` images, comments and lines inside YAML block scalars are ignored.
Repository names (`owner/repo`) are compared without case, while refs are compared as written.

Run `repoutils check-pins --fix` (or `just pins-fix`, which `just fix` includes) to move outdated version refs in local composite actions to the newest version ref used for that repository.
When any composite action changes, `check-pins --fix` regenerates `.github/workflows/actions.lock` as `repoutils actions-lock` does, if the file exists.
If that fails, `check-pins --fix` puts back the composite actions it changed and exits non-zero, so a later run changes them and regenerates the file again.
`check-pins --fix` only moves refs when every ref for that repository is a plain dotted numeric version (with a consistent optional `v` prefix) and one ref is uniquely newest.
Non-version refs (such as commit hashes, branch names or pre-release tags) and ties (such as `v7` and `v7.0.0`) are skipped with a message on standard error.

`check-pins --fix` never edits files under `.github/workflows`, because `/autofix` and `dependabot-push` push nothing under `.github/workflows` other than `actions.lock`.
When a workflow file holds an older ref, `check-pins --fix` prints a note on standard error and leaves the workflow file untouched.
`check-pins` still fails on that mismatch until you update the workflow file by hand, which prevents `dependabot-merge` from merging a pull request with mismatched action refs.

## Checking actions against a locked package

A project can use a package from `uv.lock` and also the GitHub Actions from the repository of that package.
`check-pins` then checks that the project runs both from the same commit.
It reads only local files:

1. For each package in `uv.lock` that is installed in the environment that runs `check-pins`, it takes the GitHub repository from the `Repository` project URL of the package.
2. It finds each action from that repository that a workflow uses directly in `.github/workflows/actions.lock`, the lock file that [`gh actions-lock`](https://github.com/github/gh-actions-lock) writes.
3. It finds the `build_info.json` file of the package through the `RECORD` file of the installed wheel, so the hook can write the file anywhere in the package.
4. It fails if the commit of an action differs from the commit in `build_info.json`, or if `dirty` is `true`.
   For a package that `uv.lock` has from a local directory or file that is not editable, `dirty` set to `true` gives a warning instead, as a project that `create` makes from a checkout with uncommitted changes depends on one.

If the package has no `build_info.json`, or its `commit` is `null`, `check-pins` checks only that the ref of each action is `v<version>`, and prints a warning.
When `uv.lock` exists, `check-pins` also scans Markdown files for pinned composite-action references (`owner/repo/.github/actions/<action>@v<version>`) from the repository of any installed package in `uv.lock`, except the project's own repository, whose documents can name a version it hasn't released yet.
It checks only a package whose installed version is a release of the form `X.Y.Z`, and fails if any reference does not match `v<version>`.
Run `repoutils check-pins --fix` (or `just pins-fix`, which `just fix` includes) to update outdated Markdown references to match `uv.lock`.
The check fails on any of these errors:

- The installed version of a package whose repository has an action in `actions.lock` or a Markdown reference is not a version in `uv.lock`.
- `actions.lock`, `uv.lock`, or a Markdown file cannot be read.
- The package has more than one `build_info.json`, or a `build_info.json` that cannot be read.
- Multiple packages in `uv.lock` point to the same GitHub repository at different versions and that repository appears in a Markdown reference.

A project without `uv.lock` has nothing to check.
