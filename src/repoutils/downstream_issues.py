"""`downstream upgrade-issues`, which makes sure that each downstream
repository has an open upgrade issue for the upstream, kept apart from the
command for length.

For each repository that the upstream's DOWNSTREAM_REPOS variable names, it
creates the `upgrade:<name>` label if the repository lacks it, and an issue
with that label if none is open, then prints each open upgrade issue. With
`--list`, it creates nothing, and only prints each open upgrade issue, or that
the repository has none. A release's `downstream bump --pr` closes those issues, so the next one needs a
new issue. Stdlib-only, like every repoutils module."""

import functools
import urllib.error
import urllib.parse
from dataclasses import dataclass
from typing import Any

from repoutils import downstream_prs, github
from repoutils.commands.labels import DEFAULT_COLOR

VARIABLE = "DOWNSTREAM_REPOS"


@dataclass(frozen=True)
class Issue:
    repo: str
    number: int
    created: bool

    @property
    def url(self) -> str:
        return f"https://github.com/{self.repo}/issues/{self.number}"


def title(upstream: str, current: str | None = None) -> str:
    """The title of an upgrade issue that upgrade_issues creates, naming
    current, the upstream's latest release, if it has one. The next release
    may bump any part of the version, so the title can't name it."""
    name = upstream.rsplit("/", 1)[-1]
    after = f" (next version after {current})" if current else ""
    return f"Tracking issue for next upgrade of {name}{after}"


def latest_release(upstream: str, token: str) -> str | None:
    """The version of upstream's latest GitHub release, its tag without a
    leading v, or None if it has none. GitHub also answers 404 when the
    token can't read upstream, so then it reads upstream itself, which
    raises instead."""
    url = f"{github.API_URL}/repos/{upstream}"
    found: dict[str, Any] | None = github.get_or_none(f"{url}/releases/latest", token)
    if found is None:
        github.request("GET", url, token)
        return None
    return str(found["tag_name"]).removeprefix("v")


def variable(upstream: str, token: str) -> str:
    """The value of upstream's DOWNSTREAM_REPOS Actions variable, raising
    ValueError if upstream has no such variable, or the token can't read it."""
    found: dict[str, Any] | None = github.get_or_none(
        f"{github.API_URL}/repos/{upstream}/actions/variables/{VARIABLE}", token
    )
    if found is None:
        # GitHub also answers 404 when the token can't read the variables.
        raise ValueError(
            f"{upstream} has no {VARIABLE} Actions variable, or the token lacks the Variables read permission "
            "on it, so pass --repositories"
        )
    return str(found["value"])


def has_label(repo: str, token: str, upstream: str) -> bool:
    """Whether repo has upstream's upgrade label."""
    label = downstream_prs.upgrade_label(upstream)
    # GitHub matches the name without regard to case.
    return github.exists(f"{github.API_URL}/repos/{repo}/labels/{urllib.parse.quote(label, safe='')}", token)


def ensure_label(repo: str, token: str, upstream: str) -> bool:
    """Create upstream's upgrade label in repo if repo lacks it, returning
    whether it created it."""
    if has_label(repo, token, upstream):
        return False
    label = downstream_prs.upgrade_label(upstream)
    name = upstream.rsplit("/", 1)[-1]
    fields = {"name": label, "color": DEFAULT_COLOR, "description": f"Changes the next upgrade of {name} needs"}
    github.request("POST", f"{github.API_URL}/repos/{repo}/labels", token, json_body=fields)
    return True


def ensure_issues(repo: str, token: str, upstream: str, current: str | None = None) -> list[Issue]:
    """The open issues in repo with upstream's upgrade label, after creating
    the label if repo lacks it, and an issue with it if none is open, titled
    with current, the upstream's latest release."""
    if ensure_label(repo, token, upstream):
        print(f"Created the label {downstream_prs.upgrade_label(upstream)} in {repo}")
    found = downstream_prs.upgrade_issues(repo, token, upstream)
    if found:
        return [Issue(repo, number, created=False) for number in found]
    label = downstream_prs.upgrade_label(upstream)
    fields = {"title": title(upstream, current), "labels": [label]}
    created: dict[str, Any] = github.request("POST", f"{github.API_URL}/repos/{repo}/issues", token, json_body=fields)
    issue = Issue(repo, int(created["number"]), created=True)
    # GitHub drops the labels of a new issue, without an error, unless it
    # counts the token as having push access, which it didn't for a
    # fine-grained token with Contents and Issues write. Adding the label to
    # the issue afterwards needs only Issues write.
    if not _has(label, created.get("labels", [])):
        url = f"{github.API_URL}/repos/{repo}/issues/{issue.number}/labels"
        try:
            added: list[dict[str, Any]] = github.request("POST", url, token, json_body={"labels": [label]})
        except urllib.error.HTTPError as e:
            # GitHub's message names a missing permission.
            raise RuntimeError(
                f"GitHub created {issue.url} without the label {label}, and refused to add it "
                f"(HTTP {e.code}: {github.http_detail(e)}), "
                "so `downstream bump` won't find it: add the label to it by hand"
            ) from e
        if not _has(label, added):
            raise RuntimeError(
                f"GitHub created {issue.url} without the label {label}, and didn't add it, "
                "so `downstream bump` won't find it: add the label to it by hand"
            )
    return [issue]


def _has(label: str, labels: list[dict[str, Any]]) -> bool:
    """Whether labels, as GitHub lists an issue's labels, include label, in any case."""
    return label.lower() in {str(found["name"]).lower() for found in labels}


def upgrade_issues(repositories: list[str], token: str, upstream: str, *, list_only: bool = False) -> int:
    """Make sure each of repositories has an open upgrade issue for upstream,
    and print each one. With list_only, create nothing, and print each open
    upgrade issue, or that the repository has none. Goes on to the next
    repository if one fails, and returns 1 if any failed, else 0."""
    current = None if list_only else latest_release(upstream, token)
    failed = 0
    for repo in repositories:
        if list_only:
            report = functools.partial(_list, repo, token, upstream)
        else:
            report = functools.partial(_report, repo, token, upstream, current)
        failed |= github.guarded(f"{repo} failed: ", report)
    return failed


def _list(repo: str, token: str, upstream: str) -> None:
    found = downstream_prs.upgrade_issues(repo, token, upstream)
    for number in found:
        print(Issue(repo, number, created=False).url)
    if found:
        return
    # A repository with an open issue that has the label has the label too.
    if has_label(repo, token, upstream):
        print(f"{repo} has no open upgrade issue")
    else:
        print(f"{repo} has no open upgrade issue, and lacks the label {downstream_prs.upgrade_label(upstream)}")


def _report(repo: str, token: str, upstream: str, current: str | None) -> None:
    for issue in ensure_issues(repo, token, upstream, current):
        print(f"{issue.url} ({'created' if issue.created else 'found'})")
