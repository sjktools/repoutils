"""Constants, helpers and fakes that the tests of `repoutils downstream bump` share."""

import re
import subprocess
import urllib.parse
from pathlib import Path
from typing import Any

import pytest

from repoutils import downstream_actions, downstream_pins, github, pypi_provenance
from repoutils.commands import downstream

API = f"{github.API_URL}/repos/d/down"


BRANCH = "downstream/pkg-0.4.0"


MARKER = "<!-- up-downstream-pkg -->"


UPSTREAM = '[project]\nname = "pkg"\n\n[tool.repoutils]\ncomment-prefix = "up"\n'


DOWNSTREAM = """\
[build-system]
requires = ["hatchling", "pkg==0.3.0"]

[project]
name = "down"

[dependency-groups]
pkg = ["pkg>=0.3.0"]
"""


ACTIONS_LOCK = Path(".github/workflows/actions.lock")


ACTIONS_LOCK_TEXT = (
    "workflows:\n    '.github/workflows/ci.yml':\n        - 'actions/checkout@v7.0.1'\n"
    "        - 'u/up/.github/actions/a@v0.3.0'\n        - 'u/up/.github/actions/b@v0.3.0'\n"
)


WORKFLOW = """\
jobs:
  bump:
    steps:
      - uses: actions/checkout@v7.0.1
      - uses: u/up/.github/actions/a@v0.3.0
      - uses: u/up/.github/actions/a@v0.3.0
      - uses: u/up/.github/actions/b@v0.3.0
"""


def with_actions(root: Path, workflow: str = WORKFLOW) -> Path:
    """Commit a workflow that uses the upstream's actions, and an actions.lock, to the downstream root."""
    (root / ".github/workflows").mkdir(parents=True)
    (root / ".github/workflows/ci.yml").write_text(workflow)
    (root / ACTIONS_LOCK).write_text(ACTIONS_LOCK_TEXT)
    git(root, "add", "--all")
    git(root, "commit", "--quiet", "--message", "actions")
    return root


def lock_text(version: str) -> str:
    return f'version = 1\n\n[[package]]\nname = "pkg"\nversion = "{version}"\n'


def git(root: Path, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=root, check=True, capture_output=True, text=True).stdout.strip()


