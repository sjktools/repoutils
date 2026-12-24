import subprocess
from pathlib import Path

import pytest

from repoutils import autofix_bundle
from repoutils.autofix_bundle import BundleError, bundle
from repoutils.checkout import git_env
from repoutils.commands import autofix


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(repo), *args], env=git_env(), capture_output=True, text=True, check=True
    ).stdout.strip()


@pytest.fixture
def repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "config", "user.name", "Test")
    _git(repo, "config", "user.email", "test@example.com")
    (repo / "a.txt").write_text("a\n", encoding="utf-8")
    (repo / "b.txt").write_text("b\n", encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-q", "-m", "start")
    monkeypatch.chdir(repo)
    return repo


def _subjects(repo: Path, start: str) -> list[str]:
    return _git(repo, "log", "--format=%s", f"{start}..HEAD").splitlines()


def test_commits_every_changed_tracked_file_and_bundles_it(repo: Path, tmp_path: Path) -> None:
    start = _git(repo, "rev-parse", "HEAD")
    (repo / "a.txt").write_text("fixed\n", encoding="utf-8")
    (repo / "untracked.txt").write_text("new\n", encoding="utf-8")
    output = tmp_path / "out" / "fixes.bundle"
    head = bundle(output, start, "chore: apply automated fixes")
    assert head == _git(repo, "rev-parse", "HEAD")
    assert _subjects(repo, start) == ["chore: apply automated fixes"]
    assert _git(repo, "show", "--name-only", "--format=", "HEAD") == "a.txt"
    _git(repo, "bundle", "verify", "--quiet", str(output))
    assert _git(repo, "bundle", "list-heads", str(output)).split()[0] == head


def test_stages_only_the_given_paths(repo: Path, tmp_path: Path) -> None:
    start = _git(repo, "rev-parse", "HEAD")
    (repo / "a.txt").write_text("fixed\n", encoding="utf-8")
    (repo / "b.txt").write_text("fixed\n", encoding="utf-8")
    assert bundle(tmp_path / "fixes.bundle", start, "relock", ["b.txt"]) is not None
    assert _git(repo, "show", "--name-only", "--format=", "HEAD") == "b.txt"
    assert _git(repo, "status", "--porcelain") == "M a.txt"


def test_bundles_an_earlier_commit_with_nothing_more_to_commit(repo: Path, tmp_path: Path) -> None:
    start = _git(repo, "rev-parse", "HEAD")
    (repo / "a.txt").write_text("merged\n", encoding="utf-8")
    _git(repo, "commit", "-q", "-am", "merge")
    output = tmp_path / "fixes.bundle"
    assert bundle(output, start, "fixes") == _git(repo, "rev-parse", "HEAD")
    assert _subjects(repo, start) == ["merge"]
    assert output.exists()


def test_writes_nothing_when_the_head_is_still_start(repo: Path, tmp_path: Path) -> None:
    output = tmp_path / "fixes.bundle"
    assert bundle(output, "HEAD", "fixes") is None
    assert not output.exists()
    assert _subjects(repo, "HEAD") == []


def test_refuses_a_start_that_is_not_a_commit(repo: Path, tmp_path: Path) -> None:
    with pytest.raises(BundleError, match="isn't a commit"):
        bundle(tmp_path / "fixes.bundle", "no-such-ref", "fixes")


def test_refuses_a_head_that_does_not_descend_from_start(repo: Path, tmp_path: Path) -> None:
    _git(repo, "checkout", "-q", "-b", "other")
    (repo / "a.txt").write_text("other\n", encoding="utf-8")
    _git(repo, "commit", "-q", "-am", "other")
    other = _git(repo, "rev-parse", "HEAD")
    _git(repo, "checkout", "-q", "main")
    with pytest.raises(BundleError, match="doesn't descend"):
        bundle(tmp_path / "fixes.bundle", other, "fixes")


def test_command_prints_the_head_for_github_output(
    repo: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    start = _git(repo, "rev-parse", "HEAD")
    (repo / "a.txt").write_text("fixed\n", encoding="utf-8")
    output = tmp_path / "fixes.bundle"
    code = autofix.main(["bundle", str(output), "--start", start, "--path", "a.txt", "--message", "chore: fix"])
    assert code == 0
    assert capsys.readouterr().out == f"head={_git(repo, 'rev-parse', 'HEAD')}\n"
    assert _subjects(repo, start) == ["chore: fix"]


def test_command_prints_nothing_with_nothing_to_bundle(
    repo: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert autofix.main(["bundle", str(tmp_path / "fixes.bundle"), "--start", "HEAD"]) == 0
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "nothing to bundle" in captured.err


def test_command_fails_on_a_git_error(repo: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert autofix.main(["bundle", str(tmp_path / "fixes.bundle"), "--start", "nope"]) == 1
    assert capsys.readouterr().err.startswith("::error::nope isn't a commit")


def test_module_runs_git_without_repository_variables(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A GIT_DIR from the environment would point Git at another repository.
    monkeypatch.setenv("GIT_DIR", str(tmp_path / "elsewhere"))
    assert autofix_bundle.bundle(tmp_path / "fixes.bundle", "HEAD", "fixes") is None
