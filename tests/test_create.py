import io
import shlex
import shutil
import subprocess
import sys
import tomllib
import urllib.error
from collections.abc import Callable
from datetime import UTC, datetime
from email.message import Message
from pathlib import Path
from typing import override

import pytest

from repoutils import build_info, cli, pypi_provenance, skeleton
from repoutils.commands import create
from repoutils.commands.create import Request

COMMIT = "0123456789abcdef0123456789abcdef01234567"
RELEASE = build_info.BuildInfo("1.2.3", COMMIT, False, None, "v1.2.3", 0)
PINS = skeleton.read_pins()
# The real lookup, which the tools fixture replaces in create.
LATEST_RELEASE = create.latest_release
# What the fake runner prints for each command it's asked to capture.
OUTPUTS: dict[tuple[str, ...], str] = {
    ("git", "config", "user.name"): "Ada Lovelace",
    ("git", "config", "user.email"): "ada@example.com",
    ("uv", "--version"): f"uv {PINS.uv} (abc 2026-01-01)",
    ("just", "--version"): f"just {PINS.just}",
    ("gh", "auth", "status"): "Logged in",
    ("gh", "extension", "list"): "gh actions-lock\tgithub/gh-actions-lock\tv0.4.1",
    ("gh", "api", "user", "--jq", ".login"): "ada",
}


IDENTITY = ["git", "-c", "user.name=Ada Lovelace", "-c", "user.email=ada@example.com"]


class Runner:
    """Records every command, and fails those that fail says to."""

    def __init__(
        self, outputs: dict[tuple[str, ...], str] | None = None, fails: Callable[[list[str]], bool] = lambda args: False
    ) -> None:
        self.outputs = OUTPUTS if outputs is None else outputs
        self.fails = fails
        self.calls: list[list[str]] = []

    def __call__(self, args: list[str], cwd: Path, capture: bool) -> subprocess.CompletedProcess[str]:
        self.calls.append(args)
        if self.fails(args) or (capture and tuple(args) not in self.outputs):
            return subprocess.CompletedProcess(args, 1, "", "an error")
        return subprocess.CompletedProcess(args, 0, self.outputs.get(tuple(args), "") if capture else None, "")

    @property
    def steps(self) -> list[list[str]]:
        """The commands that printed to the terminal, which are the steps."""
        captured = {tuple(args) for args in OUTPUTS}
        return [args for args in self.calls if tuple(args) not in captured]


