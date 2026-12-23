"""Check that ``pyproject.toml`` has a ``repoutils`` dependency group, included in ``dev``.

The standard recipes, the standard justfile's eager ``git-config-setup`` line
and the standard workflows run repoutils with ``uv run --only-group
repoutils``, which fails without that group. This fails unless:

- ``[dependency-groups] repoutils`` has exactly one entry, a requirement on the
  ``repoutils`` package, with any version specifier. Nothing else belongs in
  the group, as CI jobs that hold write-capable tokens install only it.
- ``[dependency-groups] dev`` includes it with ``{ include-group = "repoutils" }``.

On failure, it prints the TOML it expects, ready to paste. It passes without
checking in repoutils itself (``[project] name = "repoutils"``), which runs
from ``src/`` and has no such group.

With ``--exit-zero``, it reports what breaks the rules but exits 0. It still
exits 1 if ``pyproject.toml`` can't be read or parsed.
"""

import argparse
import json
import re
import sys
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path
from typing import Any

from repoutils import config
from repoutils.commands.requirements_min_versions import normalize_package_name
from repoutils.docstrings import summary

GROUP = "repoutils"
DEV = "dev"
PACKAGE = "repoutils"
INCLUDE = {"include-group": GROUP}
DOCS = "https://github.com/sjktools/repoutils/blob/main/docs/checks.md#repoutils-dependency-group"

# The distribution name at the start of a requirement (PEP 508).
_NAME_RE = re.compile(r"^\s*([A-Za-z0-9](?:[A-Za-z0-9._-]*[A-Za-z0-9])?)")


def _requirement_name(entry: object) -> str | None:
    """The normalized name entry requires, if it's a requirement string."""
    if not isinstance(entry, str):
        return None
    match = _NAME_RE.match(entry)
    return normalize_package_name(match[1]) if match else None


def _is_repoutils(entry: object) -> bool:
    return _requirement_name(entry) == PACKAGE


def _includes_group(entry: object) -> bool:
    return entry == INCLUDE


def problems(pyproject: dict[str, Any]) -> list[str]:
    """What in pyproject breaks the rules for the repoutils dependency group."""
    groups = pyproject.get("dependency-groups")
    if groups is None:
        return ["`[dependency-groups]` is missing."]
    if not isinstance(groups, dict):
        return ["`[dependency-groups]` isn't a table."]
    found: list[str] = []
    group = groups.get(GROUP)
    if group is None:
        found.append(f"`[dependency-groups] {GROUP}` is missing.")
    elif not isinstance(group, list):
        found.append(f"`[dependency-groups] {GROUP}` isn't a list.")
    else:
        others = [entry for entry in group if not _is_repoutils(entry)]
        if len(group) - len(others) != 1:
            found.append(
                f"`[dependency-groups] {GROUP}` must have exactly one requirement on `{PACKAGE}`,"
                f" not {len(group) - len(others)}."
            )
        if others:
            listed = ", ".join(f"`{_toml(entry)}`" for entry in others)
            found.append(
                f"`[dependency-groups] {GROUP}` must hold only `{PACKAGE}`, as CI jobs that hold"
                f" write-capable tokens install only it, but it also has {listed}."
            )
    dev = groups.get(DEV)
    if dev is None:
        found.append(f'`[dependency-groups] {DEV}` is missing; it must include `{{ include-group = "{GROUP}" }}`.')
    elif not isinstance(dev, list):
        found.append(f"`[dependency-groups] {DEV}` isn't a list.")
    elif not any(_includes_group(entry) for entry in dev):
        found.append(f'`[dependency-groups] {DEV}` doesn\'t include `{{ include-group = "{GROUP}" }}`.')
    return found


def _toml(value: object) -> str:
    """value as an inline TOML value, for the entries of a dependency group."""
    if isinstance(value, dict):
        items = ", ".join(f"{_toml_key(str(key))} = {_toml(item)}" for key, item in value.items())
        return f"{{ {items} }}" if items else "{}"
    if isinstance(value, list):
        return "[" + ", ".join(_toml(item) for item in value) + "]"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return repr(value)
    # A JSON string is a TOML basic string.
    return json.dumps(str(value), ensure_ascii=False)


def _toml_key(key: str) -> str:
    return key if re.fullmatch(r"[A-Za-z0-9_-]+", key) else json.dumps(key, ensure_ascii=False)


def _installed_version() -> str:
    try:
        return version(PACKAGE)
    except PackageNotFoundError:
        return "X.Y.Z"


def expected(pyproject: dict[str, Any], installed: str) -> str:
    """The [dependency-groups] TOML that passes, keeping what pyproject has
    where it can: its requirement on repoutils, and dev's other entries."""
    groups = pyproject.get("dependency-groups")
    groups = groups if isinstance(groups, dict) else {}
    lists = [value for value in (groups.get(GROUP), groups.get(DEV)) if isinstance(value, list)]
    requirement = next(
        (entry for entries in lists for entry in entries if _is_repoutils(entry)), f"{PACKAGE}>={installed}"
    )
    dev = groups.get(DEV)
    rest = (
        [entry for entry in dev if not _is_repoutils(entry) and not _includes_group(entry)]
        if isinstance(dev, list)
        else []
    )
    lines = ["[dependency-groups]", f"{GROUP} = [{_toml(requirement)}]", f"{DEV} = ["]
    lines += [f"    {_toml(entry)}," for entry in [INCLUDE, *rest]]
    lines.append("]")
    return "\n".join(lines)


def main(exit_zero: bool = False, root: Path = Path(), installed: str | None = None) -> int:
    path = root / config.PYPROJECT
    try:
        pyproject = config.read_pyproject(path)
    except OSError as error:
        print(f"repoutils check-repoutils-group: {error}", file=sys.stderr)
        return 1
    project = pyproject.get("project")
    name = project.get("name") if isinstance(project, dict) else None
    if isinstance(name, str) and normalize_package_name(name) == PACKAGE:
        print(f"This is `{PACKAGE}` itself, which runs from `src/` and needs no `{GROUP}` dependency group.")
        return 0
    found = problems(pyproject)
    if not found:
        print(f"`{config.PYPROJECT}` has the `{GROUP}` dependency group, included in `{DEV}`.")
        return 0
    print(f"`{config.PYPROJECT}` has dependency-group problems:")
    for problem in found:
        print(f"- {problem}")
    print("\nIt needs these dependency groups (with any other groups it has):\n")
    print(expected(pyproject, installed or _installed_version()))
    print(f"\nSee {DOCS}.")
    return 0 if exit_zero else 1


def run(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(prog="repoutils check-repoutils-group", description=summary(__doc__))
    parser.add_argument(
        "--exit-zero",
        action="store_true",
        help="report, but exit 0 even if pyproject.toml breaks the rules (not if it can't be read)",
    )
    args = parser.parse_args(argv)
    return main(args.exit_zero)
