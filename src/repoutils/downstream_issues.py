"""`downstream upgrade-issues`, which makes sure that each downstream
repository has an open upgrade issue for the upstream, kept apart from the
command for length.

For each repository that the upstream's DOWNSTREAM_REPOS variable names, it
creates the `upgrade:<name>` label if the repository lacks it, and an issue
with that label if none is open, then prints each open upgrade issue. A
release's `downstream bump --pr` closes those issues, so the next one needs a
new issue. Stdlib-only, like every repoutils module."""

import sys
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


def title(upstream: str) -> str:
    """The title of an upgrade issue that upgrade_issues creates."""
    return f"Tracking issue for next upgrade of {upstream.rsplit('/', 1)[-1]}"


def variable(upstream: str, token: str) -> str:
    """The value of upstream's DOWNSTREAM_REPOS Actions variable, raising
    ValueError if upstream has no such variable, or the token can't read it."""
    try:
        found: dict[str, Any] = github.request(
            "GET", f"{github.API_URL}/repos/{upstream}/actions/variables/{VARIABLE}", token
        )
    except urllib.error.HTTPError as e:
        if e.code != 404:
            raise
        e.close()
        # GitHub also answers 404 when the token can't read the variables.
        raise ValueError(
            f"{upstream} has no {VARIABLE} Actions variable, or the token lacks the Variables read permission "
            "on it, so pass --repositories"
        ) from e
    return str(found["value"])


def ensure_label(repo: str, token: str, upstream: str) -> bool:
    """Create upstream's upgrade label in repo if repo lacks it, returning
    whether it created it."""
    label = downstream_prs.upgrade_label(upstream)
    try:
        # GitHub matches the name without regard to case.
        github.request("GET", f"{github.API_URL}/repos/{repo}/labels/{urllib.parse.quote(label, safe='')}", token)
        return False
    except urllib.error.HTTPError as e:
        if e.code != 404:
            raise
        e.close()
    name = upstream.rsplit("/", 1)[-1]
    fields = {"name": label, "color": DEFAULT_COLOR, "description": f"Changes the next upgrade of {name} needs"}
    github.request("POST", f"{github.API_URL}/repos/{repo}/labels", token, json_body=fields)
    return True


def ensure_issues(repo: str, token: str, upstream: str) -> list[Issue]:
    """The open issues in repo with upstream's upgrade label, after creating
    the label if repo lacks it, and an issue with it if none is open."""
    if ensure_label(repo, token, upstream):
        print(f"Created the label {downstream_prs.upgrade_label(upstream)} in {repo}")
    found = downstream_prs.upgrade_issues(repo, token, upstream)
    if found:
        return [Issue(repo, number, created=False) for number in found]
    fields = {"title": title(upstream), "labels": [downstream_prs.upgrade_label(upstream)]}
    created: dict[str, Any] = github.request("POST", f"{github.API_URL}/repos/{repo}/issues", token, json_body=fields)
    return [Issue(repo, int(created["number"]), created=True)]


def upgrade_issues(repositories: list[str], token: str, upstream: str) -> int:
    """Make sure each of repositories has an open upgrade issue for upstream,
    and print each one. Goes on to the next repository if one fails, and
    returns 1 if any failed, else 0."""
    failed = 0
    for repo in repositories:
        try:
            issues = ensure_issues(repo, token, upstream)
        except urllib.error.HTTPError as e:
            with e:
                detail = e.read().decode(errors="replace")
            print(f"{repo} failed: HTTP {e.code} from {e.filename}:\n{detail}", file=sys.stderr)
            failed = 1
            continue
        except (OSError, RuntimeError, ValueError) as e:
            print(f"{repo} failed: {e}", file=sys.stderr)
            failed = 1
            continue
        for issue in issues:
            print(f"{issue.url} ({'created' if issue.created else 'found'})")
    return failed
