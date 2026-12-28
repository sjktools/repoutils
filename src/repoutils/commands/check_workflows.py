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
- has each of its standard jobs, by id.

It also checks that ``ci.yml`` has a top-level ``concurrency`` that cancels
a pull request's earlier run when a new commit is pushed to it, with
``cancel-in-progress: true`` and the standard ``group``: ``ci.yml-`` and the
pull request's number, and ``github.run_id`` for any other run. Every
workflow of a repository shares its groups, so a group copied from another
workflow would cancel that workflow's runs. The command can't evaluate an
expression, so it requires the standard group's text, up to its spacing. A group keeps only one pending
run, so any other group (such as ``github.ref``) on the default branch would
drop the runs of commits that merge close together.

It also checks that each standard workflow that waits its turn in a
concurrency group, such as ``bump-downstream.yml``, keeps every waiting run,
with ``queue: max`` and without ``cancel-in-progress: true`` in its top-level
``concurrency``. Without ``queue: max``, a newer waiting run cancels an older
one, even a run whose jobs all skip. A workflow with no top-level
``concurrency`` passes, as none of its runs wait.

It also checks that every workflow, standard or not:

- lays out its jobs in YAML's block style: a top-level ``jobs:`` on a line
  of its own, with no job written as a flow mapping on one line. repoutils
  reads workflows without a YAML parser, so it can't read the jobs of any
  other layout.
- sets ``PYTHONUNBUFFERED: "1"`` in a top-level ``env`` block, so Python
  steps stream their output live in Actions logs.
- sets ``permissions: {}`` at the top level, so a job without its own
  ``permissions`` gets no ``GITHUB_TOKEN`` permissions rather than the
  repository's default ones.

It doesn't compare anything else in a workflow, as projects differ in their
branches, steps and other jobs.

The jobs of ``bump-downstream.yml`` that need their checkout's full history,
``plan``, ``bump`` and ``push``, must check out with ``fetch-depth: 0``.
It also checks that ``.github/jactionlint.yaml``, the config that ``just
lint-workflows`` runs jactionlint with, has the standard contents, up to
comments, whitespace and quoting, so a project lints its workflows with the standard
profile and rules. A project that needs to skip a finding gives the reason in
an inline ``# jactionlint ignore=<rule>`` comment instead.

Which workflows are standard depends on the features in ``[tool.repoutils]
features``: ``pypi-publication`` adds ``publish-pypi.yml``,
``bump-version.yml``, ``testpypi-comment.yml`` and ``attestations.yml``, and
the ``release-tag`` action in ``ci.yml``, and ``screenshots`` adds the
``post-screenshots`` action and the ``screenshots`` and ``post-screenshots``
jobs in ``ci.yml``, and ``downstreams`` adds
``bump-downstream.yml`` and ``upgrade-issues.yml``. A project with a table in
``[tool.repoutils.github-releases]`` needs ``bump-github-releases.yml``, which
bumps every table's pins. ``pypi-publication`` also adds the ``release`` job
in ``ci.yml``. ``[tool.repoutils.workflows]`` lists the standard workflows
(``omit``), actions (``omit-actions``) and jobs (``omit-jobs``) that the
project leaves out on purpose.

With ``--extras``, it also lists what the project's workflows have beyond
the standard: each workflow that isn't standard, with its jobs, and each job
of a standard workflow that isn't one of its standard jobs. The list never
fails the command.