@pytest.fixture(autouse=True)
def tools(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(shutil, "which", lambda tool: f"/usr/bin/{tool}")
    # The latest release on PyPI is RELEASE's version.
    monkeypatch.setattr(create, "latest_release", lambda: "1.2.3")


def test_makes_the_project_in_order(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    runner = Runner()
    directory = tmp_path / "new-project"
    assert create.main(Request(directory, features=frozenset({"pypi-publication"})), runner, RELEASE) == 0
    force_add = runner.steps[6]
    assert force_add[:4] == ["git", "add", "-f", "--"]
    assert {"CLAUDE.md", "uv.lock", ".github/workflows/actions.lock", "pyproject.toml", ".python-version"} <= set(
        force_add[4:]
    )
    assert runner.steps[:6] + runner.steps[7:] == [
        ["git", "init", "-q", "-b", "main"],
        ["git", "symbolic-ref", "HEAD", "refs/heads/main"],
        ["uv", "lock", "--upgrade-package", "repoutils==1.2.3"],
        ["just", "requirements-fix"],
        ["just", "actions-lock"],
        ["git", "add", "-A"],
        ["just", "sync", "check", "coverage"],
        [*IDENTITY, "commit", "-q", "-m", "Create new-project with repoutils 1.2.3"],
        ["just", "build", "smoke"],
    ]
    pyproject = (directory / "pyproject.toml").read_text(encoding="utf-8")
    assert 'name = "new-project"' in pyproject
    assert "Ada Lovelace" in pyproject
    assert (directory / "src" / "new_project" / "__init__.py").is_file()
    out = capsys.readouterr().out
    assert "$ uv lock" in out
    assert "1. Create the GitHub repository ada/new-project and push main" in out
    assert "4. Add ada/new-project's publish-pypi.yml as a trusted publisher" in out
    assert "5. Ask the maintainers of sjktools/repoutils" in out
    assert "6. main stays unreleased at version 0.0.0" in out


def test_without_pypi_publication_nothing_runs_after_the_commit(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    runner = Runner()
    assert create.main(Request(tmp_path / "lib", owner="org"), runner, RELEASE) == 0
    assert runner.steps[-2:] == [
        ["just", "sync", "check", "coverage"],
        [*IDENTITY, "commit", "-q", "-m", "Create lib with repoutils 1.2.3"],
    ]
    # --owner means gh isn't asked for its user.
    assert ["gh", "api", "user", "--jq", ".login"] not in runner.calls
    out = capsys.readouterr().out
    assert "org/lib" in out
    assert "trusted publisher" not in out
    assert "Bump Version" not in out


def test_a_failed_check_leaves_no_commit(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    runner = Runner(fails=lambda args: args[:2] == ["just", "sync"])
    directory = tmp_path / "proj"
    assert create.main(Request(directory), runner, RELEASE) == 1
    assert not any("commit" in args for args in runner.calls)
    assert (directory / "pyproject.toml").is_file()
    err = capsys.readouterr().err
    assert "`just sync check coverage` failed with exit code 1" in err
    assert "left as it is, uncommitted" in err


def test_a_failed_smoke_takes_the_commit_back(tmp_path: Path) -> None:
    runner = Runner(fails=lambda args: args[:2] == ["just", "build"])
    assert create.main(Request(tmp_path / "proj", features=frozenset({"pypi-publication"})), runner, RELEASE) == 1
    assert runner.calls[-1] == ["git", "update-ref", "-d", "HEAD"]


def test_an_interrupted_smoke_takes_the_commit_back(tmp_path: Path) -> None:
    def run(args: list[str], cwd: Path, capture: bool) -> subprocess.CompletedProcess[str]:
        if args[:2] == ["just", "build"]:
            raise KeyboardInterrupt
        return runner(args, cwd, capture)

    runner = Runner()
    with pytest.raises(KeyboardInterrupt):
        create.main(Request(tmp_path / "proj", features=frozenset({"pypi-publication"})), run, RELEASE)
    assert runner.calls[-1] == ["git", "update-ref", "-d", "HEAD"]


def test_says_so_when_the_commit_cant_be_taken_back(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    runner = Runner(fails=lambda args: args[:2] in (["just", "build"], ["git", "update-ref"]))
    directory = tmp_path / "proj"
    assert create.main(Request(directory, features=frozenset({"pypi-publication"})), runner, RELEASE) == 1
    err = capsys.readouterr().err
    assert f"so did `git update-ref -d HEAD`, so {directory} still has the commit" in err
    assert "uncommitted" not in err


@pytest.mark.parametrize(
    "failing",
    [
        ["uv", "lock", "--upgrade-package", "repoutils==1.2.3"],
        ["just", "actions-lock"],
        ["git", "init", "-q", "-b", "main"],
    ],
)
def test_a_failed_step_stops(tmp_path: Path, failing: list[str]) -> None:
    runner = Runner(fails=lambda args: args == failing)
    assert create.main(Request(tmp_path / "proj"), runner, RELEASE) == 1
    assert runner.steps[-1] == failing


def test_refuses_an_existing_directory(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    runner = Runner()
    assert create.main(Request(tmp_path), runner, RELEASE) == 1
    assert runner.calls == []
    assert "already exists" in capsys.readouterr().err


def test_refuses_a_broken_link(tmp_path: Path) -> None:
    (tmp_path / "link").symlink_to(tmp_path / "missing")
    assert create.main(Request(tmp_path / "link"), Runner(), RELEASE) == 1


# Windows takes `..` out of a path itself, and making a link needs privileges there.
POSIX_ONLY = pytest.mark.skipif(sys.platform == "win32", reason="POSIX resolves .. after the directory before it")


@pytest.mark.parametrize(
    "parent",
    [
        Path("missing"),
        pytest.param(Path("missing") / "..", marks=POSIX_ONLY),
        pytest.param(Path("file") / "..", marks=POSIX_ONLY),
        pytest.param(Path("loop"), marks=POSIX_ONLY),
    ],
)
def test_refuses_a_missing_parent(tmp_path: Path, parent: Path, capsys: pytest.CaptureFixture[str]) -> None:
    (tmp_path / "file").touch()
    if parent == Path("loop"):
        (tmp_path / "loop").symlink_to(tmp_path / "loop")
    runner = Runner()
    assert create.main(Request(tmp_path / parent / "proj"), runner, RELEASE) == 1
    assert runner.calls == []
    assert f"{tmp_path / parent} isn't a directory" in capsys.readouterr().err


@pytest.mark.parametrize("name", ["-bad", "has space", "class", "1st"])
def test_refuses_an_invalid_name(tmp_path: Path, name: str, capsys: pytest.CaptureFixture[str]) -> None:
    runner = Runner()
    assert create.main(Request(tmp_path / name), runner, RELEASE) == 1
    assert runner.calls == []
    assert not (tmp_path / name).exists()
    assert repr(name) in capsys.readouterr().err


def test_refuses_a_bad_option_before_any_change(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    runner = Runner()
    assert create.main(Request(tmp_path / "proj", python=PINS.oldest_python - 1), runner, RELEASE) == 1
    assert runner.steps == []
    assert not (tmp_path / "proj").exists()
    assert "the oldest Python must be" in capsys.readouterr().err


def test_lists_every_missing_prerequisite(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(shutil, "which", lambda tool: None if tool == "just" else f"/usr/bin/{tool}")
    outputs: dict[tuple[str, ...], str] = {
        ("git", "config", "user.email"): "ada@example.com",
        ("uv", "--version"): "uv 0.1.0",
        ("gh", "extension", "list"): "",
    }
    runner = Runner(outputs)
    assert create.main(Request(tmp_path / "proj"), runner, RELEASE) == 1
    assert runner.steps == []
    assert not (tmp_path / "proj").exists()
    err = capsys.readouterr().err
    assert "just isn't installed" in err
    assert "Git has no user.name" in err
    assert "Git has no user.email" not in err
    assert f"uv is 0.1.0, but a new project needs {PINS.uv} or later" in err
    assert "gh isn't logged in" in err
    assert "gh has no gh-actions-lock extension" in err


def test_a_version_it_cant_read(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    runner = Runner({**OUTPUTS, ("just", "--version"): "just"})
    assert create.main(Request(tmp_path / "proj"), runner, RELEASE) == 1
    assert "`just --version` gave no version" in capsys.readouterr().err


def test_no_gh_user(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    outputs = {key: value for key, value in OUTPUTS.items() if key[:2] != ("gh", "api")}
    assert create.main(Request(tmp_path / "proj"), Runner(outputs), RELEASE) == 1
    assert "give the owner with --owner" in capsys.readouterr().err


@pytest.mark.parametrize(
    ("info", "kind"),
    [
        (RELEASE, "pypi"),
        (build_info.BuildInfo("1.2.4.dev7", COMMIT, False, None), "testpypi"),
        (build_info.BuildInfo("1.2.3", COMMIT, False, None, "v1.2.3", 2), "git"),
        # A build by an older hook doesn't say how far it is from its tag.
        (build_info.BuildInfo("1.2.3", COMMIT, False, None), "git"),
        (build_info.BuildInfo("1.2.3", COMMIT, False, Path("/src/repoutils"), "v1.2.3", 0), "pypi"),
        (build_info.BuildInfo("1.2.3", COMMIT, True, Path("/src/repoutils"), "v1.2.3", 0), "path"),
        # A checkout's changes are on no index, even at a dev version.
        (build_info.BuildInfo("1.2.4.dev7", COMMIT, True, Path("/src/repoutils")), "path"),
    ],
)
def test_source(info: build_info.BuildInfo, kind: str) -> None:
    found = create.source(info)
    assert found.kind == kind
    assert found.version == info.version
    assert found.path == (info.checkout if kind == "path" else None)


@pytest.mark.parametrize(
    ("info", "message"),
    [
        (build_info.BuildInfo(None, None, None, None), "can't tell which version"),
        (build_info.BuildInfo("1.2.3", None, None, None), "records no commit"),
        (build_info.BuildInfo("1.2.3", COMMIT, True, None), "built with uncommitted changes"),
    ],
)
def test_source_errors(info: build_info.BuildInfo, message: str) -> None:
    with pytest.raises(create.CreateError, match=message):
        create.source(info)


def test_unusable_source_changes_nothing(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    runner = Runner()
    request = Request(tmp_path / "proj", repoutils_from=create.RUNNING)
    assert create.main(request, runner, build_info.BuildInfo(None, None, None, None)) == 1
    assert runner.steps == []
    assert not (tmp_path / "proj").exists()


def test_reads_the_running_build(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(build_info, "read", lambda: RELEASE)
    runner = Runner()
    assert create.main(Request(tmp_path / "proj", repoutils_from=create.RUNNING), runner) == 0
    assert "repoutils>=1.2.3" in (tmp_path / "proj" / "pyproject.toml").read_text(encoding="utf-8")


@pytest.mark.parametrize(
    "info",
    [
        build_info.BuildInfo("1.3.0.dev4", COMMIT, False, None),
        build_info.BuildInfo("1.2.3", COMMIT, False, None, "v1.2.3", 2),
        build_info.BuildInfo("1.2.3", COMMIT, True, Path("/src/repoutils"), "v1.2.3", 0),
    ],
)
def test_the_latest_release_by_default(
    tmp_path: Path, info: build_info.BuildInfo, capsys: pytest.CaptureFixture[str]
) -> None:
    runner = Runner()
    assert create.main(Request(tmp_path / "proj"), runner, info) == 0
    pyproject = (tmp_path / "proj" / "pyproject.toml").read_text(encoding="utf-8")
    assert "repoutils>=1.2.3" in pyproject
    assert "[tool.uv.sources]" not in pyproject
    assert ["uv", "lock", "--upgrade-package", "repoutils==1.2.3"] in runner.steps
    assert "sjktools/repoutils/.github/actions/setup-uv-just@v1.2.3" in (
        tmp_path / "proj" / ".github" / "workflows" / "ci.yml"
    ).read_text(encoding="utf-8")
    out = capsys.readouterr().out
    assert "DOWNSTREAM_REPOS" in out
    assert "not a release" not in out
    assert "which is newer" in out


def test_a_failed_lookup_changes_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def fail() -> str:
        raise create.CreateError("can't find the latest release of repoutils")

    monkeypatch.setattr(create, "latest_release", fail)
    runner = Runner()
    assert create.main(Request(tmp_path / "proj"), runner, RELEASE) == 1
    assert "can't find the latest release" in capsys.readouterr().err
    assert runner.steps == []
    assert not (tmp_path / "proj").exists()


@pytest.mark.parametrize(
    ("info", "warning"),
    [
        (RELEASE, None),
        (build_info.BuildInfo("1.2.3", COMMIT, False, Path("/src/repoutils"), "v1.2.3", 0), None),
        (build_info.BuildInfo("1.2.4", COMMIT, False, None, "v1.2.4", 0), "which is newer"),
        (build_info.BuildInfo("1.3.0.dev4", COMMIT, False, None), "which is newer"),
        (build_info.BuildInfo("1.2.3", COMMIT, False, None, "v1.2.3", 2), "which is newer"),
        (build_info.BuildInfo("1.2.3", COMMIT, True, Path("/src/repoutils"), "v1.2.3", 0), "which is newer"),
        # A build by an older hook doesn't say whether it's at its tag.
        (build_info.BuildInfo("1.2.3", COMMIT, False, None), "which is newer"),
        (build_info.BuildInfo(None, None, None, None), "which is newer"),
        (build_info.BuildInfo("1.2", COMMIT, False, None, "v1.2", 0), "which is older"),
        (build_info.BuildInfo("1.2.3.dev1", COMMIT, False, None), "which is older"),
    ],
)
def test_template_note(info: build_info.BuildInfo, warning: str | None) -> None:
    note = create.template_note(info, "1.2.3")
    if warning is None:
        assert note is None
    else:
        assert note is not None
        assert warning in note
        option = "--repoutils-from running" if warning == "which is newer" else "uvx repoutils@latest create"
        assert option in note


def test_warns_before_and_after(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    info = build_info.BuildInfo("1.2.2", COMMIT, False, None, "v1.2.2", 0)
    assert create.main(Request(tmp_path / "proj"), Runner(), info) == 0
    captured = capsys.readouterr()
    assert "repoutils create: warning: The project gets repoutils 1.2.3" in captured.err
    assert "which is older" in captured.out


def test_no_warning_with_the_running_build(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    info = build_info.BuildInfo("1.3.0.dev4", COMMIT, False, None)
    assert create.main(Request(tmp_path / "proj", repoutils_from=create.RUNNING), Runner(), info) == 0
    captured = capsys.readouterr()
    assert "the latest release" not in captured.out + captured.err
    assert "from testpypi, not a release" in captured.out


@pytest.mark.parametrize(
    ("releases", "latest"),
    [
        ({"1.2.3": [{"yanked": False}], "1.10.0": [{"yanked": False}], "1.9.0": [{}]}, "1.10.0"),
        # A yanked release, a release with no files, and a dev version don't count.
        ({"1.2.3": [{}], "1.3.0": [{"yanked": True}], "1.4.0": [], "1.5.0.dev1": [{}], "2.0rc1": [{}]}, "1.2.3"),
    ],
)
def test_latest_release(monkeypatch: pytest.MonkeyPatch, releases: dict[str, object], latest: str) -> None:
    urls: list[str] = []

    def get_json(url: str) -> object:
        urls.append(url)
        return {"releases": releases}

    monkeypatch.setattr(pypi_provenance, "get_json", get_json)
    assert LATEST_RELEASE() == latest
    assert urls == ["https://pypi.org/pypi/repoutils/json"]


@pytest.mark.parametrize(
    ("error", "message"),
    [
        (urllib.error.HTTPError("u", 503, "down", Message(), io.BytesIO(b"")), "PyPI answered HTTP 503"),
        (urllib.error.URLError("no network"), "no network"),
        (ValueError("not JSON"), "not JSON"),
    ],
)
def test_latest_release_errors(monkeypatch: pytest.MonkeyPatch, error: Exception, message: str) -> None:

    def get_json(url: str) -> object:
        raise error

    monkeypatch.setattr(pypi_provenance, "get_json", get_json)
    with pytest.raises(create.CreateError, match=message):
        LATEST_RELEASE()


@pytest.mark.parametrize("body", [{"releases": {}}, {"releases": {"1.0.0.dev1": [{}]}}, [], {"releases": []}])
def test_latest_release_none(monkeypatch: pytest.MonkeyPatch, body: object) -> None:
    monkeypatch.setattr(pypi_provenance, "get_json", lambda url: body)
    with pytest.raises(create.CreateError, match="PyPI has no release of repoutils"):
        LATEST_RELEASE()


def test_command_line(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    requests: list[Request] = []

    def main(request: Request) -> int:
        requests.append(request)
        return 0

    monkeypatch.setattr(create, "main", main)
    argv = [str(tmp_path / "p"), "--kind", "app", "--screenshots", "--djlint", "--license", "MIT"]
    argv += ["--python", "3.13", "--owner", "org", "--description", "A tool.", "--repoutils-from", "running"]
    assert cli.main(["create", *argv]) == 0
    assert requests == [
        Request(tmp_path / "p", "app", frozenset({"screenshots", "djlint"}), "MIT", "A tool.", 13, "org", "running")
    ]
    assert cli.main(["create", str(tmp_path / "q")]) == 0
    assert requests[-1] == Request(tmp_path / "q")


def test_command_line_refuses_a_bad_python(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit):
        cli.main(["create", "p", "--python", "3"])
    assert "isn't a Python version of the form 3.N" in capsys.readouterr().err


@pytest.mark.parametrize(
    ("info", "note", "downstream"),
    [
        (build_info.BuildInfo("1.2.3", COMMIT, True, Path("/src/repoutils")), "which only this machine has", False),
        (
            build_info.BuildInfo("1.2.3", COMMIT, False, None, "v1.2.3", 2),
            f"from git, not a release. `downstream bump` moves it to the first release whose tag contains {COMMIT}.",
            True,
        ),
        (build_info.BuildInfo("1.2.4.dev5", COMMIT, False, None), "from testpypi, not a release.", True),
    ],
)
def test_a_project_that_isnt_from_a_release(
    tmp_path: Path, info: build_info.BuildInfo, note: str, downstream: bool, capsys: pytest.CaptureFixture[str]
) -> None:
    assert create.main(Request(tmp_path / "proj", repoutils_from=create.RUNNING), Runner(), info) == 0
    out = capsys.readouterr().out
    assert note in out
    # downstream bump can move a project from a commit that a release contains, but not from a path.
    assert ("DOWNSTREAM_REPOS" in out) is downstream


def test_next_steps_quote_the_directory(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    (tmp_path / "Ada Lovelace").mkdir()
    assert create.main(Request(tmp_path / "Ada Lovelace" / "proj"), Runner(), RELEASE) == 0
    quoted = shlex.quote(str(tmp_path / "Ada Lovelace" / "proj"))
    out = capsys.readouterr().out
    assert f"--source {quoted} --push" in out
    assert f"2. In {quoted}, run `just github-settings-ensure`" in out


@pytest.mark.parametrize(("private", "visibility"), [(False, "--public"), (True, "--private")])
def test_the_repository_is_public_unless_private(
    tmp_path: Path, private: bool, visibility: str, capsys: pytest.CaptureFixture[str]
) -> None:
    directory = tmp_path / "proj"
    assert create.main(Request(directory, private=private), Runner(), RELEASE) == 0
    out = capsys.readouterr().out
    assert f"`gh repo create ada/proj {visibility} --source {shlex.quote(str(directory))} --push`" in out
    security = tomllib.loads((directory / "pyproject.toml").read_text(encoding="utf-8"))["tool"]["repoutils"][
        "security-settings"
    ]
    assert ("secret-protection" in security) is not private


def test_command_line_private(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    requests: list[Request] = []

    def main(request: Request) -> int:
        requests.append(request)
        return 0

    monkeypatch.setattr(create, "main", main)
    assert cli.main(["create", str(tmp_path / "p")]) == 0
    assert cli.main(["create", "--private", str(tmp_path / "q")]) == 0
    assert requests == [Request(tmp_path / "p"), Request(tmp_path / "q", private=True)]


def test_takes_dot_dot_out_of_the_directory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    (tmp_path / "here").mkdir()
    monkeypatch.chdir(tmp_path / "here")
    runner = Runner()
    assert create.main(Request(Path("../proj")), runner, RELEASE) == 0
    proj = tmp_path.resolve() / "proj"
    assert proj.is_dir()
    out = capsys.readouterr().out
    assert ".." not in out
    assert f"Made proj in {proj}," in out
    assert f"--source {shlex.quote(str(proj))} --push" in out


@pytest.mark.skipif(sys.platform == "win32", reason="making a link needs privileges on Windows")
def test_resolves_a_link_before_dot_dot(tmp_path: Path) -> None:
    (tmp_path / "real" / "sub").mkdir(parents=True)
    (tmp_path / "link").symlink_to(tmp_path / "real" / "sub")
    # normpath would give tmp_path / "proj", but the link's parent is real.
    assert create.resolve(tmp_path / "link" / ".." / "proj") == (tmp_path / "real" / "proj").resolve()


def test_resolves_a_directory_of_dot_dot(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (tmp_path / "here").mkdir()
    monkeypatch.chdir(tmp_path / "here")
    assert create.resolve(Path("..")) == tmp_path.resolve()
    assert create.resolve(Path(".")) == (tmp_path / "here").resolve()


def test_an_error_shows_the_resolved_directory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    (tmp_path / "here").mkdir()
    (tmp_path / "proj").mkdir()
    monkeypatch.chdir(tmp_path / "here")
    assert create.main(Request(Path("../proj")), Runner(), RELEASE) == 1
    assert f"{tmp_path.resolve() / 'proj'} already exists" in capsys.readouterr().err


def test_runs_commands_without_pythonpath(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PYTHONPATH", "/elsewhere")
    monkeypatch.setenv("VIRTUAL_ENV", "/elsewhere/.venv")
    monkeypatch.setenv("UV_PROJECT_ENVIRONMENT", "/elsewhere/.venv")
    monkeypatch.setenv("GIT_DIR", "/elsewhere/.git")
    names = ("PYTHONPATH", "VIRTUAL_ENV", "UV_PROJECT_ENVIRONMENT", "GIT_DIR")
    script = f"import os; print(sorted(k for k in {names!r} if k in os.environ))"
    result = create._run([sys.executable, "-c", script], tmp_path, True)
    assert result.stdout.strip() == "[]"


def test_runs_nothing_that_isnt_installed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(shutil, "which", lambda tool: None)
    runner = Runner()
    assert create.main(Request(tmp_path / "proj"), runner, RELEASE) == 1
    assert runner.calls == []
    err = capsys.readouterr().err
    assert all(f"{tool} isn't installed" in err for tool in ("git", "uv", "just", "gh"))


# A uv.lock in which repoutils and a dev tool need one package, and Django another.
LOCK = """\
version = 1

[[package]]
name = "repoutils"
version = "1.2.3"

[[package]]
name = "pylint"
version = "4.0.0"
dependencies = [{ name = "astroid" }]

[[package]]
name = "astroid"
version = "4.0.0"

[[package]]
name = "pytest-cov"
version = "7.0.0"
dependencies = [{ name = "pytest" }]

[[package]]
name = "pytest"
version = "9.0.0"

[package.optional-dependencies]
dev = [{ name = "Pygments" }]

[[package]]
name = "pygments"
version = "2.0.0"

[[package]]
name = "django"
version = "6.0.0"
dependencies = [{ name = "asgiref" }, { name = "sqlparse" }]

[[package]]
name = "asgiref"
version = "3.0.0"

[[package]]
name = "sqlparse"
version = "0.5.0"

[[package]]
name = "pytest-django"
version = "4.0.0"
dependencies = [{ name = "pytest" }]
"""
NOW = datetime(2026, 12, 26, 1, 2, 3, tzinfo=UTC)


def test_dependency_closure_follows_dependencies_and_extras() -> None:
    assert create.dependency_closure(LOCK, ["PyLint", "pytest_cov", "missing"]) == {
        "pylint",
        "astroid",
        "pytest-cov",
        "pytest",
        "pygments",
    }


def test_the_cooldown_lock_leaves_out_the_last_seven_days_but_for_repoutils_and_its_dev_tools() -> None:
    args = create.cooldown_lock(LOCK, NOW)
    # A release after the cutoff is left out, which uv does for every package
    # but those with their own date.
    assert args[:4] == ["uv", "lock", "--exclude-newer", "2026-12-19T01:02:03Z"]
    exempt = {value.split("=")[0]: value.split("=")[1] for value in args[5::2]}
    assert set(args[4::2]) == {"--exclude-newer-package"}
    assert exempt == dict.fromkeys(
        ["astroid", "pygments", "pylint", "pytest", "pytest-cov", "repoutils"], "2026-12-26T01:02:03Z"
    )
    # Django and what it alone needs get the cutoff.
    assert not {"django", "asgiref", "sqlparse", "pytest-django"} & set(exempt)


class LockingRunner(Runner):
    """A Runner whose `uv lock` writes LOCK."""

    @override
    def __call__(self, args: list[str], cwd: Path, capture: bool) -> subprocess.CompletedProcess[str]:
        if args[:2] == ["uv", "lock"]:
            (cwd / "uv.lock").write_text(LOCK, encoding="utf-8")
        return super().__call__(args, cwd, capture)


def test_a_django_project_locks_with_the_cooldown_then_without_it(tmp_path: Path) -> None:
    runner = LockingRunner()
    directory = tmp_path / "swactory"
    assert create.main(Request(directory, kind="django"), runner, RELEASE, NOW) == 0
    locks = [args for args in runner.steps if args[:2] == ["uv", "lock"]]
    assert locks == [
        ["uv", "lock", "--upgrade-package", "repoutils==1.2.3"],
        create.cooldown_lock(LOCK, NOW),
        ["uv", "lock"],
    ]
    assert runner.steps.index(locks[-1]) < runner.steps.index(["just", "requirements-fix"])
    pyproject = tomllib.loads((directory / "pyproject.toml").read_text(encoding="utf-8"))
    assert pyproject["project"]["scripts"] == {"swactory": "swactory.cli:main"}
    assert pyproject["tool"]["repoutils"]["features"] == ["screenshots", "djlint"]
    assert (directory / "src" / "swactory" / "core" / "apps.py").is_file()
    assert (directory / "manage.py").is_file()


def test_other_projects_lock_once(tmp_path: Path) -> None:
    runner = Runner()
    assert create.main(Request(tmp_path / "lib"), runner, RELEASE, NOW) == 0
    assert [args for args in runner.steps if args[:2] == ["uv", "lock"]] == [
        ["uv", "lock", "--upgrade-package", "repoutils==1.2.3"]
    ]


def test_command_line_django(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    requests: list[Request] = []

    def main(request: Request) -> int:
        requests.append(request)
        return 0

    monkeypatch.setattr(create, "main", main)
    assert cli.main(["create", "--kind", "django", str(tmp_path / "p")]) == 0
    assert cli.main(["create", "--kind", "django", "--pypi-publication", str(tmp_path / "q")]) == 0
    assert requests == [
        Request(tmp_path / "p", "django"),
        Request(tmp_path / "q", "django", frozenset({"pypi-publication"})),
    ]


def test_django_is_no_option(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit):
        cli.main(["create", "--django", str(tmp_path / "p")])
    assert "unrecognized arguments: --django" in capsys.readouterr().err
    assert not (tmp_path / "p").exists()


def test_the_kind_defaults_to_library_whatever_the_features(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    requests: list[Request] = []

    def main(request: Request) -> int:
        requests.append(request)
        return 0

    monkeypatch.setattr(create, "main", main)
    assert cli.main(["create", "--screenshots", "--djlint", str(tmp_path / "p")]) == 0
    assert requests == [Request(tmp_path / "p", "library", frozenset({"screenshots", "djlint"}))]
