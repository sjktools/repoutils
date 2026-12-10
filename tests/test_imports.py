"""Checks that every module and CLI command imports cleanly in a fresh Python
process, regardless of what ``tests/conftest.py`` has already loaded, and
(apart from the hatchling build/metadata hooks) using only the standard library."""

import os
import subprocess
import sys
from pathlib import Path

import pytest

from repoutils import cli

ROOT = Path(__file__).parents[1]
SRC = ROOT / "src"

# Build and metadata hooks are loaded by hatchling, so they need site-packages
# (where hatchling lives) rather than `-S`.
HATCHLING_HOOKS = frozenset({"repoutils.build_info_hook", "repoutils.readme_hook"})


def _discover_modules() -> list[str]:
    modules: list[str] = []
    for path in sorted((SRC / "repoutils").rglob("*.py")):
        parts = path.relative_to(SRC).with_suffix("").parts
        if parts[-1] == "__init__":
            parts = parts[:-1]
        name = ".".join(parts)
        # __main__ runs main() at import time and is covered by the `-m repoutils` test.
        if name == "repoutils.__main__":
            continue
        modules.append(name)
    return modules


MODULES = _discover_modules()


@pytest.mark.parametrize("module", MODULES)
def test_module_imports_in_fresh_process(module: str) -> None:
    flags = ["-I"] if module in HATCHLING_HOOKS else ["-I", "-S"]
    code = "import importlib, sys; sys.path.insert(0, sys.argv[1]); importlib.import_module(sys.argv[2])"
    result = subprocess.run(
        [sys.executable, *flags, "-c", code, str(SRC), module],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, f"failed to import {module}:\n{result.stderr}"


@pytest.mark.parametrize("name", sorted(cli.COMMANDS))
def test_command_help_in_fresh_process(name: str) -> None:
    # Mirrors how composite actions run `python3 -m repoutils ...` with PYTHONPATH
    # and PYTHONSAFEPATH=1 (`-P`), plus `-S` to ensure stdlib-only execution.
    env = {**os.environ, "PYTHONPATH": str(SRC)}
    result = subprocess.run(
        [sys.executable, "-S", "-P", "-m", "repoutils", name, "--help"],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, f"`python -m repoutils {name} --help` failed:\n{result.stderr}"
    assert f"usage: repoutils {name}" in result.stdout
