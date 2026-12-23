"""Check that ``pyproject.toml`` has a ``repoutils`` dependency group, included in ``dev``.

The standard justfile's eager ``git-config-setup`` line runs repoutils with
``uv run --frozen --only-group repoutils`` before any recipe, so ``just`` fails
without that group, and so does every workflow that runs ``just``. This fails
unless:

- ``[dependency-groups] repoutils`` has exactly one entry, a requirement on the
  ``repoutils`` package, with any version specifier. Nothing else belongs in
  the group, as CI jobs that hold write-capable tokens install only it.
- ``[dependency-groups] dev`` includes it with ``{ include-group = "repoutils" }``.

When a rule fails, it prints the TOML it expects, ready to paste. It passes without
checking in repoutils itself (``[project] name = "repoutils"``), which runs
from ``src/`` and has no such group.

With ``--exit-zero``, it reports what breaks the rules but exits 0. It still
exits 1 if ``pyproject.toml`` can't be read or parsed.
"""

import argparse
import re
import sys
from pathlib import Path
from typing import Any

from repoutils import build_info, config
from repoutils.commands.requirements_min_versions import normalize_package_name
from repoutils.docstrings import summary

GROUP = "repoutils"
DEV = "dev"
PACKAGE = "repoutils"
INCLUDE = {"include-group": GROUP}
DOCS = "https://github.com/sjktools/repoutils/blob/main/docs/checks.md#repoutils-dependency-group"

# The distribution name at the start of a requirement (PEP 508), up to what
# may follow it: the end, extras, a version specifier, markers or a URL.
_NAME_RE = re.compile(r"^\s*([A-Za-z0-9](?:[A-Za-z0-9._-]*[A-Za-z0-9])?)\s*(?:$|[\[(;@<>=!~])")


def _requirement_name(entry: object) -> str | None:
    """The normalized name entry requires, if it's a requirement string."""
    if not isinstance(entry, str):
        return None
    match = _NAME_RE.match(entry)
    return normalize_package_name(match[1]) if match else None


def _is_repoutils(entry: object) -> bool:
    return _requirement_name(entry) == PACKAGE


def _includes_group(entry: object) -> bool:
    """Whether entry includes the repoutils group (PEP 735 compares group names normalized)."""
    if not isinstance(entry, dict) or len(entry) != 1:
        return False
    name = entry.get("include-group")
    return isinstance(name, str) and normalize_package_name(name) == GROUP


def _group(groups: dict[str, Any], name: str) -> object:
    """The group whose normalized name is name, or None."""
    return next((value for key, value in groups.items() if normalize_package_name(key) == name), None)


def problems(pyproject: dict[str, Any]) -> list[str]:
    """What in pyproject breaks the rules for the repoutils dependency group."""
    groups = pyproject.get("dependency-groups")
    if groups is None:
        return ["`[dependency-groups]` is missing."]
    if not isinstance(groups, dict):
        return ["`[dependency-groups]` isn't a table."]
    found: list[str] = []
    for name in (GROUP, DEV):
        keys = [key for key in groups if normalize_package_name(key) == name]
        if len(keys) > 1:
            listed = ", ".join(f"`{key}`" for key in keys)
            found.append(f"`[dependency-groups]` has {listed}, which are all the `{name}` group; keep one.")
    group = _group(groups, GROUP)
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
    dev = _group(groups, DEV)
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
        items = ", ".join(f"{config.toml_key(str(key))} = {_toml(item)}" for key, item in value.items())
        return f"{{ {items} }}" if items else "{}"
    if isinstance(value, list):
        return "[" + ", ".join(_toml(item) for item in value) + "]"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return repr(value)
    return config.toml_string(str(value))


def expected(pyproject: dict[str, Any], installed: str | None) -> str:
    """The [dependency-groups] TOML that passes, keeping what pyproject has
    where it can: its requirement on repoutils, and dev's other entries.
    Without one, the requirement's minimum is the installed version, if known."""
    groups = pyproject.get("dependency-groups")
    groups = groups if isinstance(groups, dict) else {}
    group = _group(groups, GROUP)
    dev = _group(groups, DEV)
    group = group if isinstance(group, list) else []
    dev = dev if isinstance(dev, list) else []
    own = next((entry for entry in group if _is_repoutils(entry)), None)
    moved = None if own is not None else next((entry for entry in dev if _is_repoutils(entry)), None)
    requirement = own or moved or (f"{PACKAGE}>={installed}" if installed else PACKAGE)
    # A requirement on repoutils moves from dev to the group, but dev keeps
    # any of its own beside the group's, so the fix changes no constraint.
    rest = [entry for entry in dev if entry is not moved and not _includes_group(entry)]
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
    print("\nMerge these groups into [dependency-groups], keeping its other groups, then run `uv lock`:\n")
    print(expected(pyproject, installed or build_info.read().version))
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
