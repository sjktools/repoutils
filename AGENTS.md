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
- `src/repoutils/commands/<name>.py` is one module per command (`check-pins` is `check_pins.py`).
  Each parses its own arguments in `run()` with `argparse`, using `prog="repoutils <command>"`.
  Most also have a `main()` with plain parameters that the tests call directly.
- `src/repoutils/config.py` reads the project's `[tool.repoutils]` table from `pyproject.toml` in the current directory.
  Every setting has a default, and command-line options override it.
- `src/repoutils/github.py` holds the GitHub API helpers that the commands share.
- The other modules in `src/repoutils/` hold code that is kept apart from a command for length, or that several commands share.
- `src/repoutils/justfile_standard.py` and `src/repoutils/workflows_standard.py` are the standard recipes and workflows that `check-justfile` and `check-workflows` check for.
  A test checks that this repository's `justfile` and workflows meet them, so change each standard and this repository together.
- `src/repoutils/skeleton.py` renders the files of a new project that uses repoutils, from the templates in `src/repoutils/templates/`.
  Its workflow templates are adapted copies of this repository's workflows, so when you change a standard workflow, change its template too.
  The same goes for every standard that a template must meet, such as `check-dependabot`'s or `check-labels`'s: change the template with the standard, and `tests/test_skeleton.py` checks that the rendered files still meet it.
  `repoutils create` (`src/repoutils/commands/create.py`) writes those files into a new project.
- `README.md` gives a one-line summary of each command, and `docs/commands.md` has its full description, in the same groups as `cli.GROUPS`.
  The other files in `docs/` describe the commands in more detail, and `docs/configuration.md` shows an example of each `[tool.repoutils]` table.
- `tests/test_<module>.py` tests each module, and `tests/test_cli.py` runs every command through `cli.main()`.
- `tests/test_imports.py` imports every module and runs every command's `--help` in a fresh Python process without site-packages.
  So an import cycle or a third-party import fails it.

## Topic documents

Read the document for a topic before you change what it describes.

- [Modules](docs/development/modules.md) describes every module in `src/repoutils/`.
  Read it before you change a module, or to find where something lives.
- [CI and workflows](docs/development/ci.md) describes `ci.yml`, the Claude workflows, the secrets and variables the workflows use, and step summaries.
  Read it before you change a workflow or a composite action in `.github/`.
- [Releases](docs/development/releases.md) describes how a release is tagged and published, and how `bump-downstream.yml` brings it to the downstream projects.
- [Comment commands](docs/development/comment-commands.md) describes `/testpypi` and `/autofix`, and the workflows behind them.
- [Dependency updates](docs/development/dependencies.md) describes the Dependabot jobs, Bump uv, Bump just and `dependabot-merge.yml`.

Codex loads at most 32 KiB of instructions, this file first and then any nested `AGENTS.md`, so `just check-agents-md` fails if this file alone is larger.
Keep it to 12 to 16 KiB, to leave room for growth, and put detail that only some changes need in a topic document, linked from the list above with a note on when to read it.

## Conventions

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

A command that calls GitHub gets its token and repository with `github.token()` and `github.repo()`, reads a list with `github.paginate()`, and reports its errors with `github.guarded()`.
Don't write out these helpers' loops or `except` blocks again.

A command that edits a project's file reads and writes it with `repoutils.text_files`, to keep the file's line endings.
Every other text read or write passes `encoding="utf-8"`, as the locale's encoding isn't UTF-8 on Windows, and ruff's `PLW1514` catches some that don't.

A command that posts a PR comment finds its earlier comment by a hidden marker, `<!-- <comment-prefix>-<name> -->`.
`comment-prefix` comes from `[tool.repoutils]` (default `repoutils`), so projects that switch from their own scripts keep finding the comments those posted.

## Commands

CI (`.github/workflows/ci.yml`) delegates each step to the `justfile`.
Run `just ci` to run everything CI's test, build and coverage jobs run, or `just --list` for the recipes.
`just check` runs every check except `lock-check` (which `just ci` runs first) without fixing anything.
`just fix` reformats, applies lint autofixes, syncs dependency minimums to `uv.lock` and re-locks, collapses doubled spaces in prose, updates outdated Markdown action references and regenerates `actions.lock`.
Both need `gh`, logged in, with the gh-actions-lock extension.
By design, `just fix` fixes what `just check` finds, so whatever `just fix` fixes, `just check` must check.
When you add a fix to `just fix`, add the check that goes with it to `just check`.
`just test` runs the tests, and `just coverage` runs them with a coverage report and writes `coverage.xml`.
Before opening a PR, run `just patch-coverage` too, which reports the changed lines the tests miss, and cover them where a test is worth it.
`uv run --group mutation mutmut run` runs mutation testing with mutmut, which copies the project into `mutants/` and runs the tests there.
mutmut copies only `src/`, `tests/`, `pyproject.toml` and `uv.lock`, so a test that reads any other file of the repository needs that file in `[tool.mutmut] also_copy`, or it fails under mutmut.

