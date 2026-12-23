"""The open pull requests from earlier `downstream bump --pr` runs, for
`downstream bump --pr` to rebuild when behind their base, close once its new
pull request supersedes them, or warn on, kept apart from the command for
length.

An earlier bump's pull request has a hidden marker at the start of its body,
and comes from a branch of the downstream's own repository named for the
release it bumps to. A test bump, to a dev version, has a marker and a branch
prefix of its own, so a release's bump and a test bump never see each other's
pull requests. It's untouched when every commit on it is one that
`downstream bump` made, marked with TRAILER, apart from merges of the base
branch that GitHub's Update branch button made.

It also finds the downstream's open upgrade issues, which a release's pull
request closes. Stdlib-only, like every repoutils module."""

import contextlib
import re
import subprocess
import sys
import urllib.error
import urllib.parse
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from repoutils import github, github_comments, pull_request, release_versions

# A commit trailer that marks the commits `bump --pr` makes, so that a later
# bump can tell an untouched bump PR from one a person has added to.
TRAILER = "Bumped-By: repoutils downstream bump"
# The committer of the merge commits that GitHub's Update branch button makes.
_WEB_FLOW = "web-flow"
# GitHub lists at most this many of a pull request's commits.
_MAX_COMMITS = 250
# The start of the note that closes an upgrade issue.
_CLOSES_NOTE_RE = re.compile(r"Closes #(\d+),")


@dataclass(frozen=True)
class Bump:
    """An open pull request from an earlier bump."""

    number: int
    url: str
    branch: str
    base: str
    # The commit at the head of its branch when it was listed.
    head: str
    version: str
    body: str


def kind(version: str) -> str:
    """What starts the branch and the marker name of a bump to version:
    `downstream-test` for a dev version, a test bump, else `downstream`."""
    return "downstream-test" if release_versions.is_dev(version) else "downstream"


def branch_name(package: str, version: str) -> str:
    return f"{kind(version)}/{package}-{version}"


def marker_name(package: str, version: str) -> str:
    """The name of the marker that starts the body of a bump to version's pull request."""
    return f"{kind(version)}-{package}"


def open_bumps(repo: str, token: str, package: str, version: str, marker: str) -> list[Bump]:
    """The open pull requests in repo whose body starts with marker, from a
    branch of repo itself (not a fork) named for a version of package of the
    same kind as version: a dev version for a test bump, else a release."""
    prefix = branch_name(package, version).removesuffix(version)
    test = release_versions.is_dev(version)
    found = []
    for pull in github.paginate(f"{github.API_URL}/repos/{repo}/pulls?state=open", token):
        head = pull["head"]
        source = (head.get("repo") or {}).get("full_name", "")
        ref: str = head["ref"]
        body: str = pull.get("body") or ""
        if source.lower() != repo.lower() or not body.startswith(marker):
            continue
        bumped = ref.removeprefix(prefix)
        if ref == bumped:
            continue
        try:
            # Such as a dev version's, from before test bumps had a branch prefix of their own.
            if release_versions.is_dev(bumped) != test:
                continue
        except ValueError:
            continue
        found.append(
            Bump(
                number=pull["number"],
                url=pull["html_url"],
                branch=ref,
                base=pull["base"]["ref"],
                head=head["sha"],
                version=bumped,
                body=body,
            )
        )
    return found


def _identity(person: dict[str, Any]) -> tuple[str, str, str]:
    return person["name"], person["email"], person["date"]


def _is_bump_commit(commit: dict[str, Any]) -> bool:
    """Whether commit is one that `downstream bump` made: TRAILER is a line
    of its message's last paragraph, and it was committed by its author, at
    the time it was written. An amend or a rebase keeps the trailer and the
    author, but sets a new committer and commit time, so a rebased bump
    counts as another change, even one by GitHub's Update branch button,
    which can't tell it from an amended one."""
    message: str = commit["commit"]["message"]
    git = commit["commit"]
    return (
        len(commit["parents"]) == 1
        and TRAILER in message.strip().split("\n\n")[-1].splitlines()
        and _identity(git["committer"]) == _identity(git["author"])
    )


