"""Check a repository's open issues against the label rules pyproject.toml
gives, and report each one that breaks them or has a blank body.

Each rule is a ``[[tool.repoutils.label-groups]]`` entry for the labels whose
names start with its ``prefix`` and a colon, such as ``type:bug`` for
``prefix = "type"``. The labels of a group are the ones
``[[tool.repoutils.labels]]`` defines, and names match regardless of case.

- ``required`` (default ``false``): an open issue must have a label of the group.
- ``exclusive`` (default ``false``): an issue may have at most one label of the group.
- ``not-on`` (default ``[]``): the issues the group doesn't apply to, which
  needn't have its label and mustn't have one. ``parent`` means an issue with
  sub-issues, and any other entry names a label.

``check`` reports an open issue (pull requests aside) that has no labels, lacks
a required group, has more than one label of an exclusive group, has a label of
a group that ``[[tool.repoutils.labels]]`` doesn't define, has a label of a
group that ``not-on`` excludes it from, or has a blank body (empty, whitespace,
or only HTML comments, as an untouched issue template leaves it). It prints a
Markdown report, or JSON with ``--format json``, and exits 1 if any issue breaks
a rule. Stdlib-only, like every repoutils command."""

import argparse
import json
import os
import re
from collections.abc import Iterable, Sequence
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from repoutils import config, github
from repoutils.commands import labels as labels_command
from repoutils.docstrings import summary

TABLE = "[[tool.repoutils.label-groups]]"
# The not-on entry that means an issue with sub-issues.
PARENT = "parent"
# Issues per page of the list (GitHub's most).
PER_PAGE = 100
_SETTINGS = {"prefix", "required", "exclusive", "not-on"}
# An HTML comment, or one left open at the end of the body, which GitHub also hides.
_COMMENT_RE = re.compile(r"<!--.*?(?:-->|\Z)", re.DOTALL)
# The characters that could make an issue's title Markdown, such as a link.
_MARKDOWN_RE = re.compile(r"([\\`*_{}\[\]<>()#+\-!|~])")


@dataclass(frozen=True)
class Group:
    prefix: str
    # The names of the labels of the group, as [[tool.repoutils.labels]] gives them.
    labels: tuple[str, ...]
    required: bool = False
    exclusive: bool = False
    # Lowercase label names, and PARENT.
    not_on: frozenset[str] = frozenset()

    def has(self, label: str) -> bool:
        """Whether label is named as a label of this group, defined or not."""
        return label.lower().startswith(f"{self.prefix.lower()}:")


@dataclass(frozen=True)
class Violation:
    # unlabelled, missing, multiple, undefined, not-on or blank-body.
    kind: str
    # The group's prefix, or None for unlabelled and blank-body.
    group: str | None = None
    # The issue's labels the violation is about, if any.
    labels: list[str] = field(default_factory=lambda: [])

    def describe(self) -> str:
        names = ", ".join(f"`{name}`" for name in self.labels)
        return {
            "unlabelled": "has no labels",
            "missing": f"has no `{self.group}:` label",
            "multiple": f"has more than one `{self.group}:` label: {names}",
            "undefined": f"has a `{self.group}:` label that pyproject.toml doesn't define: {names}",
            "not-on": f"mustn't have a `{self.group}:` label: {names}",
            "blank-body": "has a blank body",
        }[self.kind]


@dataclass(frozen=True)
class Report:
    number: int
    title: str
    url: str
    violations: list[Violation]


def load_groups(root: Path = Path()) -> list[Group]:
    """The label groups ``root/pyproject.toml`` defines, raising config.ConfigError if they're malformed."""
    entries = config.load(root).get("label-groups", [])
    if not isinstance(entries, list) or not all(isinstance(entry, dict) for entry in entries):
        raise config.ConfigError(f"{TABLE} must be an array of tables")
    if not entries:
        return []
    defined = labels_command.load_labels(root)
    names = {label.name.lower() for label in defined}
    groups: list[Group] = []
    for entry in entries:
        prefix = entry.get("prefix")
        if not isinstance(prefix, str) or not prefix.strip() or ":" in prefix:
            raise config.ConfigError(f"every {TABLE} entry needs a non-empty prefix without a colon")
        where = f"{TABLE} {prefix!r}"
        unknown = sorted(set(entry) - _SETTINGS)
        if unknown:
            raise config.ConfigError(f"{where} has unknown setting(s): {', '.join(unknown)}")
        if any(group.prefix.lower() == prefix.lower() for group in groups):
            raise config.ConfigError(f"{where} is defined twice (prefixes ignore case)")
        not_on = config.string_list(entry, "not-on", [], where)
        for name in not_on:
            if name != PARENT and name.lower() not in names:
                raise config.ConfigError(
                    f"{where} not-on names {name!r}, which is neither {PARENT!r} nor a label "
                    "[[tool.repoutils.labels]] defines"
                )
        group = Group(
            prefix,
            tuple(label.name for label in defined if label.name.lower().startswith(f"{prefix.lower()}:")),
            required=config.boolean(entry, "required", False, where),
            exclusive=config.boolean(entry, "exclusive", False, where),
            not_on=frozenset(name if name == PARENT else name.lower() for name in not_on),
        )
        if not group.labels:
            raise config.ConfigError(f"{where} has no labels: [[tool.repoutils.labels]] defines none named {prefix}:")
        if any(group.has(name) for name in not_on if name != PARENT):
            raise config.ConfigError(f"{where} not-on names a label of the group itself")
        groups.append(group)
    return groups


