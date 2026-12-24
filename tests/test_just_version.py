import subprocess
from datetime import UTC, datetime, tzinfo
from pathlib import Path
from typing import Any, NoReturn, override

import pytest

from repoutils import github
from repoutils.commands import check_pins, just_version
from tests.test_uv_bump import make_project

RELEASES = f"{github.API_URL}/repos/casey/just/releases"
PULLS = f"{github.API_URL}/repos/o/r/pulls"
NOW = datetime(2026, 12, 20, tzinfo=UTC)
ACTION = """\
inputs:
  just-version:
    default: "1.58.0"
runs:
  using: composite
  steps:
    - uses: extractions/setup-just@v3
      with:
        just-version: ${{ inputs.just-version }}
"""


def _release(tag: str, published: str | None, *, draft: bool = False, prerelease: bool = False) -> dict[str, Any]:
    return {
        "tag_name": tag,
        "published_at": published,
        "draft": draft,
        "prerelease": prerelease,
        "html_url": f"https://github.com/casey/just/releases/tag/{tag}",
    }


# 1.61.0 is the newest release, but only 1.60.1 is past the 7-day cooldown.
# 1.59.9 was published after 1.60.1, but is older by version.
RELEASES_LIST = [
    _release("1.62.0", None, draft=True),
    _release("1.61.0", "2026-12-18T00:00:00Z"),
    _release("1.61.0-rc1", "2026-12-01T00:00:00Z", prerelease=True),
    _release("1.59.9", "2026-12-10T00:00:00Z"),
    _release("1.60.1", "2026-12-05T00:00:00Z"),
    _release("latest", "2026-11-01T00:00:00Z"),
    _release("v1.60.0", "2026-12-01T00:00:00Z"),
    _release("1.58.1", "2026-11-01T00:00:00Z"),
]


class _FixedNow(datetime):
    """datetime, with now() fixed at NOW, for the tests that go through run()."""

    @override
    @classmethod
    def now(cls, tz: tzinfo | None = None) -> "_FixedNow":
        return cls(NOW.year, NOW.month, NOW.day, tzinfo=UTC)


class FakeGitHub:
    """Answers just's releases listing a page at a time, and the pull request listing and creation."""

    def __init__(self, releases: list[dict[str, Any]], open_pulls: list[dict[str, Any]] | None = None) -> None:
        self.releases = releases
        self.open_pulls = open_pulls or []
        self.created: list[Any] = []

    def request(self, method: str, url: str, token: str, *, json_body: object = None) -> Any:
        assert token == "tok"
        if url.startswith(f"{PULLS}?state=open&head="):
            assert url.endswith("head=o%3Ajust-1.60.1&base=main")
            return self.open_pulls
        if (method, url) == ("POST", PULLS):
            self.created.append(json_body)
            return {"html_url": "https://github.com/o/r/pull/5"}
        base, _, query = url.partition("?per_page=")
        assert (method, base) == ("GET", RELEASES)
        size, page = (int(part) for part in query.split("&page="))
        return self.releases[(page - 1) * size : page * size]