def _is_update_merge(commit: dict[str, Any], bump: Bump) -> bool:
    """Whether commit is a merge of bump's base branch that GitHub's Update branch button made."""
    message: str = commit["commit"]["message"]
    committer = commit.get("committer") or {}
    return (
        len(commit["parents"]) == 2
        and committer.get("login") == _WEB_FLOW
        and message.strip() == f"Merge branch '{bump.base}' into {bump.branch}"
    )


def untouched(repo: str, token: str, bump: Bump) -> bool:
    """Whether every commit on bump's branch is one `downstream bump` made,
    or an Update branch merge of its base. Judged by the commits, not the
    diff, as a re-lock or a merge changes uv.lock too."""
    commits: list[dict[str, Any]] = list(
        github.paginate(f"{github.API_URL}/repos/{repo}/pulls/{bump.number}/commits", token)
    )
    # GitHub lists no more than this, so there could be others it didn't list.
    if len(commits) >= _MAX_COMMITS:
        return False
    return bool(commits) and all(_is_bump_commit(c) or _is_update_merge(c, bump) for c in commits)


def comment_marker(marker: str, version: str) -> str:
    """The marker that starts the comment a bump to version posts on an
    earlier bump's pull request, so that a rerun doesn't post it again."""
    return f"{marker.removesuffix(' -->')}-{version} -->"


def _comment(repo: str, token: str, bump: Bump, marker: str, body: str) -> None:
    """Post body, which starts with marker, on bump's pull request, unless a
    comment there already starts with marker. Anyone's comment counts, as
    the token that posted an earlier one may not be this one."""
    if not github_comments.marked_comments(repo, bump.number, None, marker, token):
        github.request(
            "POST", f"{github.API_URL}/repos/{repo}/issues/{bump.number}/comments", token, json_body={"body": body}
        )


def supersede(directory: Path, repo: str, token: str, bump: Bump, marker: str, number: int) -> None:
    """Delete bump's branch from the remote of the downstream's checkout in
    directory, unless the branch has moved on from bump.head, then comment
    that pull request number supersedes it, and close it. If the branch has
    moved on, the pull request stays open, for a rerun to judge again."""
    # The lease fails the push if someone pushed to the branch after it was judged untouched.
    lease = f"--force-with-lease=refs/heads/{bump.branch}:{bump.head}"
    try:
        pull_request.git(directory, "push", lease, pull_request.REMOTE, f":refs/heads/{bump.branch}")
    except subprocess.CalledProcessError as e:
        raise RuntimeError(f"Deleting the branch {bump.branch} failed, so it's still open:\n{e.stderr}") from e
    # Deleting the branch closes the pull request too, but not at once.
    # Commented first, so a pull request is never closed without saying what supersedes it.
    _comment(repo, token, bump, marker, f"{marker}\nSuperseded by #{number}.")
    github.request("PATCH", f"{github.API_URL}/repos/{repo}/pulls/{bump.number}", token, json_body={"state": "closed"})


def upgrade_label(upstream: str) -> str:
    """The label of the issues in a downstream that track what upgrading to a
    release of upstream, an owner/name, needs: `upgrade:<name>`."""
    return f"upgrade:{upstream.rsplit('/', 1)[-1]}"


def upgrade_issues(repo: str, token: str, upstream: str) -> list[int]:
    """The numbers of the open issues in repo, lowest first, that have
    upstream's upgrade label. GitHub lists pull requests as issues too, but
    leaves them out here."""
    label = urllib.parse.quote(upgrade_label(upstream), safe="")
    issues = github.paginate(f"{github.API_URL}/repos/{repo}/issues?state=open&labels={label}", token)
    return sorted(int(issue["number"]) for issue in issues if "pull_request" not in issue)


