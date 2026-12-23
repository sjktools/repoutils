"""Check that ``[[tool.repoutils.labels]]`` in ``pyproject.toml`` defines the labels that a repoutils project needs.

In any project but repoutils itself (``[project] name = "repoutils"``), it
must define the label ``upgrade:repoutils``, which marks the issues that track
what the next upgrade of repoutils needs: repoutils' ``downstream
upgrade-issues`` opens them, and ``downstream bump --pr`` closes them. The command checks only that the label is
defined, and not its color or description, which each project chooses.
Label names match regardless of case, as on GitHub.

The command reads only ``pyproject.toml``. ``repoutils labels check`` checks
that the repository on GitHub has the labels that ``pyproject.toml`` defines.

With ``--exit-zero``, it reports a missing label but exits 0. It still exits 1
if ``pyproject.toml`` can't be read or parsed, or if
``[[tool.repoutils.labels]]`` is malformed.
"""

import argparse
import sys
from pathlib import Path

from repoutils import config
from repoutils.commands.labels import TABLE, load_labels
from repoutils.docstrings import summary

UPSTREAM_NAME = "repoutils"
UPGRADE_LABEL = f"upgrade:{UPSTREAM_NAME}"
DOCS = "https://github.com/sjktools/repoutils/blob/main/docs/github-settings.md#checking-the-labels-in-pyprojecttoml"


def required_labels(name: object) -> list[str]:
    """The labels that a project whose ``[project] name`` is name must define."""
    return [] if name == UPSTREAM_NAME else [UPGRADE_LABEL]


def main(exit_zero: bool = False, root: Path = Path()) -> int:
    try:
        pyproject = config.read_pyproject(root / config.PYPROJECT)
    except OSError as error:
        print(f"repoutils check-labels: {error}", file=sys.stderr)
        return 1
    defined = {label.name.casefold() for label in load_labels(root)}
    project = pyproject.get("project")
    name = project.get("name") if isinstance(project, dict) else None
    missing = [label for label in required_labels(name) if label.casefold() not in defined]
    if not missing:
        print(f"`{config.PYPROJECT}` defines the labels a repoutils project needs.")
        return 0
    print(f"`{TABLE}` in `{config.PYPROJECT}` doesn't define these labels:")
    for label in missing:
        print(f"- `{label}`")
    print(f"\nSee {DOCS} for why a project needs them.")
    return 0 if exit_zero else 1


def run(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(prog="repoutils check-labels", description=summary(__doc__))
    parser.add_argument(
        "--exit-zero",
        action="store_true",
        help="report, but exit 0 even if a label is missing (not if pyproject.toml can't be read)",
    )
    args = parser.parse_args(argv)
    return main(args.exit_zero)