@pytest.fixture
def project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A project pinning just 1.58.0, also through a local action's input,
    committed on main, with a bare repository as its origin."""
    root = tmp_path / "p"
    root.mkdir()
    make_project(root, dockerfile=None)
    (root / ".github/actions/setup").mkdir(parents=True)
    (root / ".github/actions/setup/action.yml").write_text(ACTION)
    monkeypatch.chdir(root)
    monkeypatch.setenv("GITHUB_TOKEN", "tok")
    monkeypatch.setattr(just_version, "datetime", _FixedNow)
    for name in ("GIT_AUTHOR_NAME", "GIT_COMMITTER_NAME"):
        monkeypatch.setenv(name, "a")
    for name in ("GIT_AUTHOR_EMAIL", "GIT_COMMITTER_EMAIL"):
        monkeypatch.setenv(name, "a@b")
    origin = tmp_path / "origin.git"
    for args in (
        ["init", "--quiet", "--bare", str(origin)],
        ["init", "--quiet", "--initial-branch=main"],
        ["remote", "add", "origin", str(origin)],
        ["add", "--all"],
        ["commit", "--quiet", "--message", "start"],
    ):
        subprocess.run(["git", *args], cwd=root, check=True)
    return root


def _install(monkeypatch: pytest.MonkeyPatch, fake: FakeGitHub) -> FakeGitHub:
    monkeypatch.setattr(github, "request", fake.request)
    return fake


def _git(root: Path, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=root, check=True, capture_output=True, text=True).stdout.strip()


def test_version_key() -> None:
    assert just_version.version_key("1.10.0") > just_version.version_key("1.9.9")
    for version in ("v1.2.3", "1.2", "1.2.3.4"):
        with pytest.raises(ValueError, match=f"just {version} isn't a version"):
            just_version.version_key(version)


def test_newest_release_pages(monkeypatch: pytest.MonkeyPatch) -> None:
    _install(monkeypatch, FakeGitHub(RELEASES_LIST))
    monkeypatch.setattr(just_version, "PER_PAGE", 2)
    release = just_version.newest_release("tok", NOW, 7)
    assert release == just_version.Release(
        "1.60.1", datetime(2026, 12, 5, tzinfo=UTC), "https://github.com/casey/just/releases/tag/1.60.1"
    )
    newest = just_version.newest_release("tok", NOW, 0)
    assert newest is not None
    assert newest.version == "1.61.0"
    assert just_version.newest_release("tok", NOW, 365) is None


def test_newer_minor() -> None:
    release = just_version.Release("1.60.1", NOW, "")
    assert just_version.newer_minor("1.58.0", release)
    assert not just_version.newer_minor("1.60.0", release)
    assert just_version.newer_minor("0.99.9", just_version.Release("1.0.0", NOW, ""))
    assert not just_version.newer_minor("1.58.0", None)


def test_check(project: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    _install(monkeypatch, FakeGitHub(RELEASES_LIST))
    assert just_version.run(["check"]) == 1
    assert capsys.readouterr().err == (
        "The justfile's minimum-version is just 1.58.0, but just has just 1.60.1, published 2026-12-05: "
        "https://github.com/casey/just/releases/tag/1.60.1\n"
    )
    assert just_version.run(["check", "--exit-zero"]) == 0
    # A patch release of the minor version in use doesn't count.
    assert just_version.run(["check", "--cooldown-days", "30"]) == 0
    assert "has no newer minor release" in capsys.readouterr().out


def test_check_error_fails_even_with_exit_zero(
    project: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _install(monkeypatch, FakeGitHub([_release("1.60.1", "bad date")]))
    assert just_version.run(["check", "--exit-zero"]) == 1
    assert "bad date" in capsys.readouterr().err


@pytest.mark.parametrize(
    ("justfile", "error"),
    [
        ("default:\n", "has no `set minimum-version"),
        ("set minimum-version := '1.58'\n", "minimum-version, 1.58, isn't of the form X.Y.Z"),
    ],
)
def test_bad_justfile_asks_nothing(
    project: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], justfile: str, error: str
) -> None:
    def unexpected(*args: object, **kwargs: object) -> NoReturn:
        raise AssertionError("asked GitHub or gh")

    for name in ("request", "gh_output"):
        monkeypatch.setattr(github, name, unexpected)
    (project / "justfile").write_text(justfile)
    assert just_version.run(["check"]) == 1
    assert error in capsys.readouterr().err


@pytest.mark.parametrize("days", ["-1", "36501"])
def test_cooldown_out_of_range(capsys: pytest.CaptureFixture[str], days: str) -> None:
    with pytest.raises(SystemExit):
        just_version.run(["check", "--cooldown-days", days])
    assert "--cooldown-days must be from 0 to 36500" in capsys.readouterr().err


def test_bump_to_given_version_asks_github_nothing(
    project: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def unexpected(*args: object, **kwargs: object) -> NoReturn:
        raise AssertionError("asked GitHub or gh")

    for name in ("request", "gh_output"):
        monkeypatch.setattr(github, name, unexpected)
    monkeypatch.delenv("GITHUB_TOKEN")
    # A patch release counts when given.
    assert just_version.run(["bump", "--version", "1.58.1"]) == 0
    assert capsys.readouterr().out == (
        "Bumped just from 1.58.0 to 1.58.1 in .github/actions/setup/action.yml, .github/workflows/ci.yml, justfile\n"
    )
    assert (project / "justfile").read_text() == "set minimum-version := '1.58.1'\n"
    assert (project / ".github/actions/setup/action.yml").read_text() == ACTION.replace("1.58.0", "1.58.1")
    # Only the setup-just pin changes, keeping its quotes.
    assert "just-version: '1.58.1'" in (project / ".github/workflows/ci.yml").read_text()


def test_bump_keeps_crlf(project: Path) -> None:
    justfile = project / "justfile"
    justfile.write_text('set minimum-version := "1.58.0"\n\ndefault:\n')
    paths = [justfile, project / ".github/workflows/ci.yml", project / ".github/actions/setup/action.yml"]
    for path in paths:
        # A non-ASCII comment, so a locale encoding other than UTF-8 would fail or change it.
        path.write_bytes((path.read_text(encoding="utf-8") + "# café\n").replace("\n", "\r\n").encode())
    before = {path: path.read_bytes() for path in paths}
    assert just_version.run(["bump", "--version", "1.60.0"]) == 0
    for path in paths:
        assert path.read_bytes() == before[path].replace(b"1.58.0", b"1.60.0")


@pytest.mark.parametrize(
    ("version", "code", "message"),
    [
        ("1.58.0", 0, "already just 1.58.0, so there's nothing to bump"),
        ("1.57.9", 1, "older than the justfile's minimum-version"),
        ("v1.60.0", 1, "isn't a version"),
    ],
)
def test_bump_refuses(project: Path, capsys: pytest.CaptureFixture[str], version: str, code: int, message: str) -> None:
    assert just_version.run(["bump", "--version", version]) == code
    assert message in "".join(capsys.readouterr())
    assert not _git(project, "status", "--porcelain")


def test_bump_nothing_newer(project: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    _install(monkeypatch, FakeGitHub([_release("1.58.1", "2026-11-01T00:00:00Z")]))
    assert just_version.run(["bump", "--pr", "--repo", "o/r"]) == 0
    assert "has no newer minor release to bump to" in capsys.readouterr().out
    assert not _git(project, "status", "--porcelain")


def test_bump_refuses_when_check_pins_fails(project: Path, capsys: pytest.CaptureFixture[str]) -> None:
    ci = project / ".github/workflows/ci.yml"
    ci.write_text(ci.read_text().replace("'1.58.0'", "'1.57.0'"))
    assert just_version.run(["bump", "--version", "1.60.0"]) == 1
    assert "check-pins fails, so fix these first" in capsys.readouterr().err
    assert (project / "justfile").read_text() == "set minimum-version := '1.58.0'\n"


def test_bump_puts_files_back_if_check_pins_then_fails(
    project: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    before = {path: path.read_bytes() for path in project.rglob("*") if path.is_file() and ".git" not in path.parts}
    results: list[tuple[list[str], dict[tuple[str, str], int]]] = [([], {}), (["still wrong"], {})]
    problems = iter(results)
    monkeypatch.setattr(check_pins, "problems", lambda root: next(problems))
    assert just_version.run(["bump", "--version", "1.60.0"]) == 1
    assert "check-pins reports:\nstill wrong" in capsys.readouterr().err
    assert {path: path.read_bytes() for path in before} == before


def test_bump_pr(project: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    fake = _install(monkeypatch, FakeGitHub(RELEASES_LIST))
    assert just_version.run(["bump", "--pr", "--repo", "o/r"]) == 0
    assert capsys.readouterr().out.endswith("Opened https://github.com/o/r/pull/5\n")
    source = (
        "Bumps just from 1.58.0 to 1.60.1: just 1.60.1, published 2026-12-05: "
        "https://github.com/casey/just/releases/tag/1.60.1"
    )
    assert fake.created == [
        {
            "title": "Bump just to 1.60.1",
            "head": "just-1.60.1",
            "base": "main",
            "body": f"{source}\n\n"
            "Changes `.github/actions/setup/action.yml`, `.github/workflows/ci.yml`, `justfile`.\n\n"
            "After merging this, upgrade your local just (such as with `brew upgrade just`), "
            "as the justfile refuses an older one.\n\n"
            "Opened by `repoutils just-version bump --pr`.",
        }
    ]
    assert _git(project, "log", "-1", "--format=%B", "origin/just-1.60.1") == f"Bump just to 1.60.1\n\n{source}"
    assert _git(project, "diff", "--name-only", "main", "origin/just-1.60.1").splitlines() == [
        ".github/actions/setup/action.yml",
        ".github/workflows/ci.yml",
        "justfile",
    ]
    assert _git(project, "branch", "--show-current") == "main"
    assert not _git(project, "status", "--porcelain")


def test_bump_pr_already_open(
    project: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    fake = _install(monkeypatch, FakeGitHub(RELEASES_LIST, [{"html_url": "https://github.com/o/r/pull/4"}]))
    assert just_version.run(["bump", "--pr", "--repo", "o/r"]) == 0
    assert capsys.readouterr().out == "Pull request https://github.com/o/r/pull/4 already bumps just to 1.60.1\n"
    assert not fake.created
    assert not _git(project, "status", "--porcelain")


def test_bump_pr_open_into_another_base_does_not_count(
    project: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    # GitHub filters by base, so a pull request from just-1.60.1 into another branch isn't listed; its branch
    # is on origin, so the bump refuses it rather than reporting the version as already bumped.
    fake = _install(monkeypatch, FakeGitHub(RELEASES_LIST))
    _git(project, "push", "--quiet", "origin", "main:just-1.60.1")
    assert just_version.run(["bump", "--pr", "--repo", "o/r"]) == 1
    assert "Branch just-1.60.1 already exists" in capsys.readouterr().err
    assert not fake.created


def test_bump_puts_back_every_file_it_can(
    project: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    justfile = project / "justfile"
    before = {path: path.read_bytes() for path in project.rglob("*") if path.is_file() and ".git" not in path.parts}
    results: list[tuple[list[str], dict[tuple[str, str], int]]] = [([], {}), (["still wrong"], {})]
    problems = iter(results)
    monkeypatch.setattr(check_pins, "problems", lambda root: next(problems))
    write_bytes = Path.write_bytes

    def refuse_justfile(self: Path, data: bytes) -> int:
        # The command names it relative to the project.
        if self.resolve() == justfile:
            raise OSError("read-only")
        return write_bytes(self, data)

    monkeypatch.setattr(Path, "write_bytes", refuse_justfile)
    assert just_version.run(["bump", "--version", "1.60.0"]) == 1
    err = capsys.readouterr().err
    assert "Couldn't put back justfile: read-only" in err
    assert "check-pins reports:\nstill wrong" in err
    for path, data in before.items():
        if path != justfile:
            assert path.read_bytes() == data