def behind(repo: str, token: str, bump: Bump) -> str | None:
    """The commit that bump's base branch is at, if the base branch has
    commits that bump.head lacks, else None."""
    base = urllib.parse.quote(bump.base, safe="")
    head = urllib.parse.quote(bump.head, safe="")
    compared: dict[str, Any] = github.request("GET", f"{github.API_URL}/repos/{repo}/compare/{base}...{head}", token)
    return str(compared["base_commit"]["sha"]) if int(compared["behind_by"]) > 0 else None


def rebuild(
    directory: Path,
    repo: str,
    token: str,
    bump: Bump,
    *,
    paths: list[str],
    title: str,
    message: str,
    body: str,
) -> None:
    """Commit paths to bump's branch from the current base in directory,
    update bump's pull request body, and force-push the branch with a lease
    against bump.head. If the push doesn't happen, put the branch here back
    as it was, so a rerun can rebuild it, and put back the body it replaced,
    unless someone has edited it since."""
    url = f"{github.API_URL}/repos/{repo}/pulls/{bump.number}"
    # The body that update_body replaced, and the commit the rebuild made, if update_body ran.
    replaced: list[str] = []
    made: list[str] = []

    def update_body() -> None:
        made.append(pull_request.git(directory, "rev-parse", "HEAD"))
        # Before the push, so a rerun, which sees a branch that is no longer behind, never keeps the old body.
        replaced.append(github.request("GET", url, token).get("body") or "")
        github.request("PATCH", url, token, json_body={"body": body})

    here = pull_request.git(directory, "branch", "--list", "--format=%(objectname)", bump.branch)
    # Where the rebuild starts the branch.
    start = pull_request.git(directory, "rev-parse", "HEAD")
    try:
        pull_request.commit_and_push(
            directory,
            bump.branch,
            bump.base,
            paths=paths,
            title=title,
            message=message,
            lease=bump.head,
            before_push=update_body,
        )
    except Exception as e:
        # Switching back to the base runs last, even after a failed push, whose error it then hides.
        switched_back = not (isinstance(e, subprocess.CalledProcessError) and e.cmd == ["git", "switch", bump.base])
        pushed = not switched_back and e.__context__ is None
        if not pushed:
            # Not while the branch is still checked out, as update-ref would move or delete it under the
            # working tree, and only if the branch is still where the rebuild left it.
            if switched_back:
                ref = f"refs/heads/{bump.branch}"
                left = made[0] if made else start
                with contextlib.suppress(subprocess.CalledProcessError):
                    if here:
                        pull_request.git(directory, "update-ref", ref, here, left)
                    else:
                        pull_request.git(directory, "update-ref", "-d", ref, left)
            if replaced and github.request("GET", url, token).get("body") == body:
                github.request("PATCH", url, token, json_body={"body": replaced[0]})
        if isinstance(e, subprocess.CalledProcessError):
            raise RuntimeError(f"Rebuilding {bump.branch} failed, so {bump.url} wasn't updated:\n{e.stderr}") from e
        raise


def warn(repo: str, token: str, bump: Bump, marker: str, number: int, package: str, version: str) -> None:
    """Comment on bump's pull request that pull request number bumps package
    to version, and that its other changes probably need moving across."""
    _comment(
        repo,
        token,
        bump,
        marker,
        f"{marker}\n#{number} bumps {package} to {version}. "
        "This pull request has commits that `repoutils downstream bump` didn't make, so it stays open, "
        f"but its changes probably need moving across to #{number}.",
    )


def warn_stale(repo: str, token: str, bump: Bump, marker: str) -> None:
    """Comment on bump's pull request that its base branch has moved on,
    but it wasn't rebuilt because it has commits that `downstream bump`
    didn't make."""
    _comment(
        repo,
        token,
        bump,
        marker,
        f"{marker}\n`{bump.base}` has moved on since this pull request was opened, "
        "but it has commits that `repoutils downstream bump` didn't make, so it wasn't rebuilt.",
    )


