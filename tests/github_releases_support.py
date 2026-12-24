"""Constants, helpers and fakes that the tests of `repoutils github-releases` share."""

import subprocess
from datetime import UTC, datetime, tzinfo
from pathlib import Path
from typing import Any, override

import pytest

from repoutils import github, pull_request, release_pins

API = github.API_URL
RELEASES = f"{API}/repos/up/stream/releases"
PULLS = f"{API}/repos/o/r/pulls"
NOW = datetime(2026, 11, 19, tzinfo=UTC)
A = "sha256:" + "a" * 64
B = "sha256:" + "b" * 64
PYPROJECT = """\
[tool.repoutils.github-releases.tool]
repo = "up/stream"
file = "pins/tool.toml"
assets = ["tool-*.vsix"]
"""


def make_release(
    tag: str,
    published: str | None,
    *,
    digest: str | None = A,
    draft: bool = False,
    prerelease: bool = False,
) -> dict[str, Any]:
    return {
        "tag_name": tag,
        "published_at": published,
        "draft": draft,
        "prerelease": prerelease,
        "html_url": f"https://github.com/up/stream/releases/tag/{tag}",
        "assets": [
            {"name": f"tool-{tag}.vsix", "digest": digest},
            {"name": "notes.txt", "digest": B},
        ],
    }


class FixedNow(datetime):
    """datetime, with now() fixed at NOW, for the tests that go through run()."""

    @override
    @classmethod
    def now(cls, tz: tzinfo | None = None) -> "FixedNow":
        return cls(NOW.year, NOW.month, NOW.day, tzinfo=UTC)


class FakeGitHub:
    """Answers the releases listing a page at a time, and the pull request listing and creation."""

    def __init__(self, releases: list[dict[str, Any]], open_pulls: list[dict[str, Any]] | None = None) -> None:
        self.releases = releases
        self.open_pulls = open_pulls or []
        self.created: list[Any] = []
        self.urls: list[str] = []

    def request(self, method: str, url: str, token: str, *, json_body: object = None) -> Any:
        assert token == "tok"
        self.urls.append(url)
        if url.startswith(f"{PULLS}?state=open&head="):
            return self.open_pulls
        if (method, url) == ("POST", PULLS):
            self.created.append(json_body)
            return {"html_url": "https://github.com/o/r/pull/5"}
        base, _, query = url.partition("?per_page=")
        assert (method, base) == ("GET", RELEASES)
        size, page = (int(part) for part in query.split("&page="))
        return self.releases[(page - 1) * size : page * size]


def make_cwd(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("GITHUB_TOKEN", "tok")
    (tmp_path / "pyproject.toml").write_text(PYPROJECT)
    return tmp_path


def install(monkeypatch: pytest.MonkeyPatch, fake: FakeGitHub) -> FakeGitHub:
    monkeypatch.setattr(github, "request", fake.request)
    return fake


def pin(root: Path, tag: str) -> None:
    pins = release_pins.Pins("up/stream")
    release_pins.add(pins, tag, {f"tool-{tag}.vsix": A})
    (root / "pins").mkdir(exist_ok=True)
    (root / "pins/tool.toml").write_text(release_pins.render(pins))


# 2.0 is the newest release, but only 1.9 is past the 7-day cooldown.
RELEASES_LIST = [
    make_release("2.1-rc", "2026-11-17T00:00:00Z", prerelease=True),
    make_release("2.2", None, draft=True),
    make_release("2.0", "2026-11-15T00:00:00Z"),
    make_release("1.9", "2026-11-10T00:00:00Z"),
    make_release("1.8", "2026-10-01T00:00:00Z"),
]


def git(root: Path, *args: str) -> str:
    return pull_request.git(root, *args)


def make_project(cwd: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """cwd, pinning 1.8, committed on main, with a bare repository as its origin."""
    pin(cwd, "1.8")
    for name in ("GIT_AUTHOR_NAME", "GIT_COMMITTER_NAME"):
        monkeypatch.setenv(name, "a")
    for name in ("GIT_AUTHOR_EMAIL", "GIT_COMMITTER_EMAIL"):
        monkeypatch.setenv(name, "a@b")
    origin = cwd.parent / f"{cwd.name}-origin.git"
    for args in (
        ["init", "--quiet", "--bare", str(origin)],
        ["init", "--quiet", "--initial-branch=main"],
        ["remote", "add", "origin", str(origin)],
        ["add", "--all"],
        ["commit", "--quiet", "--message", "start"],
    ):
        subprocess.run(["git", *args], cwd=cwd, check=True)
    return cwd
