"""Check that the project has the standard GitHub Actions workflows, with their names and repoutils actions.

It reads ``.github/workflows`` in the current directory, without a YAML
parser, and checks that each standard workflow:

- exists, with its standard file name, as commands start some of the
  workflows by file name.
- has its standard top-level ``name``, as workflows start some of the others
  by name.
- uses each composite action of repoutils that its jobs need, as
  ``sjktools/repoutils/.github/actions/<action>@<ref>`` (in repoutils itself,
  as ``$/.github/actions/<action>``). A workflow that lacks one is usually a
  copy of an older version of the workflow.

It doesn't compare anything else in a workflow, as projects differ in their
branches, jobs and steps, and it doesn't check a workflow that isn't standard.

Which workflows are standard depends on the features in ``[tool.repoutils]
features``: ``pypi-publication`` adds ``publish-pypi.yml``,
``bump-version.yml``, ``testpypi-comment.yml`` and ``attestations.yml``, and
the ``release-tag`` action in ``ci.yml``, and ``screenshots`` adds the
``post-screenshots`` action in ``ci.yml``, and ``downstreams`` adds
``bump-downstream.yml``. A project with a table in
``[tool.repoutils.github-releases]`` needs ``bump-github-releases.yml``, which
bumps every table's pins. ``[tool.repoutils.workflows]``
lists the standard workflows (``omit``) and actions (``omit-actions``) that
the project leaves out on purpose.

With ``--extras``, it also lists what the project's workflows have beyond
the standard: each workflow that isn't standard, with its jobs, and each job
of a standard workflow that isn't one of its standard jobs. The list never
fails the command.

With ``--exit-zero``, it reports what breaks the standard but exits 0. It
still exits 1 if it can't read a workflow, or if a setting is bad.
"""

import argparse
import re
import sys
from dataclasses import dataclass
from pathlib import Path

from repoutils import config
from repoutils.docstrings import summary
from repoutils.workflows import WORKFLOWS, jobs, without_comment
from repoutils.workflows_standard import BY_FILE, GITHUB_RELEASES, REPOSITORY, SOURCE, Workflow
from repoutils.workflows_standard import WORKFLOWS as STANDARD

WHERE = "[tool.repoutils.workflows]"
_NAME_RE = re.compile(r"(['\"]?)name\1\s*:\s*(.*)")
_USES_RE = re.compile(r"\s*(?:-\s+)?(['\"]?)uses\1\s*:\s*(.*)")
# A key whose value is a block scalar (| or >, with any indicators), such as a step's `run: |`.
# Group 1 runs up to the key, so its length is the key's indent, even after a sequence's dash.
_BLOCK_SCALAR_RE = re.compile(r"(\s*(?:-\s+)?)\S[^:]*:\s*[|>][0-9+-]*\s*")
_REMOTE_RE = re.compile(rf"{re.escape(REPOSITORY)}/\.github/actions/([^/@\s]+)@\S+", re.IGNORECASE)
# How repoutils' own workflows use its actions.
_LOCAL_RE = re.compile(r"[$.]/\.github/actions/([^/@\s]+)/?")