def make_upstream(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """The upstream's checkout, the current directory, with the downstream's
    checkout in down/, committed on main, with a bare repository as its origin."""
    root = tmp_path / "up"
    root.mkdir()
    (root / "pyproject.toml").write_text(UPSTREAM)
    monkeypatch.chdir(root)
    monkeypatch.setenv("GITHUB_TOKEN", "tok")
    monkeypatch.setenv("GITHUB_REPOSITORY", "u/up")
    # Git variables, such as a hook's, that would point Git at another repository.
    for name in (
        "GITHUB_RUN_ID",
        "GITHUB_SERVER_URL",
        "GIT_DIR",
        "GIT_WORK_TREE",
        "GIT_INDEX_FILE",
        "GIT_COMMON_DIR",
        "GIT_OBJECT_DIRECTORY",
        "GIT_ALTERNATE_OBJECT_DIRECTORIES",
        "GIT_PREFIX",
    ):
        monkeypatch.delenv(name, raising=False)
    for name, value in {
        "GIT_AUTHOR_NAME": "a",
        "GIT_COMMITTER_NAME": "a",
        "GIT_AUTHOR_EMAIL": "a@b",
        "GIT_COMMITTER_EMAIL": "a@b",
    }.items():
        monkeypatch.setenv(name, value)
    down = root / "down"
    down.mkdir()
    (down / "pyproject.toml").write_text(DOWNSTREAM)
    (down / "uv.lock").write_text(lock_text("0.3.0"))
    origin = tmp_path / "down-origin.git"
    for args in (
        ["init", "--quiet", "--bare", str(origin)],
        ["init", "--quiet", "--initial-branch=main"],
        ["remote", "add", "origin", str(origin)],
        ["add", "--all"],
        ["commit", "--quiet", "--message", "start"],
    ):
        subprocess.run(["git", *args], cwd=down, check=True)
    return root


def pull(
    number: int,
    branch: str,
    *,
    body: str | None = MARKER,
    source: str | None = "d/down",
    sha: str = "a" * 40,
    base: str = "main",
) -> dict[str, Any]:
    """An open pull request as GitHub's API lists it."""
    return {
        "number": number,
        "html_url": f"https://github.com/d/down/pull/{number}",
        "body": body,
        "head": {"ref": branch, "sha": sha, "repo": {"full_name": source} if source else None},
        "base": {"ref": base},
        "user": {"login": "bot"},
    }


def commit(
    message: str,
    *,
    parents: int = 1,
    committer: str | None = "bot",
    git_committer: str = "bot",
    committed: str = "2026-11-21T00:00:00Z",
) -> dict[str, Any]:
    """A commit as GitHub's API lists a pull request's, made by bot unless
    git_committer says otherwise, and committer, its GitHub account."""
    return {
        "commit": {
            "message": message,
            "author": {"name": "bot", "email": "bot@example.com", "date": "2026-11-21T00:00:00Z"},
            "committer": {"name": git_committer, "email": f"{git_committer}@example.com", "date": committed},
        },
        "parents": [{"sha": "p"}] * parents,
        "committer": {"login": committer} if committer else None,
    }


BUMP_COMMIT = commit(f"Bump pkg to 0.3.5\n\nBumps pkg from 0.3.0 to 0.3.5.\n\n{downstream.TRAILER}")


UPDATE_MERGE = commit(
    "Merge branch 'main' into downstream/pkg-0.3.5", parents=2, committer="web-flow", git_committer="GitHub"
)


# The Update branch button's rebase makes GitHub the committer.
REBASED = commit(BUMP_COMMIT["commit"]["message"], committer="web-flow", git_committer="GitHub")


OLD = "downstream/pkg-0.3.5"


def _page(items: list[Any], url: str) -> list[Any]:
    page = int(urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)["page"][0])
    return items[(page - 1) * 100 : page * 100]


class Fakes:
    """Stands in for PyPI's provenance, uv lock, gh actions-lock and GitHub's pull requests."""

    def __init__(
        self,
        monkeypatch: pytest.MonkeyPatch,
        pulls: list[dict[str, Any]] | None = None,
        commits: dict[int, list[dict[str, Any]]] | None = None,
        behind: dict[str, int] | None = None,
        base_tip: str = "b" * 40,
        issues: list[dict[str, Any]] | None = None,
    ) -> None:
        self.checked: list[tuple[str, str, str]] = []
        self.indexes: list[str] = []
        self.locked: list[tuple[Path, str, str]] = []
        # The roots gh actions-lock ran in, and the roots it verified.
        self.actions_locked: list[Path] = []
        self.verified: list[Path] = []
        self.pulls = pulls or []
        self.commits = commits or {}
        self.behind = behind or {}
        # The commit GitHub says the base branch is at.
        self.base_tip = base_tip
        # The open issues, each with the labels it has.
        self.issues = issues or []
        # The labels that the issues were listed by.
        self.issue_labels: list[str] = []
        self.comments: dict[int, list[dict[str, Any]]] = {}
        # Bodies that someone edited after the pull requests were listed.
        self.bodies: dict[int, str] = {}
        # The requests that change something, in order.
        self.changes: list[tuple[str, str, Any]] = []
        monkeypatch.setattr(pypi_provenance, "check", self.check)
        monkeypatch.setattr(downstream_pins, "lock", self.lock)
        monkeypatch.setattr(downstream_actions, "lock", self.actions_lock)
        monkeypatch.setattr(downstream_actions, "verify", self.verify)
        monkeypatch.setattr(github, "request", self.request)

    @property
    def created(self) -> list[Any]:
        return [body for method, url, body in self.changes if (method, url) == ("POST", "/pulls")]

    def check(self, package: str, version: str, repository: str, index: str) -> list[str]:
        self.checked.append((package, version, repository))
        self.indexes.append(index)
        return [f"pkg-{version}.tar.gz"]

    def lock(self, root: Path, package: str, version: str) -> bool:
        self.locked.append((root, package, version))
        (root / "uv.lock").write_text(lock_text(version))
        return True

    def actions_lock(self, root: Path) -> bool:
        self.actions_locked.append(root)
        (root / ACTIONS_LOCK).write_text(ACTIONS_LOCK_TEXT.replace("v0.3.0", "v0.4.0"))
        return True

    def verify(self, root: Path) -> None:
        self.verified.append(root)

    def request(self, method: str, url: str, token: str, *, json_body: object = None) -> Any:
        assert token == "tok"
        path = url.removeprefix(API).split("?")[0]
        if method == "GET":
            if head := re.fullmatch(rf"{re.escape(API)}/pulls\?state=open&head=d%3A(.+)", url):
                return [p for p in self.pulls if p["head"]["ref"] == urllib.parse.unquote(head[1])]
            if path == "/pulls":
                return _page(self.pulls, url)
            if match := re.fullmatch(r"/pulls/(\d+)", path):
                listed = next(p for p in self.pulls if p["number"] == int(match[1]))
                return {**listed, "body": self.bodies.get(listed["number"], listed["body"])}
            if match := re.fullmatch(r"/pulls/(\d+)/commits", path):
                return _page(self.commits[int(match[1])], url)
            if match := re.fullmatch(r"/compare/(.+)\.\.\.(.+)", path):
                return {
                    "behind_by": self.behind.get(urllib.parse.unquote(match[2]), 0),
                    "base_commit": {"sha": self.base_tip},
                }
            if path == "/issues":
                query = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)
                assert query["state"] == ["open"]
                label = query["labels"][0]
                self.issue_labels.append(label)
                return _page([i for i in self.issues if label in i["labels"]], url)
            match = re.fullmatch(r"/issues/(\d+)/comments", path)
            assert match, url
            return _page(self.comments.get(int(match[1]), []), url)
        self.changes.append((method, path, json_body))
        if (
            method == "PATCH"
            and (match := re.fullmatch(r"/pulls/(\d+)", path))
            and isinstance(json_body, dict)
            and "body" in json_body
        ):
            self.bodies[int(match[1])] = str(json_body["body"])  # pyright: ignore[reportUnknownArgumentType]
        if (method, path) == ("POST", "/pulls"):
            return {"html_url": "https://github.com/d/down/pull/5"}
        return None


