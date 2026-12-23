set minimum-version := '1.58.0'

# Runs repoutils from this checkout's source with nothing installed (it needs
# only the standard library), for recipes CI runs with a write-capable token or
# on an untrusted Dependabot branch: `uv run` without --no-project would build
# and install the project, running its build backend, alongside the token.
repoutils := "PYTHONPATH=src uv run --no-project python -m repoutils"

# Dummy assignment, so every recipe run sets up the repo's local Git config
# (see `repoutils git-config-setup`). `eager` makes just evaluate it even though
# nothing uses it, whether or not `set lazy` is on (casey/just#3759). It runs
# before any recipe, so its `uv run` must not update a stale uv.lock (`--frozen`
# and `--no-project` stop it), which `just lock-check` would then miss.
eager _ := shell(repoutils + ' git-config-setup')

# List available recipes
default:
    @just --list

# Check that uv.lock is up to date with pyproject.toml
lock-check:
    uv lock --check

# Sync dependencies (including dev group)
sync:
    uv sync --group dev

# Run the test suite
test:
    uv run --group dev pytest -q

# Run the test suite with coverage, printing a report and writing coverage.xml
coverage *args:
    uv run --group dev pytest -q --cov --cov-report=term-missing --cov-report=xml {{ args }}

# Run coverage, then report coverage of the lines changed since base
patch-coverage base='origin/main': coverage (diff-cover base)

# Report coverage of the lines changed since base from an existing coverage.xml (extra args go to diff-cover)
diff-cover base='origin/main' *args:
    uv run --group dev diff-cover coverage.xml --compare-branch={{ quote(base) }} --branch-coverage {{ args }}

# The posting recipes run with a write-capable token in CI, so they use
# the repoutils variable above, installing nothing.

# Post a patch coverage report (default patch-coverage.md) to a PR as a comment, or update the existing one (--output <file> writes it there instead)
[positional-arguments]
patch-coverage-post *args:
    {{ repoutils }} post-patch-coverage "$@"

# Post the coverage in coverage.xml (and --patch-report) as commit statuses on a commit (argument: its SHA)
[positional-arguments]
coverage-status-post *args:
    {{ repoutils }} post-coverage-status "$@"

# Wait (up to 10 minutes) for a PR base commit's coverage/project status: arguments are owner/repo and the base SHA
[positional-arguments]
wait-for-base-coverage *args:
    {{ repoutils }} wait-for-base-coverage "$@"

# List files over the line limit as Markdown, or post that to a PR (--post <PR>)
[positional-arguments]
long-files *args:
    {{ repoutils }} long-files "$@"

# List the configured strings the lines added since a base have, or post that to a PR (--post <PR>)
[positional-arguments]
added-strings *args:
    {{ repoutils }} added-strings "$@"

# Build the sdist and wheel into dist/
build:
    uv build

# The publish jobs run this between attest-action and uv publish, which would
# otherwise upload a file without its attestation. It installs nothing, as
# they run it with id-token: write.

# Check that every distribution in dist/ (or the directory given) has a PEP 740 publish attestation
[positional-arguments]
check-attestations dist="dist":
    {{ repoutils }} check-attestations "$1"

# Install the wheel `just build` built into a fresh environment and check that it runs and records this checkout's commit
smoke:
    {{ repoutils }} check-install --wheel dist --version-line --run-with-commit version --run=--help --run check-whitespace

# Retries while the index catches up with a new upload. --version must also
# give a 12-hex commit after the version (and a dev build's bumped version
# counts as an uncommitted change).
# Check that a released version installs from PyPI (or the index given) and runs
[positional-arguments]
check-release version index="https://pypi.org/simple/":
    {{ repoutils }} check-install --version "$1" --index "$2" --version-line

# Lint with ruff, failing on any warning too, as ruff only warns about such
# things as an invalid noqa directive (see `repoutils ruff-check --help`)
lint:
    uv run --group dev repoutils ruff-check .

# Lint with ruff, applying its autofixes and carrying on past the findings it can't fix, which `just lint` reports
lint-fix:
    uv run --group dev ruff check --fix --exit-zero .

# Format code with ruff
fmt:
    uv run --group dev ruff format .

# Check code is formatted, without changing it
fmt-check:
    uv run --group dev ruff format --check .

# Format justfile using just's built-in formatter
just-fmt:
    {{ quote(just_executable()) }} --justfile {{ quote(justfile()) }} --fmt

# Check that the justfile is formatted according to just's built-in formatter
just-fmt-check:
    {{ quote(just_executable()) }} --justfile {{ quote(justfile()) }} --fmt --check

# Type-check src and tests with mypy (strict; see pyproject.toml's [tool.mypy])
mypy:
    uv run --group dev mypy

# Type-check src and tests with pyright (strict; see pyproject.toml's [tool.pyright])
pyright:
    uv run --group dev pyright

# Check the code for copy-pasted blocks with pylint (see pyproject.toml's [tool.repoutils.duplicate-code])
duplicate-code-check:
    uv run --group dev repoutils check-duplicate-code

# Lint the GitHub Actions workflows with jactionlint
lint-workflows:
    uv run --group dev jactionlint

# repoutils' own checks, run from this checkout, so CI dogfoods them.

# Check Git-tracked text files for trailing whitespace and bad line endings
whitespace-check:
    uv run repoutils check-whitespace

# Check AGENTS.md, README.md and docs/**/*.md stay one sentence per line
sentence-per-line-check:
    uv run repoutils check-sentence-per-line

# Check relative links in AGENTS.md, README.md and docs/**/*.md point at files and headings that exist
links-check:
    uv run repoutils check-links

