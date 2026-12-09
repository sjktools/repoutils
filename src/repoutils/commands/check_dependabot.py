"""Check that ``.github/dependabot.yml`` has the updates and settings that a repoutils project needs.

It reads ``.github/dependabot.yml`` (or ``.github/dependabot.yaml``) in the
current directory, without a YAML parser, and checks that:

- it has a ``github-actions`` update and a ``uv`` update, and a ``docker``
  update if Git tracks a file named ``Dockerfile*`` in any directory.
- every update applies each of the required labels, which are ``dependencies``
  and ``type:maintenance`` unless ``[tool.repoutils.dependabot] labels`` lists
  others. Each required label must be one that ``[[tool.repoutils.labels]]``
  defines, or the command can't tell the labels are right, and exits 1.
- each ``uv`` update ignores ``repoutils``, and each ``github-actions`` update
  ignores ``sjktools/repoutils*``, as ``downstream bump`` bumps the package
  and its actions together.
- each ``docker`` update ignores ``astral-sh/uv``, as the uv image's tag must
  match the project's uv, which Bump uv bumps.
- each update that covers more than one directory (``directories`` lists more
  than one, or a glob) has one group, whose only setting is
  ``group-by: dependency-name``. Without it, Dependabot opens a pull request
  for each directory, so the directories use different versions of a
  dependency until every one of those pull requests merges. Another group, or
  another setting such as ``patterns``, could take some dependencies out of
  it, as Dependabot puts a dependency in the first group that matches.

An ignore counts only if it names the dependency exactly and ignores all of
its updates, with no ``versions`` or ``update-types``. The command checks
nothing else, such as schedules, cooldowns or directories, as each project
chooses its own.

With ``--exit-zero``, it reports what breaks the standard but exits 0. It
still exits 1 if it can't read the file or list the tracked files, or if a
setting is bad.
"""

import argparse
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

from repoutils import config
from repoutils.block_yaml import Node, YamlError, parse
from repoutils.checkout import git_env
from repoutils.commands.labels import TABLE as LABELS_TABLE
from repoutils.commands.labels import load_labels
from repoutils.docstrings import summary

WHERE = "[tool.repoutils.dependabot]"
FILES = (".github/dependabot.yml", ".github/dependabot.yaml")
DEFAULT_LABELS = ("dependencies", "type:maintenance")
DOCKER = "docker"
DOCS = "https://github.com/sjktools/repoutils/blob/main/docs/dependabot.md#checking-the-dependabot-configuration"


@dataclass(frozen=True)
class Ecosystem:
    name: str
    # The dependency that each of its updates must ignore.
    ignore: str
    # Why it must ignore it, for the report.
    why: str


ECOSYSTEMS = (
    Ecosystem(
        "github-actions",
        "sjktools/repoutils*",
        "`downstream bump` moves repoutils' actions with the package",
    ),
    Ecosystem("uv", "repoutils", "`downstream bump` bumps the package with its actions"),
    Ecosystem(DOCKER, "astral-sh/uv", "Bump uv bumps the uv image with the project's uv"),
)


def labels(root: Path = Path()) -> list[str]:
    """The labels every update must apply (``labels``, default DEFAULT_LABELS), each of which
    ``[[tool.repoutils.labels]]`` must define; raises config.ConfigError if not."""
    table = config.section("dependabot", root)
    required = config.string_list(table, "labels", list(DEFAULT_LABELS), WHERE)
    if not required or not all(label.strip() for label in required):
        raise config.ConfigError(f"{WHERE} labels must list at least one label, and no empty one")
    defined = {label.name.casefold() for label in load_labels(root)}
    undefined = [label for label in required if label.casefold() not in defined]
    if undefined:
        listed = ", ".join(map(repr, undefined))
        one = len(undefined) == 1
        are, them = ("isn't", "it") if one else ("aren't", "them")
        if "labels" in table:
            raise config.ConfigError(
                f"{WHERE} labels has {listed}, which {are} defined in {LABELS_TABLE}:"
                f" define {them} there, or change {WHERE} labels"
            )
        raise config.ConfigError(
            f"Dependabot's standard labels {listed} {are} defined in {LABELS_TABLE}:"
            f" define {them} there, or list labels that it defines in {WHERE} labels"
        )
    return required


def dockerfiles(root: Path = Path()) -> list[str]:
    """The files Git tracks under root whose names start with ``Dockerfile``.
    Raises OSError or subprocess.CalledProcessError if Git can't list them."""
    output = subprocess.run(
        ["git", "ls-files", "-z"], cwd=root, env=git_env(), check=True, capture_output=True
    ).stdout.decode("utf-8", "surrogateescape")
    return [path for path in output.split("\0") if PurePosixPath(path).name.startswith("Dockerfile")]


def _where(update: dict[str, Node]) -> str:
    """The update, as the report names it."""
    directories = update.get("directories")
    if isinstance(directories, list):
        shown = ", ".join(f"`{directory}`" for directory in directories if isinstance(directory, str))
    else:
        directory = update.get("directory")
        shown = f"`{directory}`" if isinstance(directory, str) else ""
    ecosystem = update.get("package-ecosystem")
    return f"The `{ecosystem}` update" + (f" for {shown}" if shown else "")


