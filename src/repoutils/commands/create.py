"""Make a new project that uses repoutils, in a new directory, ready for its
first push.

The directory's name is the project's name. Before it changes anything, the
command checks that the directory doesn't exist and its parent does, that the
name is a valid distribution name, that Git has `user.name` and `user.email`,
and that uv, just, and gh (logged in, with the gh-actions-lock extension) are
installed. It then runs `git init -b main`, writes the skeleton, locks it,
pins its actions, stages it, runs what `just ci` runs but `lock-check`, and
commits it on `main`. If a step fails, it leaves the directory as it is,
uncommitted, and exits 1.

It never creates the GitHub repository or changes GitHub's settings: it prints
the steps for that, in the order they must happen.

By default, the project depends on the latest release of repoutils on PyPI,
however the command itself was installed. With `--repoutils-from running`, it
depends on the repoutils that runs the command instead: a release from PyPI, a
dev build from TestPyPI, a build of a commit from that commit in Git, or a
checkout with uncommitted changes from its path. The templates always come from
the running repoutils, so the command warns when that isn't the release.

With `--django`, the project is a Django app with the djlint and screenshots
features, and its first lock leaves out releases from the last seven days, as
Dependabot's cooldown does after that.
"""

import argparse
import os
import re
import shlex
import shutil
import subprocess
import sys
import tomllib
import urllib.error
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from repoutils import build_info, justfile_standard, pypi_provenance, release_versions, skeleton
from repoutils.checkout import git_env
from repoutils.commands.requirements_min_versions import normalize_package_name
from repoutils.docstrings import summary

# Runs a command in a directory, capturing its output if capture is true, or
# else letting it print to the terminal.
Runner = Callable[[list[str], Path, bool], subprocess.CompletedProcess[str]]

# The variables a command the command runs mustn't see: PYTHONPATH, which the
# justfile's `repoutils` variable sets to repoutils' own src/, would run that
# copy instead of the new project's, and VIRTUAL_ENV and UV_PROJECT_ENVIRONMENT
# can name another project's environment, which `uv sync` would change.
_HIDDEN = ("PYTHONPATH", "VIRTUAL_ENV", "UV_PROJECT_ENVIRONMENT")
# The ci recipe's dependencies that run before the commit. lock-check is left
# out, as the command has just locked, and build and smoke run after the
# commit, as smoke compares the wheel's commit with the checkout's.
_AFTER_COMMIT = ("build", "smoke")
_SKIPPED = ("lock-check",)
_VERSION_RE = re.compile(r"\b(\d+(?:\.\d+)+)\b")
# How old a release must be for a Django project's first lock, as Dependabot's
# cooldown (in .github/dependabot.yml) then keeps it.
COOLDOWN = timedelta(days=7)
# Where the project gets repoutils from: the latest release on PyPI, or the
# repoutils that runs the command.
LATEST = "latest"
RUNNING = "running"
REPOUTILS_FROM = (LATEST, RUNNING)


def _run(args: list[str], cwd: Path, capture: bool) -> subprocess.CompletedProcess[str]:
    env = {name: value for name, value in git_env().items() if name not in _HIDDEN}
    return subprocess.run(args, cwd=cwd, env=env, capture_output=capture, text=True, check=False)


class CreateError(Exception):
    """The command can't make the project, or a step failed."""


class CommittedError(CreateError):
    """A step after the commit failed, and so did taking the commit back."""


@dataclass(frozen=True)
class Request:
    """What the command line asks for, but the project's name, which is the directory's."""

    directory: Path
    # The kind, or None for an app if django is true and a library if not.
    kind: str | None = None
    features: frozenset[str] = frozenset()
    license: str = skeleton.DEFAULT_LICENSE
    description: str = skeleton.DESCRIPTION
    # The oldest Python, as a minor version of 3, or None for the default.
    python: int | None = None
    # The GitHub user or organization, or None for gh's user.
    owner: str | None = None
    repoutils_from: str = LATEST
    # Whether to make a Django project, which is an app with skeleton.DJANGO_FEATURES.
    django: bool = False


