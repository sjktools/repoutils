"""Check that ``pyproject.toml`` enables and configures repoutils' hatchling build hooks.

When ``[tool.repoutils] features`` includes ``pypi-publication``, both hooks
are required:

- the readme hook (``repoutils-readme``), which makes ``README.md`` the long
  description and points its relative links at GitHub.
- the build-info hook (``repoutils-build-info``), which records the commit of
  a build in a JSON file.

Without ``pypi-publication``, both hooks are optional, but the command still
checks any hook the project enables, and checks that ``[project] dynamic``
doesn't list ``"readme"`` unless the readme hook is enabled.

When either hook is required or enabled:

- ``[build-system] build-backend`` must be ``hatchling.build``.
- In repoutils itself (``[project] name = "repoutils"``), the hooks must be
  enabled by path under ``[tool.hatch.metadata.hooks.custom]`` and
  ``[tool.hatch.build.hooks.custom]``, as building repoutils can't depend on
  repoutils.
- In any other project, the hooks must be enabled under
  ``[tool.hatch.metadata.hooks.repoutils-readme]`` and
  ``[tool.hatch.build.hooks.repoutils-build-info]``, and
  ``[build-system] requires`` must pin ``repoutils==<version>``.
- When the readme hook is enabled, ``"readme"`` must be in
  ``[project] dynamic`` and ``[project] readme`` must be absent.
- When the build-info hook is enabled, it must set ``file`` to a non-empty
  path.

With ``--exit-zero``, it reports what breaks the rules but exits 0. It still
exits 1 if ``pyproject.toml`` can't be read or parsed, or if
``[tool.repoutils] features`` is bad.
"""

import argparse
import sys
from pathlib import Path
from typing import Any

from repoutils import config, downstream_pins, release_versions
from repoutils.docstrings import summary

README_HOOK = "repoutils-readme"
BUILD_INFO_HOOK = "repoutils-build-info"
README_PATH = "src/repoutils/readme_hook.py"
BUILD_INFO_PATH = "src/repoutils/build_info_hook.py"
BUILD_BACKEND = "hatchling.build"
UPSTREAM_NAME = "repoutils"
DOCS = "https://github.com/sjktools/repoutils/blob/main/docs/builds.md#checking-pyprojecttoml"


def _valid_version(version: str) -> bool:
    try:
        release_versions.release_key(version)
    except ValueError:
        return False
    return True


def _hooks(hatch: dict[str, Any], kind: str, found: list[str]) -> dict[str, Any]:
    section = hatch.get(kind)
    if section is None:
        return {}
    if not isinstance(section, dict):
        found.append(f"`[tool.hatch.{kind}]` isn't a table.")
        return {}
    hooks = section.get("hooks")
    if hooks is None:
        return {}
    if not isinstance(hooks, dict):
        found.append(f"`[tool.hatch.{kind}.hooks]` isn't a table.")
        return {}
    return hooks


def _has_repoutils_pin(build_system: dict[str, Any]) -> bool:
    # Only [build-system] is passed, as pins() also reads [project] and
    # [dependency-groups], which may not be tables.
    return any(
        _valid_version(pin.version)
        for pin in downstream_pins.pins({"build-system": build_system}, UPSTREAM_NAME)
        if pin.where == downstream_pins.BUILD_SYSTEM
    )


def _enabled(
    hooks: dict[str, Any], kind: str, name: str, path: str, *, required: bool, upstream: bool, found: list[str]
) -> dict[str, Any] | None:
    """The table of the hook (the entry point name, or in repoutils itself the
    custom hook at path) under [tool.hatch.<kind>.hooks], if it's enabled."""
    if upstream:
        if name in hooks:
            found.append(
                f"`[tool.hatch.{kind}.hooks.{name}]` can't be used in `repoutils` itself:"
                f' enable it under `[tool.hatch.{kind}.hooks.custom]` with `path = "{path}"`.'
            )
        key, with_path = "custom", f' (with `path = "{path}"`)'
    else:
        key, with_path = name, ""
    table = f"[tool.hatch.{kind}.hooks.{key}]"
    if key not in hooks:
        if required:
            found.append(f"`{table}` is missing{with_path}, which the `pypi-publication` feature requires.")
        return None
    hook = hooks[key]
    if not isinstance(hook, dict):
        found.append(f"`{table}` isn't a table.")
        return None
    if upstream and hook.get("path") != path:
        if required:
            found.append(f'`{table}` must set `path = "{path}"`.')
        return None
    # hatchling runs a build hook with this off only when an environment variable asks for it.
    if kind == "build" and hook.get("enable-by-default") is False:
        if required:
            found.append(f"`{table}` sets `enable-by-default = false`, so an ordinary build skips it.")
        return None
    return hook


