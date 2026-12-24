"""The standard justfile recipes that ``repoutils check-justfile`` checks for.

Each recipe's text is the doc comment, attributes and body that the command
prints for a project to paste in when the recipe is missing. The command never
compares a recipe's text with the project's, as a project may have a reason to
change it. In the text, ``@base@`` stands for ``origin/<default-branch>``,
with the project's ``default-branch``, written as a just string. An aggregate
recipe's text has no header line: the command writes
``<name><parameters>: <dependencies>`` after it, with only the dependencies the
project's features and settings ask for.

A recipe whose text runs repoutils through the ``repoutils`` variable counts
the same body with ``uv run repoutils`` in place of the variable as a previous
body, as the standard recipes ran it that way before.

``SETUP`` is the standard text of the eager assignment that runs
``repoutils git-config-setup``, which the command prints if the justfile has no
such assignment, or has one that can update ``uv.lock``. ``VARIABLE_TEXT`` is
the standard assignment of the ``repoutils`` variable, which the command prints
if the justfile has no such variable.

A test checks that repoutils' own justfile has every recipe's text, and
``SETUP_COMMENT``, so the standard and that justfile stay in step. Its eager
assignment runs ``uv run --frozen --no-dev`` instead, and its ``repoutils``
variable ``uv run --no-dev``, as repoutils has no ``repoutils`` dependency
group.
"""

from dataclasses import dataclass

BASE = "@base@"

# The variable that the standard recipes run repoutils with, and how a recipe's line runs it.
VARIABLE = "repoutils"
VARIABLE_REFERENCE = "{{ repoutils }}"

# The standard assignment of the variable, which runs repoutils from the
# project's repoutils dependency group alone, whichever directory just runs in.
VARIABLE_TEXT = """\
# Runs repoutils from the repoutils dependency group alone, without the project
# or its dev group, which the standard recipes that run repoutils don't need.
repoutils := "uv run --project " + quote(justfile_directory()) + " --only-group repoutils repoutils"
"""


@dataclass(frozen=True)
class Recipe:
    name: str
    text: str
    # The feature in [tool.repoutils] features that makes the recipe standard, or None if it always is.
    feature: str | None = None
    # The standard recipes it must reach, directly or through other recipes.
    dependencies: tuple[str, ...] = ()
    # Whether the text leaves out the header line, which is `<name><parameters>: <dependencies>`.
    aggregate: bool = False
    parameters: str = ""
    # How the header writes a dependency that it passes arguments, such as `(diff-cover base)`.
    calls: tuple[tuple[str, str], ...] = ()
    # Known unmodified bodies of older versions of this recipe, which `downstream bump` may replace.
    previous_bodies: tuple[tuple[str, ...], ...] = ()


# How the standard recipes ran repoutils before they ran it through the variable.
_OLD_RUN = "uv run repoutils"


def _recipe(
    name: str,
    text: str,
    feature: str | None = None,
    previous_bodies: tuple[tuple[str, ...], ...] = (),
) -> Recipe:
    """A standard recipe, which counts its body with ``uv run repoutils`` for the variable as a previous body."""
    text = text.removeprefix("\n")
    body = tuple(line.strip() for line in text.split("\n") if line.startswith(" "))
    if any(line.startswith(VARIABLE_REFERENCE) for line in body):
        previous_bodies = (tuple(line.replace(VARIABLE_REFERENCE, _OLD_RUN, 1) for line in body), *previous_bodies)
    return Recipe(name, text, feature, previous_bodies=previous_bodies)


def _aggregate(
    name: str, doc: str, dependencies: str, parameters: str = "", calls: tuple[tuple[str, str], ...] = ()
) -> Recipe:
    return Recipe(name, doc + "\n", None, tuple(dependencies.split()), True, parameters, calls)