The justfile runs repoutils' own checks (`whitespace-check`, `check-pins` and so on) from this checkout, so CI dogfoods them.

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
`README.md` and the files in `docs/` are public, so they spell out "pull request".
This file and the files in `docs/development/` can say "PR".

`just lint` runs `repoutils ruff-check`, which runs ruff without its cache.
It fails on any warning from ruff, such as an invalid noqa directive, which ruff itself only warns about.

`just duplicate-code-check` runs `repoutils check-duplicate-code` as part of `just check`.
It fails if pylint finds a block of more than `min-similarity-lines` lines in two places in the configured `paths` (default `src`).
The threshold in `[tool.repoutils.duplicate-code]` is a ratchet.
Lower it when a refactor removes duplicates.
Never raise it to let a new copy in.

`just mypy` type-checks `src` and `tests` in strict mode, so all new code, tests included, needs full type annotations.
`just pyright`, part of `just check`, type-checks them again with pyright in strict mode, as it catches some mistakes that mypy and ruff miss.
Its checks for unknown types are off, as they mostly flag JSON values and code that mypy infers fully.
`[tool.pytest.ini_options]` sets `filterwarnings = ["error"]`, so a warning fails its test.
Fix its cause, or assert it with `pytest.warns` around the call that raises it.

CI pins its tools, and `just check-pins` fails if a pin differs.
Every `setup-uv` step sets `version` to the minimum in `pyproject.toml`'s `[tool.uv] required-version`, and every `setup-just` step sets `just-version` to the justfile's `minimum-version`.
The `prepare-publish`, `setup-uv-just` and `take-screenshots` actions take both versions as inputs, so their steps use `${{ inputs.uv-version }}` and `${{ inputs.just-version }}`, and `check-pins` checks the inputs' defaults instead.
The `build-dist` action takes the uv version in the same way.
Most jobs that run the justfile install uv and just with `setup-uv-just`.
`.github/workflows/actions.lock` pins every action the workflows use to a commit.
After changing any `uses:`, regenerate it with `just fix` or `just actions-lock`, and never edit it by hand.
Those recipes run `repoutils actions-lock`, which wraps `gh actions-lock` (the [github/gh-actions-lock](https://github.com/github/gh-actions-lock) extension) and relocks if `--verify` fails.
`just actions-lock-check`, part of `just check`, verifies it.
CI's `check-and-build` job and `fix.yml` install the extension with the `.github/actions/install-gh-actions-lock` action, which pins its release by version and SHA-256.
That pin lives in the action's `install.sh`, which the `downstream-bump` and `downstream-push` actions run by path.

## Workflows

`ci.yml` runs the tests on Linux for each supported Python version and on macOS for the latest one, then `just check`, the build and a smoke test of the wheel, and also coverage, which it posts to PRs from this repository that aren't Dependabot's.
These rules hold for every workflow, and [CI and workflows](docs/development/ci.md) gives the reasons and the rest:

- A workflow sets `PYTHONUNBUFFERED: "1"` in its top-level `env:` and `permissions: {}` at the top level, and gives each job its own `permissions:`, which `check-workflows` checks.
- A job that runs a branch's code never references a token that can push to the repository, as code from an earlier step could read it from a later one.
  It hands its commits, as a Git bundle artifact, to a separate push job that runs nothing from the branch.
- A secret or an Actions variable that a workflow uses is listed in `[tool.repoutils.secrets]` or `[tool.repoutils.variables]`, which `just secrets-workflows-check` and `just variables-workflows-check` check.
- A step that writes to `$GITHUB_STEP_SUMMARY` copies it in a `trap`, and the job uploads the copies, as GitHub's API doesn't serve step summaries (see [Step summaries](docs/development/ci.md#step-summaries)).
- A composite action in `.github/actions/` finds repoutils' source and its other files relative to `${{ github.action_path }}`, and never with `uses: ./`, as other projects use the actions too.
- Secrets that can push, release or publish live in environments that only `main` can deploy to.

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
`repoutils issues check` reports the open issues that break these rules, as `[[tool.repoutils.label-groups]]` gives them.
Close duplicates and things that won't be done with GitHub's "duplicate" and "not planned" close reasons, as there are no labels for them.
Use only these labels: applying a label that doesn't exist creates a new grey one, so a typo or a new value silently adds to the scheme.