def source(info: build_info.BuildInfo) -> skeleton.RepoutilsSource:
    """Where a new project can get the repoutils that info describes."""
    if info.version is None:
        raise CreateError("can't tell which version of repoutils this is, so a new project can't depend on it")
    if info.commit is None:
        raise CreateError(f"repoutils {info.version} records no commit, so a new project can't reference its actions")
    # A checkout's uncommitted changes are on no index, even for a dev version.
    if info.dirty and info.checkout is not None:
        return skeleton.RepoutilsSource("path", info.version, info.commit, info.checkout)
    if release_versions.is_dev(info.version):
        return skeleton.RepoutilsSource("testpypi", info.version, info.commit)
    if info.dirty:
        raise CreateError(
            f"repoutils {info.version} was built with uncommitted changes, so no index or commit has it:"
            " run the command from the checkout instead"
        )
    if build_info.is_release(info):
        return skeleton.RepoutilsSource("pypi", info.version)
    return skeleton.RepoutilsSource("git", info.version, info.commit)


def latest_release(index: str = pypi_provenance.PYPI_URL) -> str:
    """The latest release of repoutils on the index at the URL index, raising
    CreateError if it can't be found. A yanked release, or a dev version, doesn't count."""
    url = f"{index}/pypi/repoutils/json"
    name = pypi_provenance.index_name(index)
    try:
        project = pypi_provenance.get_json(url)
    except urllib.error.HTTPError as error:
        error.close()
        raise CreateError(
            f"can't find the latest release of repoutils: {name} answered HTTP {error.code} for {url}"
        ) from None
    except (OSError, ValueError) as error:
        raise CreateError(f"can't find the latest release of repoutils from {url}: {error}") from error
    releases = project.get("releases") if isinstance(project, dict) else None
    versions = [
        version
        for version, files in (releases.items() if isinstance(releases, dict) else ())
        if release_versions.is_release(version)
        and isinstance(files, list)
        and any(isinstance(file, dict) and not file.get("yanked") for file in files)
    ]
    if not versions:
        raise CreateError(f"{name} has no release of repoutils ({url})")
    return str(max(versions, key=release_versions.release_key))


def template_note(info: build_info.BuildInfo, release: str) -> str | None:
    """A warning that the running repoutils' templates may not match release,
    the latest release, which the project gets, or None if it's that release."""
    running = build_info.short(info)
    latest = release_versions.release_key(release)
    try:
        running_key = release_versions.release_key(info.version or "")
    except ValueError:
        # A version that can't be compared counts as newer, as it can't be the release.
        running_key = None
    if running_key is not None and running_key < latest:
        return (
            f"The project gets repoutils {release}, the latest release, but the templates come from {running},"
            f" which is older, so {release}'s checks may require what they lack."
            " Run the latest create instead, such as with `uvx repoutils@latest create`."
        )
    if running_key != latest or build_info.is_release(info) is not True:
        return (
            f"The project gets repoutils {release}, the latest release, but the templates come from {running},"
            f" which is newer, so they may use what {release} lacks. `just ci` finds that in commands and recipes,"
            " but not in workflows or composite actions, which only shows on GitHub."
            f" Give --repoutils-from {RUNNING} to get the running repoutils instead."
        )
    return None


def _output(runner: Runner, args: list[str], cwd: Path) -> str | None:
    """What args prints, stripped, or None if it fails."""
    result = runner(args, cwd, True)
    return result.stdout.strip() if result.returncode == 0 else None


def _at_least(runner: Runner, tool: str, minimum: str, cwd: Path) -> str | None:
    """Why tool's version is older than minimum, if it is or can't be told."""
    printed = _output(runner, [tool, "--version"], cwd)
    match = _VERSION_RE.search(printed or "")
    if match is None:
        return f"`{tool} --version` gave no version"
    found = tuple(int(part) for part in match[1].split("."))
    if found < tuple(int(part) for part in minimum.split(".")):
        return f"{tool} is {match[1]}, but a new project needs {minimum} or later"
    return None


def prerequisites(runner: Runner, cwd: Path, pins: skeleton.Pins) -> tuple[str, str]:
    """Git's user.name and user.email, raising CreateError with every missing prerequisite."""
    problems: list[str] = []
    missing = [tool for tool in ("git", "uv", "just", "gh") if shutil.which(tool) is None]
    problems += [f"{tool} isn't installed, or isn't on PATH" for tool in missing]
    identity = ("", "")
    if "git" not in missing:
        name = _output(runner, ["git", "config", "user.name"], cwd)
        email = _output(runner, ["git", "config", "user.email"], cwd)
        problems += [
            f"Git has no {key}: set it with `git config --global {key} ...`"
            for key, value in (("user.name", name), ("user.email", email))
            if not value
        ]
        identity = (name or "", email or "")
    for tool, minimum in (("uv", pins.uv), ("just", pins.just)):
        if tool not in missing and (problem := _at_least(runner, tool, minimum, cwd)) is not None:
            problems.append(problem)
    if "gh" not in missing:
        if runner(["gh", "auth", "status"], cwd, True).returncode != 0:
            problems.append("gh isn't logged in to GitHub: run `gh auth login`")
        extensions = _output(runner, ["gh", "extension", "list"], cwd)
        if extensions is None or "actions-lock" not in extensions:
            problems.append("gh has no gh-actions-lock extension: run `gh extension install github/gh-actions-lock`")
    if problems:
        raise CreateError("can't make the project:\n" + "\n".join(f"- {problem}" for problem in problems))
    return identity


