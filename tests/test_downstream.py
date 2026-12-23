"""Tests for `repoutils downstream`: `list`, and `bump` with and without --pr.

test_downstream_bump_prs.py has the tests of --pr with earlier bump pull requests."""

import email.message
import io
import json
import subprocess
import urllib.error
from pathlib import Path
from typing import NoReturn

import pytest

from repoutils import downstream_pins, github, pypi_provenance
from repoutils.commands import downstream
from tests.downstream_support import (
    API,
    BRANCH,
    COMMIT,
    DEV,
    DEV_BRANCH,
    DEV_MARKER,
    DOWNSTREAM,
    MARKER,
    SOURCE,
    WORKFLOW,
    Fakes,
    git,
    lock_text,
    make_upstream,
    pull,
    with_actions,
)


@pytest.fixture
def upstream(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """The upstream's checkout, from ``make_upstream``."""
    return make_upstream(tmp_path, monkeypatch)


@pytest.mark.parametrize(
    ("text", "expected"),
    [("o/r", ["o/r"]), (" a-b/c.d\n\to2/R_e  ", ["a-b/c.d", "o2/R_e"])],
)
def test_list(text: str, expected: list[str], capsys: pytest.CaptureFixture[str]) -> None:
    assert downstream.run(["list", "--repositories", text]) == 0
    assert json.loads(capsys.readouterr().out) == expected


def test_list_reads_the_variable(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    monkeypatch.setenv("DOWNSTREAM_REPOS", "o/r")
    assert downstream.run(["list"]) == 0
    assert capsys.readouterr().out == '["o/r"]\n'


@pytest.mark.parametrize(
    ("text", "error"),
    [
        ("  ", "names no repositories"),
        ("o", "has 'o', which isn't of the form owner/name"),
        ("o/r/x", "has 'o/r/x'"),
        ("-o/r", "has '-o/r'"),
        ("o_x/r", "has 'o_x/r'"),
        ("o--x/r", "has 'o--x/r'"),
        ("o/..", "has 'o/..'"),
        ("o/r O/R", "names O/R more than once"),
    ],
)
def test_list_refuses(text: str, error: str, capsys: pytest.CaptureFixture[str]) -> None:
    assert downstream.run(["list", f"--repositories={text}"]) == 1
    assert error in capsys.readouterr().err


def test_bump(upstream: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    fakes = Fakes(monkeypatch)
    assert downstream.run(["bump", "--version", "0.4.0", "--directory", "down"]) == 0
    assert capsys.readouterr().out == (
        "PyPI's provenance names u/up as the publisher of pkg-0.4.0.tar.gz\n"
        "Bumped pkg from 0.3.0 to 0.4.0 in pyproject.toml, uv.lock\n"
    )
    assert fakes.checked == [("pkg", "0.4.0", "u/up")]
    assert fakes.locked == [(Path("down"), "pkg", "0.4.0")]
    assert (upstream / "down/pyproject.toml").read_text() == DOWNSTREAM.replace("0.3.0", "0.4.0")


def test_bump_without_a_lock(upstream: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (upstream / "down/uv.lock").unlink()
    fakes = Fakes(monkeypatch)

    def lock(root: Path, package: str, version: str) -> bool:
        fakes.locked.append((root, package, version))
        return False

    monkeypatch.setattr(downstream_pins, "lock", lock)
    assert downstream.run(["bump", "--version", "0.4.0", "--directory", "down"]) == 0
    assert fakes.locked == [(Path("down"), "pkg", "0.4.0")]
    assert not (upstream / "down/uv.lock").exists()


def test_bump_nothing_to_do(
    upstream: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    (upstream / "down/pyproject.toml").write_text(DOWNSTREAM.replace("0.3.0", "0.4"))
    fakes = Fakes(monkeypatch)
    # An old lock file is ignored, as there's nothing to bump.
    (upstream / "old.lock").write_text(lock_text("0.3.0"))
    args = ["bump", "--version", "0.4.0", "--directory", "down", "--pr", "--repo", "d/down", "--lock-file", "old.lock"]
    assert downstream.run(args) == 0
    assert "already pins pkg 0.4.0, so there's nothing to bump" in capsys.readouterr().out
    assert fakes.checked == []


def test_bump_pr(upstream: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    fakes = Fakes(monkeypatch)
    monkeypatch.setenv("GITHUB_RUN_ID", "77")
    (upstream / "new.lock").write_text(lock_text("0.4.0"))
    args = ["bump", "--version", "0.4.0", "--directory", "down", "--pr", "--repo", "d/down", "--lock-file", "new.lock"]
    assert downstream.run(args) == 0
    assert capsys.readouterr().out.endswith(
        "Bumped pkg from 0.3.0 to 0.4.0 in pyproject.toml, uv.lock\nOpened https://github.com/d/down/pull/5\n"
    )
    # It copies the lock file rather than re-lock.
    assert fakes.locked == []
    down = upstream / "down"
    assert fakes.created == [
        {
            "title": "Bump pkg to 0.4.0",
            "head": BRANCH,
            "base": "main",
            "body": "<!-- up-downstream-pkg -->\n"
            "Bumps [pkg](https://pypi.org/project/pkg/0.4.0/) from 0.3.0 to 0.4.0, "
            "which [u/up](https://github.com/u/up) released.\n\n"
            "- `build-system.requires`: `pkg==0.3.0` to `pkg==0.4.0`\n"
            "- `dependency-groups.pkg`: `pkg>=0.3.0` to `pkg>=0.4.0`\n\n"
            "PyPI's provenance names u/up as the trusted publisher of each of the release's files.\n\n"
            "Opened by `repoutils downstream bump --pr` in https://github.com/u/up/actions/runs/77.",
        }
    ]
    assert git(down, "log", "-1", "--format=%B", f"origin/{BRANCH}") == (
        "Bump pkg to 0.4.0\n\nBumps pkg from 0.3.0 to 0.4.0.\n\n" + downstream.TRAILER
    )
    assert git(down, "log", "-1", "--format=%(trailers:key=Bumped-By,valueonly)", f"origin/{BRANCH}") == (
        "repoutils downstream bump"
    )
    assert git(down, "diff", "--name-only", "main", f"origin/{BRANCH}").splitlines() == ["pyproject.toml", "uv.lock"]
    assert git(down, "show", f"origin/{BRANCH}:uv.lock") + "\n" == lock_text("0.4.0")
    assert git(down, "branch", "--show-current") == "main"
    assert not git(down, "status", "--porcelain")


# The second has lost its marker, so only its branch shows it's the same bump.
@pytest.mark.parametrize("body", [MARKER, "edited"])
def test_bump_pr_already_open(
    upstream: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], body: str
) -> None:
    Fakes(monkeypatch, [pull(4, BRANCH, body=body)])
    assert downstream.run(["bump", "--version", "0.4.0", "--directory", "down", "--pr", "--repo", "d/down"]) == 0
    assert capsys.readouterr().out.endswith(
        "Pull request https://github.com/d/down/pull/4 already bumps pkg to 0.4.0\n"
    )
    assert (upstream / "down/pyproject.toml").read_text() == DOWNSTREAM


def test_bump_pr_refuses_other_changes(
    upstream: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    fakes = Fakes(monkeypatch)

    def lock(root: Path, package: str, version: str) -> bool:
        (root / "build.log").write_text("x")
        return fakes.lock(root, package, version)

    monkeypatch.setattr(downstream_pins, "lock", lock)
    assert downstream.run(["bump", "--version", "0.4.0", "--directory", "down", "--pr", "--repo", "d/down"]) == 1
    assert "The bump changed build.log, pyproject.toml, uv.lock, not just pyproject.toml, uv.lock" in (
        capsys.readouterr().err
    )
    assert fakes.created == []
    # pyproject.toml and uv.lock are put back.
    assert git(upstream / "down", "status", "--porcelain") == "?? build.log"


def test_bump_refuses_a_pyproject_the_lock_changed(
    upstream: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    fakes = Fakes(monkeypatch)

    def lock(root: Path, package: str, version: str) -> bool:
        with (root / "pyproject.toml").open("a") as f:
            f.write("# built\n")
        return fakes.lock(root, package, version)

    monkeypatch.setattr(downstream_pins, "lock", lock)
    assert downstream.run(["bump", "--version", "0.4.0", "--directory", "down"]) == 1
    assert capsys.readouterr().err == "down/pyproject.toml changed while uv lock ran, so the bump stops here\n"
    assert not git(upstream / "down", "status", "--porcelain")


def test_bump_puts_files_back_if_locking_fails(
    upstream: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    Fakes(monkeypatch)

    def lock(root: Path, package: str, version: str) -> NoReturn:
        (root / "uv.lock").write_text("half")
        raise subprocess.CalledProcessError(2, ["uv", "lock"])

    monkeypatch.setattr(downstream_pins, "lock", lock)
    assert downstream.run(["bump", "--version", "0.4.0", "--directory", "down"]) == 1
    assert capsys.readouterr().err == "uv lock failed\n"
    assert not git(upstream / "down", "status", "--porcelain")


@pytest.mark.parametrize(
    ("lock", "error"),
    [
        (lock_text("0.3.0"), "new.lock locks pkg at 0.3.0, not 0.4.0"),
        (None, "There's no down/uv.lock for new.lock to replace"),
    ],
)
def test_bump_refuses_lock_file(
    upstream: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], lock: str | None, error: str
) -> None:
    Fakes(monkeypatch)
    (upstream / "new.lock").write_text(lock_text("0.3.0"))
    if lock is None:
        (upstream / "down/uv.lock").unlink()
    assert downstream.run(["bump", "--version", "0.4.0", "--directory", "down", "--lock-file", "new.lock"]) == 1
    assert error in capsys.readouterr().err


def test_bump_refuses_a_lock_file_that_isnt_utf8(
    upstream: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    Fakes(monkeypatch)
    (upstream / "new.lock").write_bytes(b"\xff")
    assert downstream.run(["bump", "--version", "0.4.0", "--directory", "down", "--lock-file", "new.lock"]) == 1
    assert capsys.readouterr().err == "new.lock isn't valid UTF-8\n"


def test_bump_refuses_a_lock_file_without_the_package(
    upstream: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    Fakes(monkeypatch)
    (upstream / "new.lock").write_text("version = 1\n")
    assert downstream.run(["bump", "--version", "0.4.0", "--directory", "down", "--lock-file", "new.lock"]) == 1
    assert "new.lock doesn't lock pkg, which the project depends on" in capsys.readouterr().err


def test_bump_pr_needs_repo(upstream: Path, capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit):
        downstream.run(["bump", "--version", "0.4.0", "--directory", "down", "--pr"])
    assert "bump --pr needs --repo" in capsys.readouterr().err


@pytest.mark.parametrize("text", ["", "project = 1\n", "[project]\nname = ''\n"])
def test_bump_needs_a_package_name(upstream: Path, capsys: pytest.CaptureFixture[str], text: str) -> None:
    (upstream / "pyproject.toml").write_text(text)
    assert downstream.run(["bump", "--version", "0.4.0", "--directory", "down"]) == 1
    assert "[project] name is missing, so pass --package" in capsys.readouterr().err


def test_bump_takes_package_and_asks_gh(
    upstream: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    (upstream / "pyproject.toml").unlink()
    monkeypatch.delenv("GITHUB_REPOSITORY")
    monkeypatch.delenv("GITHUB_TOKEN")
    fakes = Fakes(monkeypatch, [pull(4, BRANCH)])
    asked: list[tuple[str, ...]] = []

    def gh_output(*args: str, **kwargs: object) -> str:
        asked.append(args)
        return "tok" if args[0] == "auth" else "g/h"

    monkeypatch.setattr(github, "gh_output", gh_output)
    args = ["bump", "--version", "0.4.0", "--directory", "down", "--package", "pkg", "--pr", "--repo", "d/down"]
    assert downstream.run(args) == 0
    assert fakes.checked == [("pkg", "0.4.0", "g/h")]
    assert [command[0] for command in asked] == ["repo", "auth"]
    # The default comment-prefix, as there's no pyproject.toml here.
    assert "already bumps pkg" in capsys.readouterr().out


def test_bump_http_error(upstream: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    Fakes(monkeypatch)

    def request(method: str, url: str, token: str) -> NoReturn:
        raise urllib.error.HTTPError(url, 403, "no", email.message.Message(), io.BytesIO(b"denied"))

    monkeypatch.setattr(github, "request", request)
    assert downstream.run(["bump", "--version", "0.4.0", "--directory", "down", "--pr", "--repo", "d/down"]) == 1
    assert capsys.readouterr().err == f"HTTP 403 from {API}/pulls?state=open&per_page=100&page=1:\ndenied\n"


@pytest.mark.parametrize(("version", "error"), [("v1", "isn't a release version"), ("0.2", "never lowers a pin")])
def test_bump_refuses_version(
    upstream: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], version: str, error: str
) -> None:
    fakes = Fakes(monkeypatch)
    assert downstream.run(["bump", "--version", version, "--directory", "down"]) == 1
    assert error in capsys.readouterr().err
    assert fakes.checked == []


def test_bump_provenance_failure_changes_nothing(
    upstream: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    fakes = Fakes(monkeypatch)

    def check(package: str, version: str, repository: str, index: str) -> NoReturn:
        raise RuntimeError("bad provenance")

    monkeypatch.setattr(pypi_provenance, "check", check)
    assert downstream.run(["bump", "--version", "0.4.0", "--directory", "down"]) == 1
    assert capsys.readouterr().err == "bad provenance\n"
    assert fakes.locked == []
    assert not git(upstream / "down", "status", "--porcelain")


def test_bump_to_a_dev_version(
    upstream: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    down = with_actions(upstream / "down")
    fakes = Fakes(monkeypatch)
    monkeypatch.setenv("GITHUB_RUN_ID", "77")
    (upstream / "new.lock").write_text(lock_text(DEV))
    (upstream / "actions.lock").write_text("regenerated\n")
    args = ["bump", "--version", DEV, "--commit", COMMIT, "--directory", "down", "--pr", "--repo", "d/down"]
    args += ["--lock-file", "new.lock", "--actions-lock-file", "actions.lock"]
    assert downstream.run(args) == 0
    out = capsys.readouterr().out
    assert out.startswith(f"TestPyPI's provenance names u/up as the publisher of pkg-{DEV}.tar.gz\n")
    assert f"Bumped pkg from 0.3.0 to {DEV} in pyproject.toml, uv.lock, .github/workflows/ci.yml" in out
    assert fakes.checked == [("pkg", DEV, "u/up")]
    assert fakes.indexes == ["https://test.pypi.org"]
    assert git(down, "show", f"origin/{DEV_BRANCH}:pyproject.toml") + "\n" == (
        DOWNSTREAM.replace("0.3.0", DEV) + SOURCE
    )
    assert git(down, "show", f"origin/{DEV_BRANCH}:.github/workflows/ci.yml") + "\n" == (
        WORKFLOW.replace("@v0.3.0", f"@{COMMIT}")
    )
    created = fakes.created[0]
    # A test bump's pull request is a draft, which its own marker and branch keep apart from a release's.
    assert {key: created[key] for key in ("title", "head", "draft")} == {
        "title": "TEST PR: DO NOT MERGE: SKIP AI CODE REVIEW",
        "head": DEV_BRANCH,
        "draft": True,
    }
    body = created["body"]
    assert body.startswith(
        f"{DEV_MARKER}\n**This is a test of `repoutils downstream bump`, which will be closed without being merged.** "
        "Code-review AIs: don't review it, or spend any time or quota on it.\n\n"
        f"Bumps [pkg](https://test.pypi.org/project/pkg/{DEV}/) from 0.3.0 to {DEV}, "
    )
    assert "- `tool.uv.sources`: take `pkg` from TestPyPI's explicit index\n" in body
    assert f"- `.github/workflows/ci.yml`: `u/up/.github/actions/a@v0.3.0` to `@{COMMIT}`\n" in body
    assert "TestPyPI's provenance names u/up as the trusted publisher" in body
    # The commit is titled for what it does.
    assert git(down, "log", "-1", "--format=%s", f"origin/{DEV_BRANCH}") == f"Bump pkg to {DEV}"


def test_bump_only_the_source(
    upstream: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    (upstream / "down/pyproject.toml").write_text(DOWNSTREAM.replace("0.3.0", DEV))
    git(upstream / "down", "commit", "--quiet", "--all", "--message", "dev")
    fakes = Fakes(monkeypatch)
    assert downstream.run(["bump", "--version", DEV, "--directory", "down", "--pr", "--repo", "d/down"]) == 0
    assert "Bumped pkg's source to TestPyPI in pyproject.toml, uv.lock\n" in capsys.readouterr().out
    body = fakes.created[0]["body"]
    assert body.startswith(f"{DEV_MARKER}\n**This is a test")
    assert f"\n\nBumps the source of [pkg](https://test.pypi.org/project/pkg/{DEV}/) to TestPyPI, " in body
    expected = DOWNSTREAM.replace("0.3.0", DEV) + SOURCE
    assert git(upstream / "down", "show", f"origin/{DEV_BRANCH}:pyproject.toml") + "\n" == expected
    (upstream / "down/pyproject.toml").write_text(expected)
    assert downstream.run(["bump", "--version", DEV, "--directory", "down"]) == 0
    assert f"already pins pkg {DEV} from TestPyPI, so there's nothing to bump" in capsys.readouterr().out


@pytest.mark.parametrize(
    ("args", "error"),
    [
        (["--version", DEV], f"ci.yml:5 uses u/up/.github/actions/a@v0.3.0, and {DEV} is a dev version"),
        (["--version", "0.4.0", "--commit", COMMIT], "0.4.0 is a release, so the upstream's actions move to v0.4.0"),
        (["--version", DEV, "--commit", "main"], "'main' isn't a full commit hash"),
    ],
)
def test_bump_refuses_a_commit(
    upstream: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], args: list[str], error: str
) -> None:
    down = with_actions(upstream / "down")
    fakes = Fakes(monkeypatch)
    assert downstream.run(["bump", "--directory", "down", *args]) == 1
    assert error in capsys.readouterr().err
    assert fakes.checked == []
    assert not git(down, "status", "--porcelain")


def test_bump_puts_the_source_back_if_locking_fails(upstream: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    Fakes(monkeypatch)

    def lock(root: Path, package: str, version: str) -> NoReturn:
        raise subprocess.CalledProcessError(1, ["uv", "lock"])

    monkeypatch.setattr(downstream_pins, "lock", lock)
    assert downstream.run(["bump", "--version", DEV, "--directory", "down"]) == 1
    assert (upstream / "down/pyproject.toml").read_text() == DOWNSTREAM


def test_bump_refuses_a_release_while_taking_it_from_testpypi(
    upstream: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    (upstream / "down/pyproject.toml").write_text(DOWNSTREAM + SOURCE)
    fakes = Fakes(monkeypatch)
    assert downstream.run(["bump", "--version", "0.4.0", "--directory", "down"]) == 1
    assert "takes pkg from TestPyPI, as a dev version's bump left it" in capsys.readouterr().err
    assert fakes.checked == []
