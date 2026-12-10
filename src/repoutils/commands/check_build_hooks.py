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
exits 1 if ``pyproject.toml`` can't be read or parsed, or if a setting in
``[tool.repoutils]`` is bad.
"""

import argparse
import sys
from pathlib import Path
from typing import Any

from repoutils import config, downstream_pins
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
        downstream_pins.release_key(version)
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


def _has_repoutils_pin(pyproject: dict[str, Any]) -> bool:
    return any(
        pin.where == downstream_pins.BUILD_SYSTEM and _valid_version(pin.version)
        for pin in downstream_pins.pins(pyproject, UPSTREAM_NAME)
    )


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

    readme_enabled = False
    build_info_enabled = False
    build_info_table: dict[str, Any] | None = None

    if upstream:
        if README_HOOK in metadata_hooks:
            found.append(
                f"`[tool.hatch.metadata.hooks.{README_HOOK}]` can't be used in `repoutils` itself:"
                f' enable it under `[tool.hatch.metadata.hooks.custom]` with `path = "{README_PATH}"`.'
            )
        if BUILD_INFO_HOOK in build_hooks:
            found.append(
                f"`[tool.hatch.build.hooks.{BUILD_INFO_HOOK}]` can't be used in `repoutils` itself:"
                f' enable it under `[tool.hatch.build.hooks.custom]` with `path = "{BUILD_INFO_PATH}"`.'
            )
        if "custom" in metadata_hooks:
            custom_meta = metadata_hooks["custom"]
            if not isinstance(custom_meta, dict):
                found.append("`[tool.hatch.metadata.hooks.custom]` isn't a table.")
            elif custom_meta.get("path") == README_PATH:
                readme_enabled = True
            elif required:
                found.append(f'`[tool.hatch.metadata.hooks.custom]` must set `path = "{README_PATH}"`.')
        elif required:
            found.append(
                f'`[tool.hatch.metadata.hooks.custom]` is missing (with `path = "{README_PATH}"`),'
                " which the `pypi-publication` feature requires."
            )

        if "custom" in build_hooks:
            custom_build = build_hooks["custom"]
            if not isinstance(custom_build, dict):
                found.append("`[tool.hatch.build.hooks.custom]` isn't a table.")
            elif custom_build.get("path") == BUILD_INFO_PATH:
                build_info_enabled = True
                build_info_table = custom_build
            elif required:
                found.append(f'`[tool.hatch.build.hooks.custom]` must set `path = "{BUILD_INFO_PATH}"`.')
        elif required:
            found.append(
                f'`[tool.hatch.build.hooks.custom]` is missing (with `path = "{BUILD_INFO_PATH}"`),'
                " which the `pypi-publication` feature requires."
            )
    else:
        if README_HOOK in metadata_hooks:
            if isinstance(metadata_hooks[README_HOOK], dict):
                readme_enabled = True
            else:
                found.append(f"`[tool.hatch.metadata.hooks.{README_HOOK}]` isn't a table.")
        elif required:
            found.append(
                f"`[tool.hatch.metadata.hooks.{README_HOOK}]` is missing,"
                " which the `pypi-publication` feature requires."
            )

        if BUILD_INFO_HOOK in build_hooks:
            if isinstance(build_hooks[BUILD_INFO_HOOK], dict):
                build_info_enabled = True
                build_info_table = build_hooks[BUILD_INFO_HOOK]
            else:
                found.append(f"`[tool.hatch.build.hooks.{BUILD_INFO_HOOK}]` isn't a table.")
        elif required:
            found.append(
                f"`[tool.hatch.build.hooks.{BUILD_INFO_HOOK}]` is missing,"
                " which the `pypi-publication` feature requires."
            )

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
                elif not _has_repoutils_pin(pyproject):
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

    if build_info_enabled and build_info_table is not None:
        file_opt = build_info_table.get("file")
        hook_table = "[tool.hatch.build.hooks.custom]" if upstream else f"[tool.hatch.build.hooks.{BUILD_INFO_HOOK}]"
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