def blank(body: str | None) -> bool:
    """Whether an issue's body is empty, or holds only whitespace and HTML comments."""
    return not _COMMENT_RE.sub("", body or "").strip()


def violations(issue: dict[str, Any], groups: Iterable[Group]) -> list[Violation]:
    """What in issue (from GitHub's issues API) breaks the rules of groups."""
    names: list[str] = [label["name"] for label in issue.get("labels") or []]
    found: list[Violation] = []
    if not names:
        found.append(Violation("unlabelled"))
    else:
        lowered = {name.lower() for name in names}
        if (issue.get("sub_issues_summary") or {}).get("total", 0) > 0:
            lowered.add(PARENT)
        for group in groups:
            ours = [name for name in names if group.has(name)]
            if group.not_on & lowered:
                if ours:
                    found.append(Violation("not-on", group.prefix, ours))
                continue
            defined = {label.lower() for label in group.labels}
            undefined = [name for name in ours if name.lower() not in defined]
            if undefined:
                found.append(Violation("undefined", group.prefix, undefined))
            if group.required and not ours:
                found.append(Violation("missing", group.prefix))
            if group.exclusive and len(ours) > 1:
                found.append(Violation("multiple", group.prefix, ours))
    if blank(issue.get("body")):
        found.append(Violation("blank-body"))
    return found


def open_issues(repo: str, token: str) -> list[dict[str, Any]]:
    """The repository's open issues, oldest first, leaving out pull requests."""
    url = f"{github.API_URL}/repos/{repo}/issues?state=open&sort=created&direction=asc"
    return [issue for issue in github.paginate(url, token, per_page=PER_PAGE) if "pull_request" not in issue]


def reports(issues: Iterable[dict[str, Any]], groups: Sequence[Group]) -> list[Report]:
    """A report for each of issues that breaks a rule."""
    found = []
    for issue in issues:
        broken = violations(issue, groups)
        if broken:
            found.append(Report(issue["number"], issue["title"], issue["html_url"], broken))
    return found


def markdown(repo: str, found: Sequence[Report], total: int) -> str:
    """found as a Markdown list, with a line that counts them out of total open issues."""
    lines = []
    for report in found:
        title = _MARKDOWN_RE.sub(r"\\\1", " ".join(report.title.split()))
        lines.append(f"- [#{report.number}]({report.url}) {title}")
        lines += [f"  - {violation.describe()}" for violation in report.violations]
    if found:
        lines += ["", f"{len(found)} of {total} open issue(s) in {repo} break the label rules or have a blank body."]
    else:
        lines.append(f"All {total} open issue(s) in {repo} meet the label rules and have a body.")
    return "".join(f"{line}\n" for line in lines)


def as_json(found: Sequence[Report]) -> str:
    return json.dumps([asdict(report) for report in found], indent=2) + "\n"


def check(repo: str, token: str, groups: Sequence[Group], *, fmt: str, output: Path | None, exit_zero: bool) -> int:
    issues = open_issues(repo, token)
    found = reports(issues, groups)
    text = as_json(found) if fmt == "json" else markdown(repo, found, len(issues))
    if output is None:
        print(text, end="")
    else:
        output.write_text(text, encoding="utf-8")
        print(f"{len(found)} of {len(issues)} open issue(s) in {repo} break the label rules; see {output}.")
    return 1 if found and not exit_zero else 0


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(prog="repoutils issues", description=summary(__doc__))
    subparsers = parser.add_subparsers(dest="mode", required=True, metavar="{check}")
    check_parser = subparsers.add_parser(
        "check",
        help="report open issues that break the label rules or have a blank body",
        description=f"Report open issues that break the rules of {TABLE} in pyproject.toml, "
        "have no labels, or have a blank body.",
        epilog="Reads issues with $GITHUB_TOKEN, defaulting to `gh auth token`; needs issues: read.",
    )
    check_parser.add_argument(
        "--repo",
        default=os.environ.get("GITHUB_REPOSITORY"),
        help="owner/name (default: $GITHUB_REPOSITORY, else gh's current repo)",
    )
    check_parser.add_argument("--format", choices=["markdown", "json"], default="markdown", help="report format")
    check_parser.add_argument("--output", type=Path, help="write the report to this file instead of printing it")
    check_parser.add_argument(
        "--exit-zero",
        action="store_true",
        help="exit 0 even if an issue breaks a rule (an error still exits non-zero)",
    )
    args = parser.parse_args(argv)

    def go() -> int:
        groups = load_groups()
        token = github.token()
        repo = github.repo(args.repo)
        return check(repo, token, groups, fmt=args.format, output=args.output, exit_zero=args.exit_zero)

    return github.guarded("", go)


run = main