@dataclass(frozen=True)
class Settings:
    features: frozenset[str] = frozenset()
    omit: frozenset[str] = frozenset()
    omit_actions: tuple[tuple[str, frozenset[str]], ...] = ()
    # Whether the project is repoutils itself, whose workflows use its actions as $/.github/actions/<action>.
    upstream: bool = False

    @classmethod
    def from_config(cls, root: Path = Path()) -> "Settings":
        table = config.section("workflows", root)
        omit = config.string_list(table, "omit", [], WHERE)
        unknown = sorted(set(omit) - set(BY_FILE))
        if unknown:
            raise config.ConfigError(
                f"{WHERE} omit has {', '.join(map(repr, unknown))}, which aren't standard workflows"
            )
        value = table.get("omit-actions", {})
        if not isinstance(value, dict):
            raise config.ConfigError(f"{WHERE} omit-actions must be a table")
        omit_actions: list[tuple[str, frozenset[str]]] = []
        where = f"{WHERE} omit-actions"
        for file in value:
            workflow = BY_FILE.get(file)
            if workflow is None:
                raise config.ConfigError(f"{where} has {file!r}, which isn't a standard workflow")
            actions = config.string_list(value, file, [], where)
            known = set(workflow.actions) | {action for action, _ in workflow.feature_actions}
            unknown = sorted(set(actions) - known)
            if unknown:
                raise config.ConfigError(
                    f"{where} {file} has {', '.join(map(repr, unknown))}, which aren't standard actions of {file}"
                )
            omit_actions.append((file, frozenset(actions)))
        features = config.features(root)
        if config.section(GITHUB_RELEASES, root):
            features |= {GITHUB_RELEASES}
        return cls(features, frozenset(omit), tuple(omit_actions), _project_name(root) == "repoutils")

    def standard(self) -> list[Workflow]:
        """The standard workflows for the project's features, but for those it omits."""
        return [
            workflow
            for workflow in STANDARD
            if (workflow.feature is None or workflow.feature in self.features) and workflow.file not in self.omit
        ]

    def actions(self, workflow: Workflow) -> list[str]:
        """The actions of repoutils that workflow must use in this project."""
        omitted = dict(self.omit_actions).get(workflow.file, frozenset())
        return [action for action in workflow.standard_actions(self.features) if action not in omitted]


def _project_name(root: Path) -> str | None:
    path = root / config.PYPROJECT
    if not path.is_file():
        return None
    project = config.read_pyproject(path).get("project", {})
    name = project.get("name") if isinstance(project, dict) else None
    return name if isinstance(name, str) else None


def _unquote(value: str) -> str:
    value = value.strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in "'\"":
        return value[1:-1]
    return value


def workflow_name(lines: list[str]) -> str | None:
    """The workflow's top-level ``name``, or None if it has none."""
    for line in lines:
        match = _NAME_RE.fullmatch(line.rstrip())
        if match:
            return _unquote(match.group(2))
    return None


def used_actions(lines: list[str], upstream: bool = False) -> set[str]:
    """The composite actions of repoutils that the lines use, by name."""
    found: set[str] = set()
    # The indent of the key whose block scalar the lines are in, whose text is no use of an action.
    block: int | None = None
    for line in lines:
        indent = len(line) - len(line.lstrip(" "))
        if block is not None:
            if not line.strip() or indent > block:
                continue
            block = None
        scalar = _BLOCK_SCALAR_RE.fullmatch(line.rstrip())
        if scalar:
            block = len(scalar.group(1))
            continue
        match = _USES_RE.fullmatch(line.rstrip())
        if not match:
            continue
        target = _unquote(match.group(2))
        action = _REMOTE_RE.fullmatch(target) or (_LOCAL_RE.fullmatch(target) if upstream else None)
        if action:
            found.add(action.group(1))
    return found


def problems(root: Path, settings: Settings) -> list[str]:
    """What in root's workflows breaks the standard. Raises OSError or
    UnicodeDecodeError if a standard workflow can't be read."""
    found: list[str] = []
    for workflow in settings.standard():
        path = root / WORKFLOWS / workflow.file
        shown = f"{WORKFLOWS.as_posix()}/{workflow.file}"
        # Only a missing file breaks the standard: any other error, such as a
        # directory that can't be searched, means the command can't tell.
        try:
            text = path.read_text(encoding="utf-8")
        except FileNotFoundError:
            copy = f" Copy it from {workflow.source}." if workflow.source else ""
            found.append(f"There's no `{shown}` ({workflow.name}).{copy}")
            continue
        lines = [without_comment(line) for line in text.splitlines()]
        name = workflow_name(lines)
        if name != workflow.name:
            has = "has no `name`" if name is None else f"is named `{name}`"
            found.append(f"`{shown}` {has}, not `{workflow.name}`.")
        used = used_actions(lines, settings.upstream)
        for action in settings.actions(workflow):
            if action not in used:
                found.append(f"`{shown}` doesn't use the `{action}` action.")
    return found