def problems(pyproject: dict[str, Any], *, required: bool, upstream: bool) -> list[str]:
    """What in pyproject breaks the build-hook rules."""
    found: list[str] = []

    tool = pyproject.get("tool")
    hatch: dict[str, Any] = {}
    if tool is not None:
        if not isinstance(tool, dict):
            found.append("`[tool]` isn't a table.")
        else:
            raw_hatch = tool.get("hatch")
            if raw_hatch is not None:
                if not isinstance(raw_hatch, dict):
                    found.append("`[tool.hatch]` isn't a table.")
                else:
                    hatch = raw_hatch

    metadata_hooks = _hooks(hatch, "metadata", found)
    build_hooks = _hooks(hatch, "build", found)

    readme_table = _enabled(
        metadata_hooks, "metadata", README_HOOK, README_PATH, required=required, upstream=upstream, found=found
    )
    build_info_table = _enabled(
        build_hooks, "build", BUILD_INFO_HOOK, BUILD_INFO_PATH, required=required, upstream=upstream, found=found
    )
    readme_enabled = readme_table is not None
    build_info_enabled = build_info_table is not None

    if required or readme_enabled or build_info_enabled:
        build_system = pyproject.get("build-system")
        if not isinstance(build_system, dict):
            has = "is missing" if build_system is None else "isn't a table"
            found.append(f'`[build-system]` {has}; it must set `build-backend = "{BUILD_BACKEND}"`.')
            if not upstream:
                found.append("`[build-system] requires` must pin `repoutils==<version>`.")
        else:
            backend = build_system.get("build-backend")
            if backend != BUILD_BACKEND:
                has = "has no `build-backend`" if backend is None else f"has `build-backend = {backend!r}`"
                found.append(f"`[build-system]` {has}, not `{BUILD_BACKEND}`.")
            if not upstream:
                requires = build_system.get("requires")
                if requires is not None and not isinstance(requires, list):
                    found.append("`[build-system] requires` isn't a list.")
                elif not _has_repoutils_pin(build_system):
                    found.append("`[build-system] requires` doesn't pin `repoutils==<version>`.")

    project = pyproject.get("project")
    if project is not None and not isinstance(project, dict):
        found.append("`[project]` isn't a table.")
    else:
        proj = project if isinstance(project, dict) else {}
        raw_dynamic = proj.get("dynamic")
        if raw_dynamic is not None and not isinstance(raw_dynamic, list):
            found.append("`[project] dynamic` isn't a list.")
        else:
            dynamic = raw_dynamic if isinstance(raw_dynamic, list) else []
            has_dynamic_readme = "readme" in dynamic
            if readme_enabled and not has_dynamic_readme:
                found.append('`[project] dynamic` doesn\'t list `"readme"`, which the readme hook needs.')
            elif not readme_enabled and has_dynamic_readme:
                found.append('`[project] dynamic` lists `"readme"`, but the readme hook isn\'t enabled.')
        if readme_enabled and "readme" in proj:
            found.append("`[project]` still sets `readme`, which conflicts with the readme hook.")

    if build_info_table is not None:
        file_opt = build_info_table.get("file")
        hook_table = f"[tool.hatch.build.hooks.{'custom' if upstream else BUILD_INFO_HOOK}]"
        if not isinstance(file_opt, str) or not file_opt.strip():
            found.append(f"`{hook_table}` must set `file` to a non-empty path.")

    return found


def main(exit_zero: bool = False, root: Path = Path()) -> int:
    path = root / config.PYPROJECT
    try:
        pyproject = config.read_pyproject(path)
    except OSError as error:
        print(f"repoutils check-build-hooks: {error}", file=sys.stderr)
        return 1
    required = "pypi-publication" in config.features(root)
    project = pyproject.get("project")
    upstream = isinstance(project, dict) and project.get("name") == UPSTREAM_NAME
    found = problems(pyproject, required=required, upstream=upstream)
    if not found:
        print(f"`{config.PYPROJECT}` build hooks are configured as expected.")
        return 0
    print(f"`{config.PYPROJECT}` has build-hook problems:")
    for problem in found:
        print(f"- {problem}")
    print(f"\nSee {DOCS} for how to configure the build hooks.")
    return 0 if exit_zero else 1


def run(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(prog="repoutils check-build-hooks", description=summary(__doc__))
    parser.add_argument(
        "--exit-zero",
        action="store_true",
        help="report, but exit 0 even if pyproject.toml breaks the rules (not if it can't be read)",
    )
    args = parser.parse_args(argv)
    return main(args.exit_zero)