def check_directory(directory: Path) -> None:
    """Raise CreateError if directory exists."""
    if os.path.lexists(directory):
        raise CreateError(f"{directory} already exists")


def ci_recipes(features: frozenset[str]) -> tuple[list[str], list[str]]:
    """The ci recipe's dependencies in a project with features, but
    `lock-check`: those that run before the commit, and those after it."""
    ci = next(recipe for recipe in justfile_standard.RECIPES if recipe.name == "ci")
    included = {
        recipe.name for recipe in justfile_standard.RECIPES if recipe.feature is None or recipe.feature in features
    }
    recipes = [name for name in ci.dependencies if name in included and name not in _SKIPPED]
    return [name for name in recipes if name not in _AFTER_COMMIT], [name for name in recipes if name in _AFTER_COMMIT]


def _step(runner: Runner, args: list[str], directory: Path) -> None:
    print(f"$ {shlex.join(args)}")
    code = runner(args, directory, False).returncode
    if code != 0:
        raise CreateError(f"`{shlex.join(args)}` failed with exit code {code}")


def dependency_closure(lock: str, roots: Iterable[str]) -> set[str]:
    """The packages in the uv.lock text lock that roots need, roots included,
    by their normalized names, following every extra."""
    packages: dict[str, dict[str, Any]] = {
        normalize_package_name(package["name"]): package for package in tomllib.loads(lock).get("package", [])
    }
    found: set[str] = set()
    pending = [normalize_package_name(root) for root in roots]
    while pending:
        name = pending.pop()
        if name in found or name not in packages:
            continue
        found.add(name)
        package = packages[name]
        dependencies: list[dict[str, Any]] = list(package.get("dependencies", []))
        for extra in package.get("optional-dependencies", {}).values():
            dependencies += extra
        pending += [normalize_package_name(dependency["name"]) for dependency in dependencies]
    return found


def cooldown_lock(lock: str, now: datetime) -> list[str]:
    """The `uv lock` that leaves out releases uploaded in the COOLDOWN before
    now, given the project's lock without that.

    The cutoff doesn't apply to repoutils, which the project's actions need at
    its version, or to the dev tools whose minimums come from repoutils' own
    lock and what they need: repoutils' own Dependabot has already waited for
    them, and the cutoff could put them under those minimums.
    """
    stamp = now.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    cutoff = (now - COOLDOWN).astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    args = ["uv", "lock", "--exclude-newer", cutoff]
    for package in sorted(dependency_closure(lock, ("repoutils", *skeleton.DEV_PACKAGES))):
        args += ["--exclude-newer-package", f"{package}={stamp}"]
    return args


def build(
    directory: Path,
    options: skeleton.Options,
    rendered: dict[str, str],
    runner: Runner,
    now: datetime | None = None,
) -> None:
    """Make the project in directory, which mustn't exist, and commit it on
    main, with now (default: the time) as the time for a Django project's cooldown."""
    before, after = ci_recipes(options.features)
    directory.mkdir()
    _step(runner, ["git", "init", "-q", "-b", "main"], directory)
    # A Git template's HEAD can override -b.
    _step(runner, ["git", "symbolic-ref", "HEAD", "refs/heads/main"], directory)
    print(f"Writing {len(rendered) + 1} files")
    skeleton.write(directory, rendered)
    version = options.repoutils.version
    # The actions are at this version's ref, so lock it rather than a newer one
    # that the project's `>=` minimum allows.
    _step(runner, ["uv", "lock", "--upgrade-package", f"repoutils=={version}"], directory)
    if options.django:
        lock = (directory / "uv.lock").read_text(encoding="utf-8")
        _step(runner, cooldown_lock(lock, datetime.now(UTC) if now is None else now), directory)
        # uv.lock records the cutoff, which Dependabot's cooldown replaces, so
        # lock again without it. uv keeps the locked versions.
        _step(runner, ["uv", "lock"], directory)
    # PyPI may have newer dev tools than repoutils' own lock, whose minimums
    # the template has, and requirements-check fails until they move.
    _step(runner, ["just", "requirements-fix"], directory)
    _step(runner, ["just", "actions-lock"], directory)
    _step(runner, ["git", "add", "-A"], directory)
    # The user's global excludes file can ignore one of the project's own files, such as uv.lock.
    files = [*rendered, skeleton.CLAUDE_MD, "uv.lock", ".github/workflows/actions.lock"]
    _step(runner, ["git", "add", "-f", "--", *sorted(files)], directory)
    _step(runner, ["just", *before], directory)
    identity = ["-c", f"user.name={options.author_name}", "-c", f"user.email={options.author_email}"]
    message = f"Create {options.name} with repoutils {version}"
    _step(runner, ["git", *identity, "commit", "-q", "-m", message], directory)
    if after:
        try:
            _step(runner, ["just", *after], directory)
        except BaseException:
            # Take the commit back, keeping its files staged, so that a failed
            # (or interrupted) project is never committed.
            if runner(["git", "update-ref", "-d", "HEAD"], directory, False).returncode != 0:
                raise CommittedError(
                    f"`just {' '.join(after)}` failed, and so did `git update-ref -d HEAD`,"
                    f" so {directory} still has the commit"
                ) from None
            raise