RECIPES: tuple[Recipe, ...] = (
    _recipe(
        "default",
        """
# List available recipes
default:
    @just --list
""",
    ),
    _recipe(
        "lock-check",
        """
# Check that uv.lock is up to date with pyproject.toml
lock-check:
    uv lock --check
""",
    ),
    _recipe(
        "sync",
        """
# Sync dependencies (including dev group)
sync:
    uv sync --group dev
""",
    ),
    _recipe(
        "test",
        """
# Run the test suite
test:
    uv run --group dev pytest -q
""",
    ),
    _recipe(
        "coverage",
        """
# Run the test suite with coverage, printing a report and writing coverage.xml
coverage *args:
    uv run --group dev pytest -q --cov --cov-report=term-missing --cov-report=xml {{ args }}
""",
    ),
    _aggregate(
        "patch-coverage",
        "# Run coverage, then report coverage of the lines changed since base",
        "coverage diff-cover",
        " base=''",
        (("diff-cover", "(diff-cover base)"),),
    ),
    _recipe(
        "diff-cover",
        f"""
# Report coverage of the lines changed since base (default: origin/$GITHUB_BASE_REF if set, else the default branch) from an existing coverage.xml (extra args go to diff-cover)
diff-cover base='' *args:
    uv run --group dev diff-cover coverage.xml --compare-branch={{{{ quote(if base != '' {{ base }} else if env('GITHUB_BASE_REF', '') != '' {{ 'origin/' + env('GITHUB_BASE_REF') }} else {{ {BASE} }}) }}}} --branch-coverage {{{{ args }}}}
""",
    ),
    _recipe(
        "patch-coverage-post",
        """
# Post a patch coverage report (default patch-coverage.md) to a PR as a comment, or update the existing one (--output <file> writes it there instead)
[positional-arguments]
patch-coverage-post *args:
    {{ repoutils }} post-patch-coverage "$@"
""",
    ),
    _recipe(
        "coverage-status-post",
        """
# Post the coverage in coverage.xml (and --patch-report) as commit statuses on a commit (argument: its SHA)
[positional-arguments]
coverage-status-post *args:
    {{ repoutils }} post-coverage-status "$@"
""",
    ),
    _recipe(
        "wait-for-base-coverage",
        """
# Wait (up to 10 minutes) for a PR base commit's coverage/project status: arguments are owner/repo and the base SHA
[positional-arguments]
wait-for-base-coverage *args:
    {{ repoutils }} wait-for-base-coverage "$@"
""",
    ),
    _recipe(
        "long-files",
        """
# List files over the line limit as Markdown, or post that to a PR (--post <PR>)
[positional-arguments]
long-files *args:
    {{ repoutils }} long-files "$@"
""",
    ),
    _recipe(
        "added-strings",
        """
# List the configured strings the lines added since a base have, or post that to a PR (--post <PR>)
[positional-arguments]
added-strings *args:
    {{ repoutils }} added-strings "$@"
""",
    ),
    _recipe(
        "build",
        """
# Build the sdist and wheel into dist/
build:
    uv build
""",
        "pypi-publication",
    ),
    _recipe(
        "check-attestations",
        """
# Check that every distribution in dist/ (or the directory given) has a PEP 740 publish attestation
[positional-arguments]
check-attestations dist="dist":
    {{ repoutils }} check-attestations "$1"
""",
        "pypi-publication",
    ),
    # repoutils' own smoke recipe adds options that run some of its commands.
    _recipe(
        "smoke",
        """
# Install the wheel `just build` built into a fresh environment and check that it runs and records this checkout's commit
smoke:
    {{ repoutils }} check-install --wheel dist --version-line
""",
        "pypi-publication",
    ),
    _recipe(
        "check-release",
        """
# Retries while the index catches up with a new upload. --version must also
# give a 12-hex commit after the version (and a dev build's bumped version
# counts as an uncommitted change).
# Check that a released version installs from PyPI (or the index given) and runs
[positional-arguments]
check-release version index="https://pypi.org/simple/":
    {{ repoutils }} check-install --version "$1" --index "$2" --version-line
""",
        "pypi-publication",
    ),
    _recipe(
        "screenshots",
        """
# CI's take-screenshots action runs this with the commit the screenshots are
# of in SCREENSHOTS_COMMIT_ID, so pass that on to whatever the app reads.
# Take the screenshots that `screenshots-post` posts, into the screenshots directory
screenshots:
    @echo "Replace the body of the screenshots recipe with the commands that take this project's screenshots" >&2; exit 1
""",
        "screenshots",
    ),
    _recipe(
        "screenshots-dir-check",
        """
# Check that the screenshots directory has nothing tracked but a .gitignore that ignores everything else in it
screenshots-dir-check:
    {{ repoutils }} check-screenshots-dir
""",
        "screenshots",
    ),
    _recipe(
        "screenshots-post",
        """
# Post the screenshots directory's PNGs to a PR as a comment, or update the existing one
[positional-arguments]
screenshots-post *args:
    {{ repoutils }} post-screenshots "$@"
""",
        "screenshots",
    ),
    _recipe(
        "templates-lint",
        """
# Lint the templates with djlint (see pyproject.toml's [tool.djlint])
templates-lint:
    uv run --group dev djlint --lint .
""",
        "djlint",
    ),
    _recipe(
        "templates-fmt",
        """
# djlint --reformat exits 1 when it changes a file, so then check the result
# instead, which fails only if something is still wrong.
# Format the templates with djlint
templates-fmt:
    uv run --group dev djlint --reformat . || uv run --group dev djlint --check .
""",
        "djlint",
    ),
    _recipe(
        "templates-fmt-check",
        """
# Check the templates are formatted with djlint, without changing them
templates-fmt-check:
    uv run --group dev djlint --check .
""",
        "djlint",
    ),
    _recipe(
        "lint",
        """
# Lint with ruff, failing on any warning too, as ruff only warns about such
# things as an invalid noqa directive (see `repoutils ruff-check --help`)
lint:
    uv run --group dev repoutils ruff-check .
""",
    ),
    _recipe(
        "lint-fix",
        """
# Lint with ruff, applying its autofixes and carrying on past the findings it can't fix, which `just lint` reports
lint-fix:
    uv run --group dev ruff check --fix --exit-zero .
""",
    ),
    _recipe(
        "fmt",
        """
# Format code with ruff
fmt:
    uv run --group dev ruff format .
""",
    ),
    _recipe(
        "fmt-check",
        """
# Check code is formatted, without changing it
fmt-check:
    uv run --group dev ruff format --check .
""",
    ),
    _recipe(
        "just-fmt",
        """
# Format justfile using just's built-in formatter
just-fmt:
    {{ quote(just_executable()) }} --justfile {{ quote(justfile()) }} --fmt
""",
    ),
    _recipe(
        "just-fmt-check",
        """
# Check that the justfile is formatted according to just's built-in formatter
just-fmt-check:
    {{ quote(just_executable()) }} --justfile {{ quote(justfile()) }} --fmt --check
""",
    ),
    _recipe(
        "mypy",
        """
# Type-check src and tests with mypy (strict; see pyproject.toml's [tool.mypy])
mypy:
    uv run --group dev mypy
""",
    ),
    _recipe(
        "pyright",
        """
# Type-check src and tests with pyright (strict; see pyproject.toml's [tool.pyright])
pyright:
    uv run --group dev pyright
""",
    ),
    _recipe(
        "duplicate-code-check",
        """
# Check the code for copy-pasted blocks with pylint (see pyproject.toml's [tool.repoutils.duplicate-code])
duplicate-code-check:
    uv run --group dev repoutils check-duplicate-code
""",
    ),
    _recipe(
        "lint-workflows",
        """
# Lint the GitHub Actions workflows with jactionlint
lint-workflows:
    uv run --group dev jactionlint
""",
    ),
    _recipe(
        "whitespace-check",
        """
# Check Git-tracked text files for trailing whitespace and bad line endings
whitespace-check:
    {{ repoutils }} check-whitespace
""",
    ),
    _recipe(
        "sentence-per-line-check",
        """
# Check AGENTS.md, README.md and docs/**/*.md stay one sentence per line
sentence-per-line-check:
    {{ repoutils }} check-sentence-per-line
""",
    ),
    _recipe(
        "links-check",
        """
# Check relative links in AGENTS.md, README.md and docs/**/*.md point at files and headings that exist
links-check:
    {{ repoutils }} check-links
""",
    ),
    _recipe(
        "doubled-spaces-check",
        """
# Check AGENTS.md, README.md and docs/**/*.md prose for doubled spaces between words
doubled-spaces-check:
    {{ repoutils }} check-doubled-spaces
""",
    ),
    _recipe(
        "doubled-spaces-fix",
        """
# Collapse doubled spaces between words in AGENTS.md, README.md and docs/**/*.md prose to one space
doubled-spaces-fix:
    {{ repoutils }} check-doubled-spaces --fix
""",
    ),
    _recipe(
        "prose-check",
        """
# Check AGENTS.md, README.md and docs/**/*.md prose for long, clause-heavy sentences, or too many short ones
prose-check:
    {{ repoutils }} check-prose
""",
    ),
    _recipe(
        "blame-ignore-revs-check",
        """
# Check that .git-blame-ignore-revs lists only full hashes of commits in the target's history (default: $BLAME_IGNORE_REVS_TARGET, else a PR's base, as a PR's own commits are lost when it's squash-merged, else HEAD)
blame-ignore-revs-check target="":
    {{ repoutils }} check-blame-ignore-revs {{ if target == "" { "" } else { quote(target) } }}
""",
    ),
    _recipe(
        "check-pins",
        """
# Check uv and just pins, action-ref consistency across workflows and local actions, and action versions against uv.lock (including Markdown files)
check-pins:
    {{ repoutils }} check-pins
""",
    ),
    _recipe(
        "pins-fix",
        """
# Update outdated action version references in Markdown files and local composite actions
pins-fix:
    {{ repoutils }} check-pins --fix
""",
    ),
    _recipe(
        "check-checkout-credentials",
        """
# Check that every actions/checkout step sets persist-credentials, so none keeps its token by default
check-checkout-credentials:
    {{ repoutils }} check-checkout-credentials
""",
    ),
    _recipe(
        "secrets-workflows-check",
        """
# Check that the workflows use exactly the secrets pyproject.toml lists
secrets-workflows-check:
    {{ repoutils }} secrets check-workflows
""",
    ),
    _recipe(
        "variables-workflows-check",
        """
# Check that the workflows use exactly the variables pyproject.toml lists
variables-workflows-check:
    {{ repoutils }} variables check-workflows
""",
    ),
    _recipe(
        "check-justfile",
        """
# Check that the justfile has the standard recipes, and that check, fix, ci and patch-coverage reach the standard ones
check-justfile:
    {{ repoutils }} check-justfile --just {{ quote(just_executable()) }} --justfile {{ quote(justfile()) }}
""",
    ),
    _recipe(
        "check-workflows",
        """
# Check that the project has the standard GitHub Actions workflows, with their names and the repoutils actions they use
check-workflows:
    {{ repoutils }} check-workflows
""",
    ),
    _recipe(
        "check-dependabot",
        """
# Check that .github/dependabot.yml has the standard updates, with their labels and ignores
check-dependabot:
    {{ repoutils }} check-dependabot
""",
    ),
    _recipe(
        "check-build-hooks",
        """
# Check that pyproject.toml enables and configures repoutils' hatchling build hooks
check-build-hooks:
    {{ repoutils }} check-build-hooks
""",
    ),
    _recipe(
        "check-repoutils-group",
        """
# Check that pyproject.toml has a repoutils dependency group, holding only repoutils, that dev includes
check-repoutils-group:
    {{ repoutils }} check-repoutils-group
""",
    ),
    _recipe(
        "check-labels",
        """
# Check that pyproject.toml defines the labels that a repoutils project needs
check-labels:
    {{ repoutils }} check-labels
""",
    ),
    _recipe(
        "check-agents-md",
        """
# Check that AGENTS.md is no larger than the 32 KiB that Codex reads
check-agents-md:
    {{ repoutils }} check-agents-md
""",
    ),
    _recipe(
        "secrets-export-test",
        """
# Check `secrets export` round-trips made-up secrets through age (on the PATH), also encrypting to the GitHub key given as USER/SHA256:FINGERPRINT
secrets-export-test $SECRETS_EXPORT_KEY='':
    {{ repoutils }} secrets export --self-test ${SECRETS_EXPORT_KEY:+--github-key "$SECRETS_EXPORT_KEY"}
""",
    ),
    _recipe(
        "github-settings-check",
        """
# Check the GitHub settings that pyproject.toml declares (labels, rulesets, environments, ...); needs an admin token, so CI doesn't run it
[positional-arguments]
github-settings-check *args:
    {{ repoutils }} github-settings check "$@"
""",
    ),
    _recipe(
        "github-settings-ensure",
        """
# Apply the GitHub settings that pyproject.toml declares, creating what's missing; needs an admin token
[positional-arguments]
github-settings-ensure *args:
    {{ repoutils }} github-settings ensure "$@"
""",
    ),
    _recipe(
        "inspect-secrets",
        """
# Run the Inspect Secrets workflow on the default branch and print what it found about each secret (token types, owners, expiry); needs a token with Actions write access
[positional-arguments]
inspect-secrets *args:
    {{ repoutils }} secrets inspect-remote "$@"
""",
    ),
    _recipe(
        "export-secrets",
        """
# Run the Export Secrets workflow on the default branch, decrypt its export with your SSH key, print it and delete the artifacts; needs a token with Actions write access
[positional-arguments]
export-secrets *args:
    {{ repoutils }} secrets export-remote "$@"
""",
    ),
    _recipe(
        "github-releases-check",
        """
# Report whether a pinned GitHub release has a newer release past its cooldown (not in check, as a new release would fail unrelated PRs)
[positional-arguments]
github-releases-check *args:
    {{ repoutils }} github-releases check "$@"
""",
        "github-releases",
    ),
    _recipe(
        "github-releases-bump",
        """
# Pin the newest release past its cooldown of each pinned GitHub release that has one (--pr: on a new branch, in a new PR, as bump-github-releases.yml does)
[positional-arguments]
github-releases-bump *args:
    {{ repoutils }} github-releases bump "$@"
""",
        "github-releases",
    ),
    _recipe(
        "lock-platforms-check",
        """
# Check that uv.lock only has wheels for supported OS/CPU combinations
lock-platforms-check:
    {{ repoutils }} check-lock-platforms
""",
    ),
    _recipe(
        "requirements-check",
        """
# Check that dependency minimums in pyproject.toml match uv.lock
requirements-check:
    {{ repoutils }} requirements-min-versions check
""",
    ),
    _recipe(
        "requirements-fix",
        """
# Rewrite dependency minimums in pyproject.toml to the versions in uv.lock, and re-lock, as uv.lock records them
requirements-fix:
    {{ repoutils }} requirements-min-versions fix
    uv lock
""",
    ),
    _aggregate(
        "check",
        "# Run all checks, without fixing anything or running tests",
        "lint fmt-check just-fmt-check mypy pyright duplicate-code-check lint-workflows actions-lock-check whitespace-check"
        " sentence-per-line-check links-check doubled-spaces-check prose-check blame-ignore-revs-check check-pins check-checkout-credentials"
        " secrets-workflows-check variables-workflows-check check-justfile check-workflows check-dependabot check-build-hooks"
        " check-repoutils-group check-labels check-agents-md lock-platforms-check"
        " requirements-check screenshots-dir-check templates-lint templates-fmt-check",
    ),
    _recipe(
        "actions-lock-check",
        """
# Check .github/workflows/actions.lock pins every action the workflows use, transitive ones included, to a commit that still verifies upstream (needs gh, logged in, with the github/gh-actions-lock extension)
actions-lock-check:
    gh actions-lock --verify
""",
    ),
    _recipe(
        "actions-lock",
        """
# Pin every action the workflows use in .github/workflows/actions.lock, relocking if verification fails (needs gh, logged in, with the github/gh-actions-lock extension)
actions-lock:
    {{ repoutils }} actions-lock
""",
        previous_bodies=(("gh actions-lock",),),
    ),
    _aggregate(
        "fix",
        "# Reformat code, autofix lint issues, sync dependency minimums, collapse doubled spaces in prose, update action references and update actions.lock",
        "fmt just-fmt templates-fmt lint-fix requirements-fix doubled-spaces-fix pins-fix actions-lock",
    ),
    _aggregate(
        "ci",
        "# Run everything CI's build, test and coverage jobs run (except the PR-only patch coverage),"
        " on this machine's Python and OS",
        "lock-check sync check coverage build smoke",
    ),
)