def _ignore_problem(update: dict[str, Node], ecosystem: Ecosystem) -> str | None:
    entries = update.get("ignore")
    matches = [
        entry
        for entry in (entries if isinstance(entries, list) else [])
        if isinstance(entry, dict) and entry.get("dependency-name") == ecosystem.ignore
    ]
    if any(not ({"versions", "update-types"} & set(entry)) for entry in matches):
        return None
    name = f"`{ecosystem.ignore}`"
    if matches:
        return (
            f"{_where(update)} ignores only some updates of {name}, with `versions` or `update-types`,"
            f" but must ignore all of them, as {ecosystem.why}."
        )
    return f"{_where(update)} doesn't ignore {name}, as {ecosystem.why}."


def _several_directories(update: dict[str, Node]) -> bool:
    """Whether the update covers more than one directory."""
    directories = update.get("directories")
    if not isinstance(directories, list):
        return False
    return len(directories) > 1 or any(
        isinstance(directory, str) and any(char in directory for char in "*?[") for directory in directories
    )


def _group_problem(update: dict[str, Node]) -> str | None:
    if not _several_directories(update):
        return None
    groups = update.get("groups")
    if isinstance(groups, dict) and list(groups.values()) == [{"group-by": "dependency-name"}]:
        return None
    return (
        f"{_where(update)} must have one group, whose only setting is `group-by: dependency-name`,"
        " or Dependabot can open a pull request for each directory that a bump changes."
    )


def problems(document: Node, required_labels: list[str], dockerfiles: list[str]) -> list[str]:
    """What in the parsed Dependabot config breaks the standard."""
    updates = document.get("updates") if isinstance(document, dict) else None
    if not isinstance(updates, list):
        return ["It has no `updates` list."]
    found: list[str] = []
    seen: set[str] = set()
    by_name = {ecosystem.name: ecosystem for ecosystem in ECOSYSTEMS}
    for number, update in enumerate(updates, 1):
        name = update.get("package-ecosystem") if isinstance(update, dict) else None
        if not isinstance(update, dict) or not isinstance(name, str):
            found.append(f"Update {number} has no `package-ecosystem`.")
            continue
        seen.add(name)
        applied = update.get("labels")
        applied_names = {
            label.casefold() for label in (applied if isinstance(applied, list) else []) if isinstance(label, str)
        }
        missing = [label for label in required_labels if label.casefold() not in applied_names]
        if missing:
            listed = ", ".join(f"`{label}`" for label in missing)
            found.append(f"{_where(update)} doesn't apply the label{'s' if len(missing) > 1 else ''} {listed}.")
        standard = by_name.get(name)
        if standard is not None:
            problem = _ignore_problem(update, standard)
            if problem:
                found.append(problem)
        problem = _group_problem(update)
        if problem:
            found.append(problem)
    for ecosystem in ECOSYSTEMS:
        if ecosystem.name in seen:
            continue
        if ecosystem.name != DOCKER:
            found.append(f"It has no `{ecosystem.name}` update.")
        elif dockerfiles:
            more = f" (and {len(dockerfiles) - 1} more)" if len(dockerfiles) > 1 else ""
            found.append(f"It has no `{DOCKER}` update, which `{dockerfiles[0]}`{more} needs.")
    return found


def main(exit_zero: bool = False, root: Path = Path()) -> int:
    required = labels(root)
    path = next((root / file for file in FILES if (root / file).is_file()), None)
    try:
        docker = dockerfiles(root)
        document = parse(path.read_text(encoding="utf-8")) if path else None
    except subprocess.CalledProcessError as error:
        detail = error.stderr.decode("utf-8", "replace").strip() if error.stderr else str(error)
        print(f"repoutils check-dependabot: git ls-files failed: {detail}", file=sys.stderr)
        return 1
    except (OSError, UnicodeDecodeError) as error:
        print(f"repoutils check-dependabot: {error}", file=sys.stderr)
        return 1
    except YamlError as error:
        print(f"repoutils check-dependabot: {path}: {error}", file=sys.stderr)
        return 1
    if path is None:
        found = [f"There's no `{FILES[0]}`."]
        shown = FILES[0]
    else:
        found = problems(document, required, docker)
        shown = path.relative_to(root).as_posix()
    if not found:
        print(f"`{shown}` has the standard updates, labels, ignores and groups.")
        return 0
    print(f"`{shown}` breaks the standard:")
    for problem in found:
        print(f"- {problem}")
    print(f"\nSee {DOCS} for what the standard needs.")
    return 0 if exit_zero else 1


def run(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(prog="repoutils check-dependabot", description=summary(__doc__))
    parser.add_argument(
        "--exit-zero",
        action="store_true",
        help="report, but exit 0 even if the config breaks the standard (not if it can't be read)",
    )
    args = parser.parse_args(argv)
    return main(args.exit_zero)