With ``--exit-zero``, it reports what breaks the standard but exits 0. It
still exits 1 if it can't read or parse a workflow or the jactionlint config,
or if a setting is bad.
"""

import argparse
import re
import sys
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from repoutils import config
from repoutils.block_yaml import YamlError, parse
from repoutils.docstrings import summary
from repoutils.workflows import WORKFLOWS, jobs, layout_problems, without_comment
from repoutils.workflows_standard import (
    BY_FILE,
    ENV,
    JACTIONLINT,
    JACTIONLINT_FILE,
    JACTIONLINT_SOURCE,
    REPOSITORY,
    SOURCE,
    Workflow,
)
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
# A top-level concurrency, env or permissions key, and a key with its value in its block.
_CONCURRENCY_RE = re.compile(r"(['\"]?)concurrency\1\s*:\s*(.*)")
_PERMISSIONS_RE = re.compile(r"(['\"]?)permissions\1\s*:\s*(.*)")
_ENV_RE = re.compile(r"(['\"]?)env\1\s*:\s*(.*)")
_KEY_RE = re.compile(r"(['\"]?)([A-Za-z0-9_-]+)\1\s*:\s*(.*)")


@dataclass(frozen=True)
class Settings:
    features: frozenset[str] = frozenset()
    omit: frozenset[str] = frozenset()
    omit_actions: tuple[tuple[str, frozenset[str]], ...] = ()
    omit_jobs: tuple[tuple[str, frozenset[str]], ...] = ()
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
        omit_actions = _omit_table(
            table, "omit-actions", "actions", lambda workflow: workflow.actions + _names(workflow.feature_actions)
        )
        omit_jobs = _omit_table(
            table, "omit-jobs", "jobs", lambda workflow: workflow.jobs + _names(workflow.feature_jobs)
        )
        return cls(
            config.project_features(root), frozenset(omit), omit_actions, omit_jobs, _project_name(root) == "repoutils"
        )

    def standard(self) -> list[Workflow]:
        """The standard workflows for the project's features, but for those it omits."""
        return [
            workflow
            for workflow in STANDARD
            if (workflow.feature is None or workflow.feature in self.features) and workflow.file not in self.omit
        ]

    def jobs(self, workflow: Workflow) -> list[str]:
        """The ids of the jobs that workflow must have in this project."""
        omitted = dict(self.omit_jobs).get(workflow.file, frozenset())
        return [job for job in workflow.standard_jobs(self.features) if job not in omitted]

    def actions(self, workflow: Workflow) -> list[str]:
        """The actions of repoutils that workflow must use in this project."""
        omitted = dict(self.omit_actions).get(workflow.file, frozenset())
        return [action for action in workflow.standard_actions(self.features) if action not in omitted]


def _names(pairs: tuple[tuple[str, str], ...]) -> tuple[str, ...]:
    return tuple(name for name, _ in pairs)


def _omit_table(
    table: dict[str, Any], key: str, kind: str, known: Callable[[Workflow], tuple[str, ...]]
) -> tuple[tuple[str, frozenset[str]], ...]:
    """The setting key, which gives each standard workflow's standard kind (such as actions)
    that the project leaves out, as (file, names)."""
    value = table.get(key, {})
    where = f"{WHERE} {key}"
    if not isinstance(value, dict):
        raise config.ConfigError(f"{where} must be a table")
    found: list[tuple[str, frozenset[str]]] = []
    for file in value:
        workflow = BY_FILE.get(file)
        if workflow is None:
            raise config.ConfigError(f"{where} has {file!r}, which isn't a standard workflow")
        names = config.string_list(value, file, [], where)
        unknown = sorted(set(names) - set(known(workflow)))
        if unknown:
            raise config.ConfigError(
                f"{where} {file} has {', '.join(map(repr, unknown))}, which aren't standard {kind} of {file}"
            )
        found.append((file, frozenset(names)))
    return tuple(found)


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


def concurrency_group(file: str) -> str:
    """The standard concurrency group of the workflow in file. On a pull request, it's the
    pull request's number, so a push cancels the run of its earlier commit, after the
    workflow's file name, as every workflow of a repository shares its groups. Any other
    run gets its own group, as a group keeps only one pending run."""
    pull_request = f"format('{file}-{{0}}', github.event.pull_request.number)"
    return f"${{{{ github.event_name == 'pull_request' && {pull_request} || github.run_id }}}}"


def _top_level_key(lines: list[str], key_re: re.Pattern[str]) -> tuple[int, re.Match[str]] | None:
    """The index of the first line that key_re matches, and its match, or None if no line matches."""
    for index, line in enumerate(lines):
        match = key_re.fullmatch(line.rstrip())
        if match:
            return index, match
    return None


def _concurrency_values(lines: list[str], found_key: tuple[int, re.Match[str]]) -> dict[str, str] | None:
    """The keys and values of the top-level ``concurrency`` block that found_key found, or None if it's on one line."""
    index, match = found_key
    if match.group(2):
        return None
    values: dict[str, str] = {}
    # Only the block's own entries count, at the indent of its first, so a line
    # of a block scalar, such as a folded group, isn't read as a key.
    entry_indent: int | None = None
    for line in lines[index + 1 :]:
        if not line.strip():
            continue
        if not line[0].isspace():
            break
        indent = len(line) - len(line.lstrip())
        if entry_indent is None:
            entry_indent = indent
        if indent != entry_indent:
            continue
        key = _KEY_RE.fullmatch(line.strip())
        if key:
            values.setdefault(key.group(2), _unquote(key.group(3)))
    return values


