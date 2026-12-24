import email.message
import io
import subprocess
import urllib.error
from datetime import UTC, datetime, tzinfo
from pathlib import Path
from typing import Any, NoReturn, override

import pytest

from repoutils import config, github, pull_request, release_pins, text_files
from repoutils.commands import github_releases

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


def _release(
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


class _FixedNow(datetime):
    """datetime, with now() fixed at NOW, for the tests that go through run()."""

    @override
    @classmethod
    def now(cls, tz: tzinfo | None = None) -> "_FixedNow":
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


@pytest.fixture
def cwd(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("GITHUB_TOKEN", "tok")
    (tmp_path / "pyproject.toml").write_text(PYPROJECT)
    return tmp_path


def _install(monkeypatch: pytest.MonkeyPatch, fake: FakeGitHub) -> FakeGitHub:
    monkeypatch.setattr(github, "request", fake.request)
    return fake


def _pin(root: Path, tag: str) -> None:
    pins = release_pins.Pins("up/stream")
    release_pins.add(pins, tag, {f"tool-{tag}.vsix": A})
    (root / "pins").mkdir(exist_ok=True)
    (root / "pins/tool.toml").write_text(release_pins.render(pins))


# 2.0 is the newest release, but only 1.9 is past the 7-day cooldown.
RELEASES_LIST = [
    _release("2.1-rc", "2026-11-17T00:00:00Z", prerelease=True),
    _release("2.2", None, draft=True),
    _release("2.0", "2026-11-15T00:00:00Z"),
    _release("1.9", "2026-11-10T00:00:00Z"),
    _release("1.8", "2026-10-01T00:00:00Z"),
]


def test_upstreams(cwd: Path) -> None:
    (cwd / "pyproject.toml").write_text(PYPROJECT + "cooldown-days = 0\n")
    assert github_releases.upstreams() == [
        github_releases.Upstream("tool", "up/stream", Path("pins/tool.toml"), ["tool-*.vsix"], 0)
    ]


@pytest.mark.parametrize(
    ("text", "error"),
    [
        ("[tool.repoutils.github-releases]\nx = 1\n", r"\[tool.repoutils.github-releases.x\] must be a table"),
        ('[tool.repoutils.github-releases."a b"]\n', "the name must be letters"),
        ("[tool.repoutils.github-releases.x]\nrepos = 1\n", "unknown setting\\(s\\): repos"),
        ('[tool.repoutils.github-releases.x]\nrepo = "up"\n', "repo must be the repository's owner/name"),
        ('[tool.repoutils.github-releases.x]\nrepo = "o/r"\nfile = ""\n', "file must be the path"),
        ('[tool.repoutils.github-releases.x]\nrepo = "o/r"\nfile = "f"\nassets = []\n', "at least one glob"),
        (
            '[tool.repoutils.github-releases.x]\nrepo = "o/r"\nfile = "f"\nassets = ["*"]\ncooldown-days = -1\n',
            "cooldown-days must be a whole number",
        ),
        (
            '[tool.repoutils.github-releases.x]\nrepo = "o/r"\nfile = "../f"\nassets = ["*"]\n',
            "file must be a path inside the project, not '../f'",
        ),
        (
            PYPROJECT + PYPROJECT.replace(".tool]", ".other]"),
            r"Two \[tool.repoutils.github-releases\] tables have the same file",
        ),
    ],
)
def test_upstreams_refuses(cwd: Path, text: str, error: str) -> None:
    (cwd / "pyproject.toml").write_text(text)
    with pytest.raises(config.ConfigError, match=error):
        github_releases.upstreams()


def test_check_up_to_date(cwd: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    _install(monkeypatch, FakeGitHub(RELEASES_LIST))
    _pin(cwd, "1.9")
    assert github_releases.main("check", [], now=NOW) == 0
    assert capsys.readouterr().out == "tool: pins/tool.toml has 1.9 in use, which is up to date\n"


def test_check_keeps_a_newer_release_pinned_by_hand(
    cwd: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _install(monkeypatch, FakeGitHub(RELEASES_LIST))
    _pin(cwd, "2.1-rc")
    assert github_releases.main("check", ["tool"], now=NOW) == 0
    assert "has 2.1-rc in use, which is up to date" in capsys.readouterr().out


@pytest.mark.parametrize(("exit_zero", "status"), [(False, 1), (True, 0)])
def test_check_newer(
    cwd: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], exit_zero: bool, status: int
) -> None:
    _install(monkeypatch, FakeGitHub(RELEASES_LIST))
    _pin(cwd, "1.8")
    assert github_releases.main("check", [], exit_zero=exit_zero, now=NOW) == status
    assert capsys.readouterr().err == (
        "tool: pins/tool.toml has 1.8 in use, but there's a newer release: "
        "up/stream 1.9, released on 2026-11-10: https://github.com/up/stream/releases/tag/1.9\n"
    )


def test_check_with_nothing_pinned(
    cwd: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _install(monkeypatch, FakeGitHub(RELEASES_LIST))
    assert github_releases.main("check", [], now=NOW) == 1
    assert capsys.readouterr().err.startswith("tool: pins/tool.toml pins no release yet, but there's a newer release")


def test_check_with_no_release_past_its_cooldown(
    cwd: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _install(monkeypatch, FakeGitHub(RELEASES_LIST[:3]))
    assert github_releases.main("check", [], now=NOW) == 0
    assert capsys.readouterr().out == (
        "tool: pins/tool.toml pins no release yet, and up/stream has no release past its 7-day cooldown\n"
    )


def test_check_reads_every_page(cwd: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # The listing is in order of creation, so a release published late can be on a later page.
    many = [_release(f"0.{n}", "2026-01-01T00:00:00Z") for n in range(github_releases.PER_PAGE)]
    fake = _install(monkeypatch, FakeGitHub([*many, _release("1.9", "2026-11-10T00:00:00Z")]))
    _pin(cwd, "0.1")
    assert github_releases.main("check", [], now=NOW) == 1
    assert f"{RELEASES}?per_page=100&page=2" in fake.urls


def test_check_exit_zero_still_fails_on_an_error(
    cwd: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _install(monkeypatch, FakeGitHub(RELEASES_LIST))
    _pin(cwd, "0.5")
    assert github_releases.run(["check", "--exit-zero"]) == 1
    assert capsys.readouterr().err == (
        "pins/tool.toml has release 0.5 in use, but up/stream has no published release with that tag\n"
    )


def test_unknown_name(cwd: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert github_releases.run(["check", "tool", "nope"]) == 1
    assert capsys.readouterr().err == "pyproject.toml has no [tool.repoutils.github-releases] table for: nope\n"


def test_no_upstreams(cwd: Path, capsys: pytest.CaptureFixture[str]) -> None:
    (cwd / "pyproject.toml").write_text("")
    assert github_releases.run(["bump"]) == 1
    assert capsys.readouterr().err == "pyproject.toml has no [tool.repoutils.github-releases.<name>] tables\n"


def test_http_error(cwd: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    def fail(method: str, url: str, token: str) -> NoReturn:
        raise urllib.error.HTTPError(url, 404, "error", email.message.Message(), io.BytesIO(b"Not Found"))

    monkeypatch.setattr(github, "request", fail)
    assert github_releases.run(["check"]) == 1
    assert capsys.readouterr().err.startswith(f"HTTP 404 from {RELEASES}?per_page=100&page=1:\nNot Found")


def test_bump(cwd: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    _install(monkeypatch, FakeGitHub(RELEASES_LIST))
    _pin(cwd, "1.8")
    assert github_releases.main("bump", [], now=NOW) == 0
    assert capsys.readouterr().out == "tool: bumped pins/tool.toml from 1.8 to 1.9\n"
    pins = release_pins.read(cwd / "pins/tool.toml", "up/stream")
    assert pins.current == "1.9"
    assert pins.releases == {"1.9": {"tool-1.9.vsix": A}, "1.8": {"tool-1.8.vsix": A}}
    # A second bump finds nothing newer.
    assert github_releases.main("bump", [], now=NOW) == 0
    assert capsys.readouterr().out == "tool: pins/tool.toml is up to date, so there's nothing to bump\n"


def test_bump_creates_the_pins_file(
    cwd: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _install(monkeypatch, FakeGitHub(RELEASES_LIST))
    monkeypatch.setattr(github_releases, "datetime", _FixedNow)
    assert github_releases.run(["bump", "tool"]) == 0
    assert capsys.readouterr().out == "tool: bumped pins/tool.toml to 1.9\n"
    assert release_pins.read(cwd / "pins/tool.toml", "up/stream").current == "1.9"


@pytest.mark.parametrize(
    ("release", "error"),
    [
        (_release("1.9", "2026-11-10T00:00:00Z", digest=None), "GitHub gives no sha256 digest for asset tool-1.9.vsix"),
        ({**_release("1.9", "2026-11-10T00:00:00Z"), "assets": []}, "has no asset matching tool-*.vsix"),
    ],
)
def test_bump_refuses(
    cwd: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    release: dict[str, object],
    error: str,
) -> None:
    _install(monkeypatch, FakeGitHub([release]))
    monkeypatch.setattr(github_releases, "datetime", _FixedNow)
    assert github_releases.run(["bump"]) == 1
    assert error in capsys.readouterr().err
    assert not (cwd / "pins").exists()


def _git(root: Path, *args: str) -> str:
    return pull_request.git(root, *args)


@pytest.fixture
def project(cwd: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """cwd, pinning 1.8, committed on main, with a bare repository as its origin."""
    _pin(cwd, "1.8")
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


def test_bump_pr(project: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    fake = _install(monkeypatch, FakeGitHub(RELEASES_LIST))
    assert github_releases.main("bump", [], repo="o/r", pr=True, now=NOW) == 0
    assert capsys.readouterr().out == (
        "tool: bumped pins/tool.toml from 1.8 to 1.9\ntool: opened https://github.com/o/r/pull/5\n"
    )
    source = "Bumps tool from 1.8 to 1.9: up/stream 1.9, released on 2026-11-10: https://github.com/up/stream/releases/tag/1.9"
    assert fake.created == [
        {
            "title": "Bump tool to 1.9",
            "head": "github-releases/tool/1.9",
            "base": "main",
            "body": f"{source}\n\nPins 1 asset(s) in `pins/tool.toml`.\n\n"
            "Opened by `repoutils github-releases bump --pr`.",
        }
    ]
    assert (
        _git(project, "log", "-1", "--format=%B", "origin/github-releases/tool/1.9") == f"Bump tool to 1.9\n\n{source}"
    )
    assert _git(project, "diff", "--name-only", "main", "origin/github-releases/tool/1.9") == "pins/tool.toml"
    # Back on main, unchanged, ready for the next project's bump.
    assert _git(project, "branch", "--show-current") == "main"
    assert not _git(project, "status", "--porcelain")


def test_bump_pr_adds_a_new_pins_file(project: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _install(monkeypatch, FakeGitHub(RELEASES_LIST))
    _git(project, "rm", "--quiet", "-r", "pins")
    _git(project, "commit", "--quiet", "--message", "no pins")
    assert github_releases.main("bump", [], repo="o/r", pr=True, now=NOW) == 0
    assert _git(project, "diff", "--name-status", "main", "origin/github-releases/tool/1.9") == "A\tpins/tool.toml"


def test_bump_pr_already_open(
    project: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    fake = _install(monkeypatch, FakeGitHub(RELEASES_LIST, [{"html_url": "https://github.com/o/r/pull/4"}]))
    assert github_releases.main("bump", [], repo="o/r", pr=True, now=NOW) == 0
    assert capsys.readouterr().out == "tool: pull request https://github.com/o/r/pull/4 already bumps it to 1.9\n"
    assert f"{PULLS}?state=open&head=o%3Agithub-releases%2Ftool%2F1.9&base=main" in fake.urls
    assert not _git(project, "status", "--porcelain")


def test_bump_pr_refuses_changes(
    project: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _install(monkeypatch, FakeGitHub(RELEASES_LIST))
    monkeypatch.setattr(github_releases, "datetime", _FixedNow)
    (project / "new.txt").write_text("x")
    assert github_releases.run(["bump", "--pr", "--repo", "o/r"]) == 1
    assert "The working tree has changes" in capsys.readouterr().err
    assert release_pins.read(project / "pins/tool.toml", "up/stream").current == "1.8"


def test_bump_pr_asks_gh_for_the_repo(project: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    fake = _install(monkeypatch, FakeGitHub(RELEASES_LIST))
    monkeypatch.setattr(github, "gh_output", lambda *args, **kwargs: "o/r")
    assert github_releases.main("bump", [], pr=True, now=NOW) == 0
    assert len(fake.created) == 1


def test_bump_pr_git_failure(
    project: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _install(monkeypatch, FakeGitHub(RELEASES_LIST))
    monkeypatch.setattr(github_releases, "datetime", _FixedNow)
    _git(project, "remote", "remove", "origin")
    assert github_releases.run(["bump", "--pr", "--repo", "o/r"]) == 1
    assert capsys.readouterr().err.startswith(
        "git ls-remote --heads origin refs/heads/github-releases/tool/1.9 failed:\n"
    )


def test_bump_pr_stages_a_file_name_literally(project: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (project / "pyproject.toml").write_text(PYPROJECT.replace("pins/tool.toml", "pins/[t]ool.toml"))
    (project / "pins/[t]ool.toml").write_text((project / "pins/tool.toml").read_text())
    _git(project, "add", "--all")
    _git(project, "commit", "--quiet", "--message", "glob name")
    _install(monkeypatch, FakeGitHub(RELEASES_LIST))
    assert github_releases.main("bump", [], repo="o/r", pr=True, now=NOW) == 0
    assert _git(project, "diff", "--name-only", "main", "origin/github-releases/tool/1.9") == "pins/[t]ool.toml"


def test_bump_pr_push_failure_switches_back(
    project: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _install(monkeypatch, FakeGitHub(RELEASES_LIST))
    monkeypatch.setattr(github_releases, "datetime", _FixedNow)
    # The branch check passes, but the push is refused.
    (project.parent / f"{project.name}-origin.git" / "hooks" / "pre-receive").write_text("#!/bin/sh\nexit 1\n")
    (project.parent / f"{project.name}-origin.git" / "hooks" / "pre-receive").chmod(0o755)
    assert github_releases.run(["bump", "--pr", "--repo", "o/r"]) == 1
    assert "git push --set-upstream origin github-releases/tool/1.9 failed" in capsys.readouterr().err
    assert _git(project, "branch", "--show-current") == "main"


def test_bump_pr_network_failure(
    project: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    fake = _install(monkeypatch, FakeGitHub(RELEASES_LIST))
    request = fake.request

    def unreachable(method: str, url: str, token: str, *, json_body: object = None) -> Any:
        if method == "POST":
            raise urllib.error.URLError("no route to host")
        return request(method, url, token)

    monkeypatch.setattr(github, "request", unreachable)
    monkeypatch.setattr(github_releases, "datetime", _FixedNow)
    assert github_releases.run(["bump", "--pr", "--repo", "o/r"]) == 1
    assert capsys.readouterr().err == (
        "Pushed github-releases/tool/1.9, but opening its pull request failed (<urlopen error no route to host>)\n"
        "Open it at https://github.com/o/r/compare/main...github-releases/tool/1.9\n"
    )


def test_bump_pr_refuses_an_invalid_branch(
    project: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    # The name passes the config's check, but Git refuses ".." in a branch name.
    (project / "pyproject.toml").write_text(PYPROJECT.replace(".tool]", '."a..b"]'))
    _git(project, "commit", "--quiet", "--all", "--message", "rename")
    _install(monkeypatch, FakeGitHub(RELEASES_LIST))
    monkeypatch.setattr(github_releases, "datetime", _FixedNow)
    assert github_releases.run(["bump", "--pr", "--repo", "o/r"]) == 1
    assert capsys.readouterr().err == "github-releases/a..b/1.9 isn't a valid Git branch name\n"
    assert release_pins.read(project / "pins/tool.toml", "up/stream").current == "1.8"


C = "sha256:" + "c" * 64
REWRITE_PYPROJECT = PYPROJECT + 'rewrite = ["install/setup.py", "install/README"]\n'
REWRITE_RELEASES = [_release("1.9", "2026-11-10T00:00:00Z", digest=C), _release("1.8", "2026-10-01T00:00:00Z")]
URL_18 = "https://github.com/up/stream/releases/download/1.8/tool-1.8.vsix"
URL_19 = "https://github.com/up/stream/releases/download/1.9/tool-1.9.vsix"
# The bare version and tag stay as they are.
SETUP = f'VERSION = "1.8"\r\nURL = "{URL_18}"\r\nSHA256 = "{"a" * 64}"\r\nPREFIXED = "{A}"\r\n'
# A full stop after the URL ends the sentence, and is no part of the URL.
README = f"Check that its digest is {A}, and download {URL_18}.\n"


@pytest.fixture
def rewriting(cwd: Path) -> Path:
    """cwd, pinning 1.8, with install/setup.py and install/README holding its URL and digest."""
    (cwd / "pyproject.toml").write_text(REWRITE_PYPROJECT)
    _pin(cwd, "1.8")
    (cwd / "install").mkdir()
    (cwd / "install/setup.py").write_bytes(SETUP.encode())
    (cwd / "install/README").write_text(README)
    return cwd


def test_upstreams_with_rewrite(rewriting: Path) -> None:
    assert github_releases.upstreams()[0].rewrite == [Path("install/setup.py"), Path("install/README")]


@pytest.mark.parametrize(
    ("rewrite", "error"),
    [
        ('"install/setup.py"', "rewrite must be a list of strings"),
        ('["../setup.py"]', "rewrite must be a path inside the project, not '../setup.py'"),
        ('[""]', "rewrite must be a path inside the project, not ''"),
    ],
)
def test_upstreams_refuses_rewrite(cwd: Path, rewrite: str, error: str) -> None:
    (cwd / "pyproject.toml").write_text(f"{PYPROJECT}rewrite = {rewrite}\n")
    with pytest.raises(config.ConfigError, match=error):
        github_releases.upstreams()


def test_bump_rewrites(rewriting: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    _install(monkeypatch, FakeGitHub(REWRITE_RELEASES))
    assert github_releases.main("bump", [], now=NOW) == 0
    assert capsys.readouterr().out == (
        "tool: bumped pins/tool.toml from 1.8 to 1.9\ntool: rewrote install/setup.py\ntool: rewrote install/README\n"
    )
    # The line endings stay, and a prefixed digest is rewritten as well as a bare one.
    assert (rewriting / "install/setup.py").read_bytes().decode() == (
        f'VERSION = "1.8"\r\nURL = "{URL_19}"\r\nSHA256 = "{"c" * 64}"\r\nPREFIXED = "{C}"\r\n'
    )
    assert (rewriting / "install/README").read_text() == f"Check that its digest is {C}, and download {URL_19}.\n"
    assert release_pins.read(rewriting / "pins/tool.toml", "up/stream").current == "1.9"
    # The rewritten file holds the new release, so check passes.
    assert github_releases.main("check", [], now=NOW) == 0


@pytest.mark.parametrize(
    ("setup", "missing"),
    [
        (SETUP.replace(URL_18, "elsewhere"), URL_18),
        (SETUP.replace("a" * 64, "d" * 64), "a" * 64),
    ],
)
def test_bump_refuses_a_file_without_the_pins(
    rewriting: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    setup: str,
    missing: str,
) -> None:
    _install(monkeypatch, FakeGitHub(REWRITE_RELEASES))
    monkeypatch.setattr(github_releases, "datetime", _FixedNow)
    (rewriting / "install/setup.py").write_bytes(setup.encode())
    pins = (rewriting / "pins/tool.toml").read_text()
    assert github_releases.run(["bump"]) == 1
    assert capsys.readouterr().err == (
        f"install/setup.py doesn't contain {missing}, which pins/tool.toml has in use for tool-1.8.vsix "
        "of release 1.8, so github-releases bump can't rewrite it\n"
    )
    assert (rewriting / "install/setup.py").read_bytes() == setup.encode()
    assert (rewriting / "pins/tool.toml").read_text() == pins


def test_check_exit_zero_fails_on_a_file_without_the_pins(
    rewriting: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _install(monkeypatch, FakeGitHub(REWRITE_RELEASES))
    monkeypatch.setattr(github_releases, "datetime", _FixedNow)
    (rewriting / "install/setup.py").write_text("")
    assert github_releases.run(["check", "--exit-zero"]) == 1
    assert capsys.readouterr().err.startswith(f"install/setup.py doesn't contain {URL_18}, ")


def test_check_fails_on_a_missing_rewrite_file(
    rewriting: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _install(monkeypatch, FakeGitHub(REWRITE_RELEASES))
    monkeypatch.setattr(github_releases, "datetime", _FixedNow)
    (rewriting / "install/setup.py").unlink()
    assert github_releases.run(["check", "--exit-zero"]) == 1
    assert "install/setup.py" in capsys.readouterr().err


@pytest.mark.parametrize(
    ("assets", "error"),
    [
        # The new release has two assets that match.
        ('["*"]', "Release 1.9 of up/stream has 2 assets matching *, but"),
        # The pins file's release has none that the second pattern matches.
        ('["tool-*.vsix", "notes.txt"]', "Release 1.8 in pins/tool.toml has 0 assets matching notes.txt, but"),
    ],
)
def test_bump_with_rewrite_needs_one_asset_per_pattern(
    rewriting: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    assets: str,
    error: str,
) -> None:
    (rewriting / "pyproject.toml").write_text(REWRITE_PYPROJECT.replace('["tool-*.vsix"]', assets))
    _install(monkeypatch, FakeGitHub(REWRITE_RELEASES))
    monkeypatch.setattr(github_releases, "datetime", _FixedNow)
    assert github_releases.run(["bump"]) == 1
    assert capsys.readouterr().err.startswith(error)
    assert (rewriting / "install/setup.py").read_bytes() == SETUP.encode()


def test_bump_with_rewrite_needs_a_release_in_use(
    rewriting: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    (rewriting / "pins/tool.toml").unlink()
    _install(monkeypatch, FakeGitHub(REWRITE_RELEASES))
    monkeypatch.setattr(github_releases, "datetime", _FixedNow)
    assert github_releases.run(["bump"]) == 1
    assert capsys.readouterr().err == (
        "pins/tool.toml has no release in use, so github-releases bump can't tell what to replace in "
        "install/setup.py, install/README; pin the release they hold by hand first\n"
    )
    assert not (rewriting / "pins/tool.toml").exists()


def test_bump_pr_commits_the_rewritten_files(
    project: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    (project / "pyproject.toml").write_text(REWRITE_PYPROJECT)
    (project / "install").mkdir()
    (project / "install/setup.py").write_bytes(SETUP.encode())
    (project / "install/README").write_text(README)
    _git(project, "add", "--all")
    _git(project, "commit", "--quiet", "--message", "rewrite")
    fake = _install(monkeypatch, FakeGitHub(REWRITE_RELEASES))
    assert github_releases.main("bump", [], repo="o/r", pr=True, now=NOW) == 0
    assert (
        "Pins 1 asset(s) in `pins/tool.toml`, and rewrites their URLs and digests in `install/setup.py`, "
        "`install/README`.\n\n"
    ) in fake.created[0]["body"]
    branch = "origin/github-releases/tool/1.9"
    assert _git(project, "rev-list", "--count", f"main..{branch}") == "1"
    assert _git(project, "diff", "--name-only", "main", branch).splitlines() == [
        "install/README",
        "install/setup.py",
        "pins/tool.toml",
    ]
    assert URL_19 in _git(project, "show", f"{branch}:install/setup.py")


def _snapshot(root: Path) -> dict[str, bytes]:
    """Every rewrite file and the pins file, as bytes, to check that a refused bump changes none of them."""
    return {name: (root / name).read_bytes() for name in ("install/setup.py", "install/README", "pins/tool.toml")}


def _two_asset_release(tool: str, notes: str) -> dict[str, Any]:
    release = _release("1.9", "2026-11-10T00:00:00Z")
    return {**release, "assets": [{"name": "tool-1.9.vsix", "digest": tool}, {"name": "notes.txt", "digest": notes}]}


def _pin_two_assets(root: Path, tool: str, notes: str) -> None:
    (root / "pyproject.toml").write_text(REWRITE_PYPROJECT.replace('["tool-*.vsix"]', '["tool-*.vsix", "notes.txt"]'))
    pins = release_pins.Pins("up/stream")
    release_pins.add(pins, "1.8", {"tool-1.8.vsix": tool, "notes.txt": notes})
    (root / "pins/tool.toml").write_text(release_pins.render(pins))


NOTES_18 = "https://github.com/up/stream/releases/download/1.8/notes.txt"


def test_bump_replaces_in_one_pass(rewriting: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # The new tool digest is the old notes digest, which a second pass would replace again.
    _pin_two_assets(rewriting, A, B)
    for name in ("setup.py", "README"):
        (rewriting / "install" / name).write_text(f"{URL_18}\n{A}\n{B}\n{NOTES_18}\n")
    _install(monkeypatch, FakeGitHub([_two_asset_release(B, C), REWRITE_RELEASES[1]]))
    assert github_releases.main("bump", [], now=NOW) == 0
    assert (rewriting / "install/README").read_text() == (f"{URL_19}\n{B}\n{C}\n{NOTES_18.replace('1.8', '1.9')}\n")


def test_bump_refuses_an_ambiguous_digest(
    rewriting: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _pin_two_assets(rewriting, A, A)
    for name in ("setup.py", "README"):
        (rewriting / "install" / name).write_text(f"{URL_18}\n{A}\n{NOTES_18}\n")
    _install(monkeypatch, FakeGitHub([_two_asset_release(B, C), REWRITE_RELEASES[1]]))
    monkeypatch.setattr(github_releases, "datetime", _FixedNow)
    before = _snapshot(rewriting)
    assert github_releases.run(["bump"]) == 1
    assert _snapshot(rewriting) == before
    assert capsys.readouterr().err == (
        f"Moving pins/tool.toml from release 1.8 to 1.9 would replace {'a' * 64} with both {'b' * 64} and "
        f"{'c' * 64}, so github-releases bump can't tell which to write\n"
    )


def test_bump_refuses_two_new_urls_for_one_old_one(
    rewriting: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    # Both patterns match the old tool asset, but different new assets.
    (rewriting / "pyproject.toml").write_text(REWRITE_PYPROJECT.replace('["tool-*.vsix"]', '["tool-*", "*.vsix"]'))
    release = _release("1.9", "2026-11-10T00:00:00Z")
    release["assets"] = [{"name": "tool-1.9.zip", "digest": C}, {"name": "app-1.9.vsix", "digest": C}]
    _install(monkeypatch, FakeGitHub([release, REWRITE_RELEASES[1]]))
    monkeypatch.setattr(github_releases, "datetime", _FixedNow)
    before = _snapshot(rewriting)
    assert github_releases.run(["bump"]) == 1
    assert _snapshot(rewriting) == before
    assert capsys.readouterr().err == (
        f"Moving pins/tool.toml from release 1.8 to 1.9 would replace {URL_18} with both "
        "https://github.com/up/stream/releases/download/1.9/tool-1.9.zip and "
        "https://github.com/up/stream/releases/download/1.9/app-1.9.vsix, so github-releases bump can't tell "
        "which to write\n"
    )


def test_check_needs_the_whole_url(
    rewriting: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    # The file holds only the URL of the asset's signature, which starts with the asset's URL.
    (rewriting / "install/README").write_text(
        f"{URL_18}.sig {A}\nSee {URL_18}-notes, {URL_18}/x, {URL_18}?x, {URL_18}#x.\n"
    )
    _install(monkeypatch, FakeGitHub(REWRITE_RELEASES))
    monkeypatch.setattr(github_releases, "datetime", _FixedNow)
    assert github_releases.run(["check"]) == 1
    assert capsys.readouterr().err.startswith(f"install/README doesn't contain {URL_18}, ")


def test_download_url_encodes_the_tag_and_name() -> None:
    assert github_releases.download_url("o/r", "v1#patch", "a b?.zip") == (
        "https://github.com/o/r/releases/download/v1%23patch/a%20b%3F.zip"
    )


def test_bump_refuses_a_digest_another_table_rewrites(
    rewriting: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    # Another table pins an identical asset, and rewrites the same file.
    other = 'repo = "up/other"\nfile = "pins/other.toml"\nassets = ["*"]\nrewrite = ["install/README"]\n'
    (rewriting / "pyproject.toml").write_text(f"{REWRITE_PYPROJECT}\n[tool.repoutils.github-releases.other]\n{other}")
    pins = release_pins.Pins("up/other")
    release_pins.add(pins, "v3", {"other.zip": A})
    (rewriting / "pins/other.toml").write_text(release_pins.render(pins))
    _install(monkeypatch, FakeGitHub(REWRITE_RELEASES))
    monkeypatch.setattr(github_releases, "datetime", _FixedNow)
    before = _snapshot(rewriting)
    assert github_releases.run(["bump", "tool"]) == 1
    assert _snapshot(rewriting) == before
    assert capsys.readouterr().err == (
        f"[tool.repoutils.github-releases.other] also rewrites install/README, and has an asset in use with the "
        f"digest {'a' * 64}, so github-releases bump can't tell which of its occurrences are tool's\n"
    )


def test_bump_puts_files_back_when_a_write_fails(rewriting: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _install(monkeypatch, FakeGitHub(REWRITE_RELEASES))
    before = _snapshot(rewriting)
    write = text_files.write

    def fail_on_readme(path: Path, text: str) -> None:
        if path.name == "README":
            raise OSError("disk full")
        write(path, text)

    monkeypatch.setattr(text_files, "write", fail_on_readme)
    with pytest.raises(OSError, match="disk full"):
        github_releases.main("bump", [], now=NOW)
    assert _snapshot(rewriting) == before


def test_write_all_removes_a_file_it_created(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def fail_on_second(path: Path, text: str) -> None:
        if path.name == "b":
            raise OSError("disk full")
        path.write_text(text, encoding="utf-8")

    monkeypatch.setattr(text_files, "write", fail_on_second)
    with pytest.raises(OSError, match="disk full"):
        github_releases._write_all({tmp_path / "a": "new", tmp_path / "b": "new"})
    assert not (tmp_path / "a").exists()


@pytest.mark.parametrize("digest", [B, None])
def test_bump_allows_another_table_without_the_digest(
    rewriting: Path, monkeypatch: pytest.MonkeyPatch, digest: str | None
) -> None:
    # The other table rewrites the same file, but with another digest, or with no release in use yet.
    other = 'repo = "up/other"\nfile = "pins/other.toml"\nassets = ["*"]\nrewrite = ["install/README"]\n'
    (rewriting / "pyproject.toml").write_text(f"{REWRITE_PYPROJECT}\n[tool.repoutils.github-releases.other]\n{other}")
    if digest:
        pins = release_pins.Pins("up/other")
        release_pins.add(pins, "v3", {"other.zip": digest})
        (rewriting / "pins/other.toml").write_text(release_pins.render(pins))
    _install(monkeypatch, FakeGitHub(REWRITE_RELEASES))
    assert github_releases.main("bump", ["tool"], now=NOW) == 0
    assert URL_19 in (rewriting / "install/README").read_text()