BY_NAME = {recipe.name: recipe for recipe in RECIPES}

# If `fix` reaches the first recipe of a pair, `check` must reach the second,
# so that whatever `just fix` fixes, `just check` checks.
FIX_CHECK_PAIRS = (
    ("fmt", "fmt-check"),
    ("just-fmt", "just-fmt-check"),
    ("lint-fix", "lint"),
    ("actions-lock", "actions-lock-check"),
    ("requirements-fix", "requirements-check"),
    ("doubled-spaces-fix", "doubled-spaces-check"),
    ("pins-fix", "check-pins"),
    ("templates-fmt", "templates-fmt-check"),
)


# The file that the blame-ignore-revs-check recipe checks, and that
# `repoutils git-config-setup` points `git blame` at.
IGNORE_REVS = ".git-blame-ignore-revs"

# The comment of the standard eager assignment, which repoutils' own justfile has too.
SETUP_COMMENT = """\
# Dummy assignment, so every recipe run sets up the repo's local Git config
# (see `repoutils git-config-setup`). `eager` makes just evaluate it even though
# nothing uses it, whether or not `set lazy` is on (casey/just#3759). It runs
# before any recipe, so its `uv run` must not update a stale uv.lock (`--frozen`
# and `--no-project` stop it), which `just lock-check` would then miss.
"""

# The standard eager assignment that runs `repoutils git-config-setup` before every recipe.
# It doesn't use the repoutils variable, as adding `--frozen` there would change
# the recipes that run it after relocking, such as requirements-fix.
SETUP = SETUP_COMMENT + "eager _ := shell('uv run --frozen --only-group repoutils repoutils git-config-setup')\n"