def queue_problems(lines: list[str]) -> list[str]:
    """What in the top-level ``concurrency`` of a workflow lets a newer waiting run cancel an older one.

    A group keeps only one waiting run unless it sets ``queue: max``, and
    ``cancel-in-progress: true`` would cancel the running one."""
    found_key = _top_level_key(lines, _CONCURRENCY_RE)
    if found_key is None:
        return []
    values = _concurrency_values(lines, found_key)
    if values is None:
        return ["has its top-level `concurrency` on one line: write it as a block with `group` and `queue: max`"]
    found: list[str] = []
    if values.get("queue") != "max":
        found.append(
            "doesn't set `queue: max` in its top-level `concurrency`, so a newer waiting run cancels an older one"
        )
    if values.get("cancel-in-progress", "false") != "false":
        found.append("doesn't set `cancel-in-progress: false` in its top-level `concurrency`")
    return found


def concurrency_problems(lines: list[str], file: str) -> list[str]:
    """What in the top-level ``concurrency`` of the workflow in file keeps a push to a pull
    request from cancelling the run of its earlier commit, or lets any other run be cancelled."""
    found_key = _top_level_key(lines, _CONCURRENCY_RE)
    if found_key is None:
        return [
            "has no top-level `concurrency`, so a push to a pull request doesn't cancel the run of its earlier commit"
        ]
    values = _concurrency_values(lines, found_key)
    if values is None:
        return [
            "has its top-level `concurrency` on one line: write it as a block with `group` and `cancel-in-progress`"
        ]
    found: list[str] = []
    # Only the standard group, up to its spacing, as the command can't evaluate an expression.
    standard = concurrency_group(file)
    if " ".join(values.get("group", "").split()) != standard:
        found.append(f"has a `concurrency` `group` other than the standard `{standard}`")
    if values.get("cancel-in-progress") != "true":
        found.append("doesn't set `cancel-in-progress: true` in its top-level `concurrency`")
    return found


def env_problems(lines: list[str], required: tuple[tuple[str, str], ...]) -> list[str]:
    """What in the top-level ``env`` of a workflow misses any (name, value) in ``required``."""
    if not required:
        return []
    expected = ", ".join(f'`{name}: "{value}"`' for name, value in required)
    found_key = _top_level_key(lines, _ENV_RE)
    if found_key is None:
        return [f"has no top-level `env` setting {expected}"]
    index, match = found_key
    if match.group(2):
        return [f"has its top-level `env` on one line: write it as a block setting {expected}"]
    values: dict[str, str] = {}
    entry_indent: int | None = None
    for line in lines[index + 1 :]:
        if not line.strip():
            continue
        if not line[0].isspace():
            break
        indent = len(line) - len(line.lstrip())
        if entry_indent is None:
            entry_indent = indent
        if indent != entry_indent:
            continue
        key = _KEY_RE.fullmatch(line.strip())
        if key:
            values.setdefault(key.group(2), _unquote(key.group(3)))
    return [
        f'doesn\'t set `{name}: "{value}"` in its top-level `env`'
        for name, value in required
        if values.get(name) != value
    ]


def permissions_problems(lines: list[str]) -> list[str]:
    """What keeps a workflow's top-level ``permissions`` from being ``{}``, which
    leaves a job without its own ``permissions`` no ``GITHUB_TOKEN`` permissions."""
    for line in lines:
        match = _PERMISSIONS_RE.fullmatch(line.rstrip())
        if match:
            break
    else:
        return [
            "has no top-level `permissions: {}`, so a job without its own `permissions`"
            " gets the repository's default `GITHUB_TOKEN` permissions"
        ]
    if "".join(match.group(2).split()) != "{}":
        return ["has a top-level `permissions` other than `{}`: give each job its own `permissions` instead"]
    return []


