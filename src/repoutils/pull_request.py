"""Open a pull request with a change a command makes, for ``bump-version
--pr``, the commands whose ``bump --pr`` does that (``dependabot-uv``,
``downstream`` and ``github-releases``), and ``implement-issue``, which uses
only ``open_pr``, ``prepare`` and ``create``.

``prepare`` checks, before the command changes anything, that it can commit
to a new branch. ``submit`` then commits the change there, pushes the branch
and opens the pull request into the branch the checkout was on, and switches
back to that branch. The push uses Git's own credentials, and the API
requests the token. Stdlib-only, like every repoutils module."""

import subprocess
import urllib.error
import urllib.parse
from collections.abc import Callable
from pathlib import Path
from typing import Any

from repoutils import checkout, github

# The remote that `bump --pr` pushes its branch to.
REMOTE = "origin"
_DETACHED = "HEAD isn't on a branch, so --pr has no base branch for the pull request"


def git_output(root: Path, *args: str) -> str:
    """The whole output of a Git command run in root, raising CalledProcessError if it fails."""
    # Without the variables that would point Git at another repository than root's.
    env = checkout.git_env()
    return subprocess.run(["git", *args], cwd=root, env=env, check=True, capture_output=True, text=True).stdout


def git(root: Path, *args: str) -> str:
    """The output of a Git command run in root, without surrounding whitespace,
    raising CalledProcessError if it fails."""
    return git_output(root, *args).strip()


def open_pull(repo: str, branch: str, token: str, base: str | None = None) -> dict[str, Any] | None:
    """The open pull request from branch, into base if given, as GitHub's API gives it, if there is one."""
    owner = repo.split("/", 1)[0]
    head = urllib.parse.quote(f"{owner}:{branch}", safe="")
    url = f"{github.API_URL}/repos/{repo}/pulls?state=open&head={head}"
    if base:
        url += f"&base={urllib.parse.quote(base, safe='')}"
    pulls: list[dict[str, Any]] = github.request("GET", url, token)
    return pulls[0] if pulls else None


def open_pr(repo: str, branch: str, token: str, base: str | None = None) -> str | None:
    """The URL of the open pull request from branch, into base if given, if there is one."""
    pull = open_pull(repo, branch, token, base)
    return str(pull["html_url"]) if pull else None


def current_branch(root: Path) -> str:
    """The branch the checkout in root is on, which `--pr` opens its pull
    request into, raising RuntimeError if HEAD isn't on a branch. A pull
    request from the same branch into another base doesn't count as already
    open, so prepare then refuses the branch, rather than the command
    reporting that it has nothing to do."""
    if not (branch := git(root, "branch", "--show-current")):
        raise RuntimeError(_DETACHED)
    return branch


def prepare(root: Path, branch: str, *, allow_existing: bool = False) -> str:
    """The branch the checkout is on, which the pull request from branch goes
    into, raising RuntimeError if branch isn't a valid branch name, the
    working tree has changes, HEAD isn't on a branch, or (unless
    allow_existing) branch already exists here or on REMOTE."""
    if subprocess.run(
        ["git", "check-ref-format", "--branch", branch], cwd=root, env=checkout.git_env(), capture_output=True
    ).returncode:
        raise RuntimeError(f"{branch} isn't a valid Git branch name")
    if git(root, "status", "--porcelain"):
        raise RuntimeError("The working tree has changes, so commit or stash them before --pr")
    base = git(root, "branch", "--show-current")
    if not base:
        raise RuntimeError(_DETACHED)
    if not allow_existing and (
        git(root, "branch", "--list", branch) or git(root, "ls-remote", "--heads", REMOTE, f"refs/heads/{branch}")
    ):
        raise RuntimeError(
            f"Branch {branch} already exists, here or on {REMOTE}, so delete it, or open its pull request by hand"
        )
    return base


def commit_and_push(
    root: Path,
    branch: str,
    base: str,
    *,
    paths: list[str],
    title: str,
    message: str,
    lease: str | None = None,
    before_push: Callable[[], None] | None = None,
) -> None:
    """Commit paths (relative to root) to branch with title and message as
    the commit message, call before_push if given, push it to REMOTE, and
    switch back to base. When lease is given, reset branch if it exists here
    and push with --force-with-lease against lease."""
    git(root, "switch", "--force-create" if lease is not None else "--create", branch)
    try:
        try:
            # Literal, so a path with a glob character in it stages only itself.
            git(root, "--literal-pathspecs", "add", "--all", "--", *paths)
            git(root, "commit", "--message", f"{title}\n\n{message}")
        except subprocess.CalledProcessError:
            # prepare checked the working tree was clean, so this drops only the changes to commit, rather than
            # carrying them back to base, where a rerun would find nothing to change.
            git(root, "reset", "--hard", "--quiet")
            if lease is None:
                # Created just now, and empty, so that a rerun's prepare doesn't find it.
                git(root, "switch", base)
                git(root, "branch", "--delete", "--force", branch)
            raise
        if before_push is not None:
            before_push()
        if lease is None:
            git(root, "push", "--set-upstream", REMOTE, branch)
        else:
            git(root, "push", f"--force-with-lease=refs/heads/{branch}:{lease}", REMOTE, branch)
    finally:
        git(root, "switch", base)


def submit(
    root: Path,
    repo: str,
    token: str,
    *,
    branch: str,
    base: str,
    paths: list[str],
    title: str,
    message: str,
    body: str,
    pr_title: str | None = None,
    draft: bool = False,
) -> str:
    """Commit paths (relative to root) to a new branch with title and message
    as the commit message, push it to REMOTE, switch back to base, and open a
    pull request from branch into base, titled pr_title if given, else
    title, as a draft if draft. Returns the pull request's URL."""
    commit_and_push(root, branch, base, paths=paths, title=title, message=message)
    return create(repo, token, branch=branch, base=base, title=pr_title or title, body=body, draft=draft)


def create(repo: str, token: str, *, branch: str, base: str, title: str, body: str, draft: bool = False) -> str:
    """Open a pull request from the pushed branch into base, as a draft if
    draft, and return its URL. If GitHub refuses, raises RuntimeError saying
    how to open it by hand."""
    try:
        created = github.request(
            "POST",
            f"{github.API_URL}/repos/{repo}/pulls",
            token,
            json_body={"title": title, "head": branch, "base": base, "body": body} | ({"draft": True} if draft else {}),
        )
    except OSError as e:
        reason, detail = str(e), ""
        if isinstance(e, urllib.error.HTTPError):
            with e:
                reason, detail = f"HTTP {e.code}", f":\n{e.read().decode(errors='replace')}"
        # A rerun would stop at the pushed branch, so say how to finish by hand.
        raise RuntimeError(
            f"Pushed {branch}, but opening its pull request failed ({reason}){detail}\n"
            f"Open it at https://github.com/{repo}/compare/{base}...{branch}"
        ) from None
    return str(created["html_url"])