def next_steps(options: skeleton.Options, directory: Path) -> list[str]:
    """What to do on GitHub, in order."""
    repository = f"{options.owner}/{options.name}"
    quoted = shlex.quote(str(directory))
    steps = [
        f"Create the GitHub repository {repository} and push main, so that the first pull request's base has a"
        f" coverage status, such as with `gh repo create {repository} --source {quoted} --push`"
        " and `--public` or `--private`.",
        f"In {quoted}, run `just github-settings-ensure` to create the environments, rulesets, labels and deploy"
        " keys, and to change the repository, security and Actions settings.",
        "Set the secrets and variables that its pyproject.toml's [tool.repoutils.secrets] and"
        " [tool.repoutils.variables] list, and run `just github-settings-check` to find any that are missing.",
    ]
    if skeleton.PYPI_PUBLICATION in options.features:
        steps.append(
            f"Add {repository}'s publish-pypi.yml as a trusted publisher of {options.name}, with the environment"
            " pypi on PyPI, and testpypi on TestPyPI."
        )
    # `downstream bump` moves a project to a release, from a release, or from a
    # dev build or a commit that the release contains, but never from a path.
    if options.repoutils.kind != "path":
        steps.append(
            f"Ask the maintainers of {skeleton.REPOSITORY} to add {repository} to its DOWNSTREAM_REPOS variable,"
            " so that its releases open pull requests that bump the project."
        )
    # Last, as the release needs the deploy key, the environments and the
    # trusted publishers.
    if skeleton.PYPI_PUBLICATION in options.features:
        steps.append(
            "main stays unreleased at version 0.0.0, which the release job skips, until the first version bump."
            " To make the first release, run the Bump Version workflow (patch gives 0.0.1, and minor 0.1.0),"
            " and merge its pull request, which tags the version and publishes it."
        )
    return [f"{number}. {step}" for number, step in enumerate(steps, 1)]


def source_note(source: skeleton.RepoutilsSource) -> str | None:
    """A warning about where the project gets repoutils from, if it isn't a release."""
    if source.kind == "path":
        return (
            f"The project gets repoutils from {source.path}, which only this machine has, so its CI can't run:"
            " it's for trying out the checkout's changes. Make a project to push from a release or a pushed commit."
        )
    if source.kind != "pypi":
        return (
            f"The project gets repoutils {source.version} from {source.kind}, not a release."
            f" `downstream bump` moves it to the first release whose tag contains {source.commit}."
        )
    return None


def resolve(directory: Path) -> Path:
    """The directory's real absolute path, with no `..` or links in its parent.

    The directory doesn't exist yet, so this resolves its parent and joins its
    name. Unlike `os.path.normpath`, resolving can't take `..` after a link to
    the wrong place. Raise CreateError unless the parent is a directory, before
    resolving, which would drop a missing directory or a file followed by `..`.
    """
    directory = directory.absolute()
    if not directory.parent.is_dir():
        raise CreateError(f"{directory.parent} isn't a directory")
    if directory.name == "..":
        return directory.resolve()
    return directory.parent.resolve() / directory.name