def jactionlint_problems(root: Path) -> list[str]:
    """What keeps root's jactionlint config from having the standard contents, up to
    comments, whitespace and quoting. Raises OSError or UnicodeDecodeError if it can't be read
    (but for a missing file), and YamlError, naming the file, if it can't be parsed."""
    shown = JACTIONLINT_FILE.as_posix()
    try:
        text = (root / JACTIONLINT_FILE).read_text(encoding="utf-8")
    except UnicodeDecodeError as error:
        raise UnicodeDecodeError(
            error.encoding, error.object, error.start, error.end, f"{shown}: {error.reason}"
        ) from error
    except FileNotFoundError:
        return [
            f"There's no `{shown}`, which `just lint-workflows` runs jactionlint with."
            f" Copy it from {JACTIONLINT_SOURCE}."
        ]
    try:
        found = parse(text)
    except YamlError as error:
        raise YamlError(f"{shown}: {error}") from error
    # block_yaml keeps a block scalar's text only roughly (it drops a line that looks
    # like a comment), and the standard has none, so any block scalar is a difference.
    block_scalar = any(_BLOCK_SCALAR_RE.fullmatch(without_comment(line).rstrip()) for line in text.splitlines())
    if block_scalar or found != parse(JACTIONLINT):
        return [
            f"`{shown}` differs from the standard, other than in comments, whitespace and quoting."
            f" Copy it from {JACTIONLINT_SOURCE}."
        ]
    return []


def _lines(path: Path) -> list[str]:
    return [without_comment(line) for line in path.read_text(encoding="utf-8").splitlines()]


def problems(root: Path, settings: Settings) -> list[str]:
    """What in root's workflows and jactionlint config breaks the standard. Raises
    OSError or UnicodeDecodeError if a file can't be read, and YamlError if the
    jactionlint config can't be parsed."""
    found: list[str] = []
    # Every workflow, standard or not, lays out its jobs as the commands that read them need,
    # streams Python's output and gives a job no permissions it doesn't ask for.
    unreadable: set[str] = set()
    for path in sorted((root / WORKFLOWS).glob("*.y*ml")):
        lines = _lines(path)
        layout = layout_problems(lines)
        if layout:
            unreadable.add(path.name)
        shown = f"{WORKFLOWS.as_posix()}/{path.name}"
        found += [
            f"`{shown}` {problem}." for problem in layout + env_problems(lines, ENV) + permissions_problems(lines)
        ]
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
        if workflow.cancels_superseded_runs:
            found += [f"`{shown}` {problem}." for problem in concurrency_problems(lines, workflow.file)]
        if workflow.queues_runs:
            found += [f"`{shown}` {problem}." for problem in queue_problems(lines)]
        if workflow.file not in unreadable:
            by_id = {job.id: job for job in jobs(workflow.file, lines)}
            found += [f"`{shown}` has no `{job}` job." for job in settings.jobs(workflow) if job not in by_id]
            found += [
                f"`{shown}`'s `{job}` job doesn't check out with `fetch-depth: 0`, so its checkout lacks the history "
                "it needs."
                for job in workflow.full_history
                if job in by_id and not by_id[job].full_history
            ]
    return found + jactionlint_problems(root)


def _why_not_standard(workflow: Workflow, settings: Settings) -> str:
    """Why a workflow of the standard isn't standard for the project, for the list of extras."""
    if workflow.file in settings.omit:
        return f", which {WHERE} omit lists"
    if workflow.feature == config.GITHUB_RELEASES:
        return f", standard only with a table in [tool.repoutils.{config.GITHUB_RELEASES}]"
    return f", standard only with the `{workflow.feature}` feature"


def extras(root: Path, settings: Settings) -> list[str]:
    """What root's workflows have beyond the standard: each workflow that isn't standard
    for the project, with its jobs, and each standard workflow's jobs that aren't standard.
    Raises OSError or UnicodeDecodeError if a workflow can't be read."""
    standard = {workflow.file: workflow for workflow in settings.standard()}
    found: list[str] = []
    for path in sorted((root / WORKFLOWS).glob("*.y*ml")):
        lines = _lines(path)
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
    except (OSError, UnicodeDecodeError, YamlError) as error:
        print(f"repoutils check-workflows: {error}", file=sys.stderr)
        return 1
    if not found:
        print(
            "The project has the standard workflows, with their names, actions and jobs,"
            " and the standard jactionlint config."
        )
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
        " a standard action in omit-actions, and a standard job in omit-jobs."
    )
    if more is not None:
        _print_extras(more)
    return 0 if exit_zero else 1


def run(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(prog="repoutils check-workflows", description=summary(__doc__))
    parser.add_argument(
        "--exit-zero",
        action="store_true",
        help="report, but exit 0 even if the workflows break the standard (not if a file can't be read or parsed)",
    )
    parser.add_argument(
        "--extras",
        action="store_true",
        help="also list the workflows, and the jobs of standard workflows, that the project has beyond the standard",
    )
    args = parser.parse_args(argv)
    return main(args.exit_zero, show_extras=args.extras)