# Check AGENTS.md, README.md and docs/**/*.md prose for doubled spaces between words
doubled-spaces-check:
    uv run repoutils check-doubled-spaces

# Collapse doubled spaces between words in AGENTS.md, README.md and docs/**/*.md prose to one space
doubled-spaces-fix:
    uv run repoutils check-doubled-spaces --fix

# Check AGENTS.md, README.md and docs/**/*.md prose for long, clause-heavy sentences, or too many short ones
prose-check:
    uv run repoutils check-prose

# Check that .git-blame-ignore-revs lists only full hashes of commits in the target's history (default: $BLAME_IGNORE_REVS_TARGET, else HEAD; CI passes a PR's base, as a PR's own commits are lost when it's squash-merged)
blame-ignore-revs-check target=env("BLAME_IGNORE_REVS_TARGET", "HEAD"):
    uv run repoutils check-blame-ignore-revs {{ quote(target) }}

# Check uv and just pins, action-ref consistency across workflows and local actions, and action versions against uv.lock (including Markdown files)
check-pins:
    uv run repoutils check-pins

# Update outdated action version references in Markdown files and local composite actions
pins-fix:
    uv run repoutils check-pins --fix

# Check that every actions/checkout step sets persist-credentials, so none keeps its token by default
check-checkout-credentials:
    uv run repoutils check-checkout-credentials

# Check that the workflows use exactly the secrets pyproject.toml lists
secrets-workflows-check:
    uv run repoutils secrets check-workflows

# Check that the workflows use exactly the variables pyproject.toml lists
variables-workflows-check:
    uv run repoutils variables check-workflows

# Check that the justfile has the standard recipes, and that check, fix, ci and patch-coverage reach the standard ones
check-justfile:
    uv run repoutils check-justfile --just {{ quote(just_executable()) }} --justfile {{ quote(justfile()) }}

# Check that the project has the standard GitHub Actions workflows, with their names and the repoutils actions they use
check-workflows:
    uv run repoutils check-workflows

# Check that .github/dependabot.yml has the standard updates, with their labels and ignores
check-dependabot:
    uv run repoutils check-dependabot

# Check that pyproject.toml enables and configures repoutils' hatchling build hooks
check-build-hooks:
    uv run repoutils check-build-hooks

# Check that pyproject.toml has a repoutils dependency group, holding only repoutils, that dev includes
check-repoutils-group:
    uv run repoutils check-repoutils-group

# Check that pyproject.toml defines the labels that a repoutils project needs
check-labels:
    uv run repoutils check-labels

# Check that AGENTS.md is no larger than the 32 KiB that Codex reads
check-agents-md:
    uv run repoutils check-agents-md

# Check `secrets export` round-trips made-up secrets through age (on the PATH), also encrypting to the GitHub key given as USER/SHA256:FINGERPRINT
secrets-export-test $SECRETS_EXPORT_KEY='':
    {{ repoutils }} secrets export --self-test ${SECRETS_EXPORT_KEY:+--github-key "$SECRETS_EXPORT_KEY"}

# Check the GitHub settings that pyproject.toml declares (labels, rulesets, environments, ...); needs an admin token, so CI doesn't run it
[positional-arguments]
github-settings-check *args:
    {{ repoutils }} github-settings check "$@"

# Apply the GitHub settings that pyproject.toml declares, creating what's missing; needs an admin token
[positional-arguments]
github-settings-ensure *args:
    {{ repoutils }} github-settings ensure "$@"

# Run the Inspect Secrets workflow on the default branch and print what it found about each secret (token types, owners, expiry); needs a token with Actions write access
[positional-arguments]
inspect-secrets *args:
    {{ repoutils }} secrets inspect-remote "$@"

# Run the Export Secrets workflow on the default branch, decrypt its export with your SSH key, print it and delete the artifacts; needs a token with Actions write access
[positional-arguments]
export-secrets *args:
    {{ repoutils }} secrets export-remote "$@"

# Check that uv.lock only has wheels for supported OS/CPU combinations
lock-platforms-check:
    uv run repoutils check-lock-platforms

# Check that dependency minimums in pyproject.toml match uv.lock
requirements-check:
    {{ repoutils }} requirements-min-versions check

# Rewrite dependency minimums in pyproject.toml to the versions in uv.lock, and re-lock, as uv.lock records them
requirements-fix:
    {{ repoutils }} requirements-min-versions fix
    uv lock

# Run all checks, without fixing anything or running tests
check: lint fmt-check just-fmt-check mypy pyright duplicate-code-check lint-workflows actions-lock-check whitespace-check sentence-per-line-check links-check doubled-spaces-check prose-check blame-ignore-revs-check check-pins check-checkout-credentials secrets-workflows-check variables-workflows-check check-justfile check-workflows check-dependabot check-build-hooks check-repoutils-group check-labels check-agents-md lock-platforms-check requirements-check

# Check .github/workflows/actions.lock pins every action the workflows use, transitive ones included, to a commit that still verifies upstream (needs gh, logged in, with the github/gh-actions-lock extension)
actions-lock-check:
    gh actions-lock --verify

# Pin every action the workflows use in .github/workflows/actions.lock, relocking if verification fails (needs gh, logged in, with the github/gh-actions-lock extension)
actions-lock:
    uv run repoutils actions-lock

# Formatting first fixes the long lines it can, so lint-fix leaves only the
# findings that need a hand edit.

# Reformat code, autofix lint issues, sync dependency minimums, collapse doubled spaces in prose, update action references and update actions.lock
fix: fmt just-fmt lint-fix requirements-fix doubled-spaces-fix pins-fix actions-lock

# Run everything CI's build, test and coverage jobs run (except the PR-only patch coverage), on this machine's Python and OS
ci: lock-check sync check coverage build smoke