def main(
    request: Request,
    runner: Runner = _run,
    info: build_info.BuildInfo | None = None,
    now: datetime | None = None,
) -> int:
    try:
        directory = resolve(request.directory)
        check_directory(directory)
        skeleton.module_name(directory.name)
        pins = skeleton.read_pins()
        author_name, author_email = prerequisites(runner, directory.parent, pins)
        owner = request.owner or _output(runner, ["gh", "api", "user", "--jq", ".login"], directory.parent)
        if not owner:
            raise CreateError("can't find gh's user: give the owner with --owner")
        info = build_info.read() if info is None else info
        if request.repoutils_from == RUNNING:
            repoutils, note = source(info), None
        else:
            release = latest_release()
            repoutils, note = skeleton.RepoutilsSource("pypi", release), template_note(info, release)
        options = skeleton.Options(
            name=directory.name,
            owner=owner,
            repoutils=repoutils,
            kind=request.kind or (skeleton.APP if request.django else skeleton.LIBRARY),
            features=request.features | (skeleton.DJANGO_FEATURES if request.django else frozenset()),
            license=request.license,
            description=request.description,
            python=request.python,
            author_name=author_name,
            author_email=author_email,
            django=request.django,
        )
        rendered = skeleton.render(options, pins)
    except (CreateError, ValueError) as error:
        print(f"repoutils create: {error}", file=sys.stderr)
        return 1
    if note is not None:
        print(f"repoutils create: warning: {note}", file=sys.stderr)
    try:
        build(directory, options, rendered, runner, now)
    except CommittedError as error:
        print(f"repoutils create: {error}", file=sys.stderr)
        return 1
    except CreateError as error:
        print(f"repoutils create: {error}, so {directory} is left as it is, uncommitted", file=sys.stderr)
        return 1
    print(
        f"\nMade {options.name} in {directory}, with repoutils {options.repoutils.version}"
        f" from {options.repoutils.kind}. Next, on GitHub:\n"
    )
    print("\n".join(next_steps(options, directory)))
    for warning in (source_note(options.repoutils), note):
        if warning is not None:
            print(f"\n{warning}")
    return 0


def _python(value: str) -> int:
    match = re.fullmatch(r"3\.(\d+)", value)
    if match is None:
        raise argparse.ArgumentTypeError(f"{value!r} isn't a Python version of the form 3.N")
    return int(match[1])


def run(argv: Sequence[str]) -> int:
    parser = argparse.ArgumentParser(prog="repoutils create", description=summary(__doc__))
    parser.add_argument("directory", type=Path, help="the new project's directory, which mustn't exist yet")
    parser.add_argument(
        "--kind",
        choices=skeleton.KINDS,
        help=f"an app has a command, in [project.scripts] and __main__.py (default: {skeleton.LIBRARY}, or with"
        f" --django, {skeleton.APP})",
    )
    for feature, text in (
        (skeleton.PYPI_PUBLICATION, "build the project, and publish it to TestPyPI and PyPI"),
        (skeleton.SCREENSHOTS, "take screenshots and post them to pull requests, with a placeholder script"),
        (skeleton.DJLINT, "lint and format templates with djLint"),
    ):
        parser.add_argument(f"--{feature}", action="store_true", help=f"{text} (the {feature} feature)")
    parser.add_argument(
        "--django",
        action="store_true",
        help=f"make a Django project, which is an {skeleton.APP} with the"
        f" {' and '.join(sorted(skeleton.DJANGO_FEATURES))} features",
    )
    parser.add_argument(
        "--license", choices=skeleton.LICENSES, default=skeleton.DEFAULT_LICENSE, help="(default: %(default)s)"
    )
    parser.add_argument(
        "--description", default=skeleton.DESCRIPTION, help="a one-line description (default: a placeholder)"
    )
    parser.add_argument(
        "--python",
        type=_python,
        help="the oldest Python the project supports, such as 3.13 (default: the minor version before the latest)",
    )
    parser.add_argument("--owner", help="the GitHub user or organization of the repository (default: gh's user)")
    parser.add_argument(
        "--repoutils-from",
        choices=REPOUTILS_FROM,
        default=LATEST,
        help="get the latest release of repoutils from PyPI, or the repoutils that runs this command"
        " (default: %(default)s; the templates always come from the running repoutils)",
    )
    args = parser.parse_args(argv)
    if args.django and args.kind not in (None, skeleton.APP):
        parser.error(f"--django makes an {skeleton.APP}, so it can't have --kind {args.kind}")
    features = frozenset(feature for feature in skeleton.FEATURES if getattr(args, feature.replace("-", "_")))
    return main(
        Request(
            args.directory,
            args.kind,
            features,
            args.license,
            args.description,
            args.python,
            args.owner,
            args.repoutils_from,
            args.django,
        )
    )