def _why_not_standard(workflow: Workflow, settings: Settings) -> str:
    """Why a workflow of the standard isn't standard for the project, for the list of extras."""
    if workflow.file in settings.omit:
        return f", which {WHERE} omit lists"
    if workflow.feature == GITHUB_RELEASES:
        return f", standard only with a table in [tool.repoutils.{GITHUB_RELEASES}]"
    return f", standard only with the `{workflow.feature}` feature"


def extras(root: Path, settings: Settings) -> list[str]:
    """What root's workflows have beyond the standard: each workflow that isn't standard
    for the project, with its jobs, and each standard workflow's jobs that aren't standard.
    Raises OSError or UnicodeDecodeError if a workflow can't be read."""
    standard = {workflow.file: workflow for workflow in settings.standard()}
    found: list[str] = []
    for path in sorted((root / WORKFLOWS).glob("*.y*ml")):
        lines = [without_comment(line) for line in path.read_text(encoding="utf-8").splitlines()]
        ids = [job.id for job in jobs(path.name, lines)]
        shown = f"`{WORKFLOWS.as_posix()}/{path.name}`"
        workflow = standard.get(path.name)
        if workflow is None:
            name = workflow_name(lines)
            named = f" ({name})" if name else ""
            other = BY_FILE.get(path.name)
            why = _why_not_standard(other, settings) if other else ""
            listed = f": {_ids(ids)}" if ids else ", with no jobs that the command can read"
            found.append(f"{shown}{named}{why}{listed}")
            continue
        more = [job for job in ids if job not in workflow.standard_jobs(settings.features)]
        if more:
            found.append(f"{shown} ({workflow.name}) has more jobs than the standard: {_ids(more)}")
    return found


def _ids(ids: list[str]) -> str:
    return ", ".join(f"`{job}`" for job in ids)


def _print_extras(found: list[str]) -> None:
    if not found:
        print("\nThe workflows have nothing beyond the standard.")
        return
    print("\nThe workflows have more than the standard:")
    for extra in found:
        print(f"- {extra}")


def main(exit_zero: bool = False, root: Path = Path(), show_extras: bool = False) -> int:
    settings = Settings.from_config(root)
    try:
        found = problems(root, settings)
        more = extras(root, settings) if show_extras else None
    except (OSError, UnicodeDecodeError) as error:
        print(f"repoutils check-workflows: {error}", file=sys.stderr)
        return 1
    if not found:
        print("The project has the standard workflows, with their names and actions.")
        if more is not None:
            _print_extras(more)
        return 0
    print("The workflows break the standard:")
    for problem in found:
        print(f"- {problem}")
    print(
        f"\nThe standard workflows are at {SOURCE}: in a copy, replace each"
        f" `uses: $/.github/actions/<action>` with `uses: {REPOSITORY}/.github/actions/<action>@<tag>`."
        f"\nList a standard workflow the project leaves out on purpose in {WHERE} omit,"
        " and a standard action in omit-actions."
    )
    if more is not None:
        _print_extras(more)
    return 0 if exit_zero else 1


def run(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(prog="repoutils check-workflows", description=summary(__doc__))
    parser.add_argument(
        "--exit-zero",
        action="store_true",
        help="report, but exit 0 even if the workflows break the standard (not if one can't be read)",
    )
    parser.add_argument(
        "--extras",
        action="store_true",
        help="also list the workflows, and the jobs of standard workflows, that the project has beyond the standard",
    )
    args = parser.parse_args(argv)
    return main(args.exit_zero, show_extras=args.extras)