def push_old(upstream: Path) -> str:
    """Push an earlier bump's branch, OLD, to the downstream's origin, and return its commit."""
    down = upstream / "down"
    git(down, "push", "--quiet", "origin", f"main:refs/heads/{OLD}")
    return git(down, "rev-parse", "main")


def remote_branches(upstream: Path) -> list[str]:
    return git(upstream / "down", "ls-remote", "--heads", "origin").split()[1::2]


PR_ARGS = ["bump", "--version", "0.4.0", "--directory", "down", "--pr", "--repo", "d/down"]


LINK_4 = (
    "#4 bumps pkg to 0.3.6, and stays open, as it has commits that `repoutils downstream bump` didn't make. "
    "Its changes probably need moving across."
)


def closes(number: int) -> str:
    """The paragraph of a bump pull request's body that closes upgrade issue number."""
    return (
        f"Closes #{number}, which has the `upgrade:up` label. "
        "Read it for the changes that the upgrade needs beyond this bump."
    )


def issue(number: int, *labels: str, pr: bool = False) -> dict[str, Any]:
    """An open issue as GitHub's API lists it, or a pull request, which it lists as an issue too."""
    listed: dict[str, Any] = {"number": number, "labels": list(labels)}
    if pr:
        listed["pull_request"] = {"url": f"{API}/pulls/{number}"}
    return listed


MOVED = WORKFLOW.replace("@v0.3.0", "@v0.4.0")


DEV = "0.4.1.dev5"


DEV_BRANCH = f"downstream-test/pkg-{DEV}"


DEV_MARKER = "<!-- up-downstream-test-pkg -->"


COMMIT = "0123456789abcdef0123456789abcdef01234567"


SOURCE = (
    '\n[[tool.uv.index]]\nname = "testpypi"\nurl = "https://test.pypi.org/simple/"\nexplicit = true\n'
    '\n[tool.uv.sources]\npkg = { index = "testpypi" }\n'
)