def report_stale(repo: str, token: str, current: Bump, version: str, marker: str) -> int:
    """Comment on current that its base moved on, but it wasn't rebuilt as it
    has other commits. Returns 1 if that failed, after reporting it."""
    stale_marker = comment_marker(marker, f"{version}-stale")
    try:
        warn_stale(repo, token, current, stale_marker)
    except urllib.error.HTTPError as e:
        with e:
            detail = e.read().decode(errors="replace")
        print(f"Commenting on {current.url} failed: HTTP {e.code}:\n{detail}", file=sys.stderr)
        return 1
    except (OSError, RuntimeError, ValueError) as e:
        print(f"Commenting on {current.url} failed: {e}", file=sys.stderr)
        return 1
    return 0


def add_notes(repo: str, token: str, number: int, html_url: str, notes: list[str]) -> int:
    """Add each paragraph in notes that the body of pull request number, at
    html_url, lacks to its end, as an earlier pull request may have gained
    other commits, or an upgrade issue been opened, since the run that opened
    it. Returns 1 if that failed, after reporting it."""
    if not notes:
        return 0
    url = f"{github.API_URL}/repos/{repo}/pulls/{number}"
    try:
        # Read again, as someone may have edited it since it was listed, and PATCH replaces it all.
        body: str = github.request("GET", url, token).get("body") or ""
        if missing := [note for note in notes if note not in body and not _closes_already(note, body)]:
            github.request("PATCH", url, token, json_body={"body": body.rstrip() + "\n\n" + "\n\n".join(missing)})
    except urllib.error.HTTPError as e:
        with e:
            detail = e.read().decode(errors="replace")
        print(f"Adding notes to the body of {html_url} failed: HTTP {e.code}:\n{detail}", file=sys.stderr)
        return 1
    except (OSError, RuntimeError, ValueError) as e:
        print(f"Adding notes to the body of {html_url} failed: {e}", file=sys.stderr)
        return 1
    return 0


def _closes_already(note: str, body: str) -> bool:
    """Whether note closes an issue that body already closes, in any wording GitHub accepts."""
    if not (match := _CLOSES_NOTE_RE.match(note)):
        return False
    return re.search(rf"\b(?:close[sd]?|fix(?:e[sd])?|resolve[sd]?):?\s+#{match[1]}\b", body, re.IGNORECASE) is not None


def body_notes(package: str, upstream: str, kept: list[Bump], closing: list[int]) -> list[str]:
    """The paragraphs for a bump pull request's body on each earlier one in
    kept, which it leaves open, and on each upgrade issue in closing, which it
    closes."""
    label = upgrade_label(upstream)
    return [
        f"#{b.number} bumps {package} to {b.version}, and stays open, as it has commits that "
        "`repoutils downstream bump` didn't make. Its changes probably need moving across."
        for b in kept
    ] + [
        f"Closes #{number}, which has the `{label}` label. Read it for the changes that the upgrade needs "
        "beyond this bump."
        for number in closing
    ]


def follow_up(
    directory: Path,
    repo: str,
    token: str,
    earlier: list[Bump],
    kept: list[Bump],
    number: int,
    package: str,
    version: str,
    marker: str,
) -> int:
    """Close each earlier bump pull request that pull request number
    supersedes, and comment on each in kept, which has commits that bump
    didn't make, rather than close it. Goes on to the next one if one fails,
    and returns 1 if any did."""
    marked = comment_marker(marker, version)
    failed = 0
    for bump in earlier:
        try:
            if bump in kept:
                warn(repo, token, bump, marked, number, package, version)
                print(f"Left {bump.url} open, as it has other commits, and commented that #{number} bumps {version}")
            else:
                supersede(directory, repo, token, bump, marked, number)
                print(f"Closed {bump.url}, which #{number} supersedes, and deleted its branch")
        except urllib.error.HTTPError as e:
            with e:
                detail = e.read().decode(errors="replace")
            print(f"Handling {bump.url} failed: HTTP {e.code} from {e.filename}:\n{detail}", file=sys.stderr)
            failed = 1
        except (OSError, RuntimeError, ValueError) as e:
            print(f"Handling {bump.url} failed: {e}", file=sys.stderr)
            failed = 1
    return failed
