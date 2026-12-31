"""Tests for repoutils.agent_changes."""

import os
import subprocess
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest

from repoutils import agent_changes
from repoutils.agent_changes import Change
from repoutils.checkout import git_env


def _git(root: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=root, env=git_env(), check=True, capture_output=True, text=True
    ).stdout.strip()


@pytest.fixture
def clone(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A checkout of one commit, with a bare repository as its origin."""
    for name in ("GIT_AUTHOR", "GIT_COMMITTER"):
        monkeypatch.setenv(f"{name}_NAME", "a")
        monkeypatch.setenv(f"{name}_EMAIL", "a@b")
    origin = tmp_path / "origin.git"
    checkout = tmp_path / "repo"
    _git(tmp_path, "init", "--quiet", "--bare", str(origin))
    checkout.mkdir()
    _git(checkout, "init", "--quiet", "--initial-branch=main")
    _git(checkout, "remote", "add", "origin", str(origin))
    (checkout / "keep.txt").write_text("keep\n")
    (checkout / "drop.txt").write_text("drop\n")
    (checkout / "sub").mkdir()
    (checkout / "sub" / "edit.txt").write_text("one\n")
    _git(checkout, "add", "--all")
    _git(checkout, "commit", "--quiet", "--message", "start")
    _git(checkout, "push", "--quiet", "origin", "main")
    return checkout


def _plant(script_dir: Path, marker: Path) -> Path:
    """An executable that creates marker, so a test can tell whether Git ran it."""
    script = script_dir / "planted"
    script.write_text(f"#!/bin/sh\ntouch '{marker}'\n")
    script.chmod(0o755)
    return script


def test_export_worktree_copies_history_independently(clone: Path, tmp_path: Path) -> None:
    (clone / "link").symlink_to("keep.txt")
    _git(clone, "add", "link")
    _git(clone, "commit", "-m", "second")
    work = tmp_path / "work"
    agent_changes.export_worktree(clone, work)
    head = _git(clone, "rev-parse", "HEAD")
    objects = Path(".git/objects")
    for path in (clone / objects).rglob("*"):
        if path.is_file():
            assert not path.samefile(work / path.relative_to(clone))
    assert _git(work, "rev-parse", "HEAD") == head
    assert _git(work, "branch", "--show-current") == "main"
    assert _git(work, "status", "--porcelain") == ""
    assert "link" in _git(work, "ls-files").splitlines()
    assert _git(work, "log", "--format=%s") == "second\nstart"
    assert _git(work, "show", "HEAD~1:keep.txt") == "keep"
    assert "keep" in _git(work, "blame", "keep.txt")
    (work / "keep.txt").write_text("changed\n")
    assert "+changed" in _git(work, "diff")
    _git(work, "config", "test.agent", "yes")
    _git(work, "commit", "-am", "agent")
    assert _git(clone, "rev-parse", "HEAD") == head
    assert _git(clone, "status", "--porcelain") == ""
    assert "test.agent" not in _git(clone, "config", "--local", "--list")
    agent_changes.remove_git_entries(work)
    assert agent_changes.stage(clone / ".git", work) == [Change("keep.txt", 1, 1)]
    assert (work / "link").is_symlink()


def test_remove_git_entries(tmp_path: Path) -> None:
    work = tmp_path / "work"
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "file").write_text("kept\n")
    (work / ".git" / "hooks").mkdir(parents=True)
    (work / ".git" / "hooks" / "pre-commit").write_text("x")
    (work / "a" / ".GIT").mkdir(parents=True)
    (work / "b").mkdir()
    (work / "b" / ".git").write_text("gitdir: /elsewhere\n")
    (work / "c").mkdir()
    (work / "c" / ".Git").symlink_to(outside, target_is_directory=True)
    (work / "c" / "file.git").write_text("kept\n")

    removed = agent_changes.remove_git_entries(work)

    assert sorted(removed) == [".git", "a/.GIT", "b/.git", "c/.Git"]
    assert sorted(path.relative_to(work).as_posix() for path in work.rglob("*")) == ["a", "b", "c", "c/file.git"]
    # The link went, not what it pointed to.
    assert (outside / "file").read_text() == "kept\n"


@pytest.mark.parametrize("directory", [True, False])
def test_cleanup_keeps_the_enumerated_parent(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, directory: bool) -> None:
    work = tmp_path / "work"
    parent = work / "nested"
    outside = tmp_path / "outside"
    for folder in (parent, outside):
        folder.mkdir(parents=True)
        entry = folder / ".git"
        if directory:
            entry.mkdir()
        else:
            entry.write_text("metadata")

    walk = os.fwalk

    def swap(
        root: Path, *, onerror: Callable[[OSError], None], follow_symlinks: bool
    ) -> Iterator[tuple[str, list[str], list[str], int]]:
        for row in walk(root, onerror=onerror, follow_symlinks=follow_symlinks):
            if Path(row[0]) == parent:
                parent.rename(work / "moved")
                parent.symlink_to(outside, target_is_directory=True)
            yield row

    monkeypatch.setattr(os, "fwalk", swap)
    assert agent_changes.remove_git_entries(work) == ["nested/.git"]
    assert (outside / ".git").exists()
    assert not (work / "moved" / ".git").exists()


def test_cleanup_reports_disappearing_subdirectory(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    nested = tmp_path / "nested"
    nested.mkdir()
    walk = os.fwalk

    def disappear(
        root: Path, *, onerror: Callable[[OSError], None], follow_symlinks: bool
    ) -> Iterator[tuple[str, list[str], list[str], int]]:
        for row in walk(root, onerror=onerror, follow_symlinks=follow_symlinks):
            yield row
            nested.rmdir()

    monkeypatch.setattr(os, "fwalk", disappear)
    with pytest.raises(FileNotFoundError):
        agent_changes.remove_git_entries(tmp_path)


def test_stage_commit_and_push_never_run_what_the_agent_planted(clone: Path, tmp_path: Path) -> None:
    work = tmp_path / "work"
    agent_changes.export_worktree(clone, work)
    marker = tmp_path / "ran"
    script = _plant(tmp_path, marker)
    # The host's own Git directory, set up as if the host's configuration ran a program.
    _git(clone, "config", "core.fsmonitor", str(script))
    (clone / ".git" / "hooks" / "pre-commit").symlink_to(script)
    (clone / ".git" / "hooks" / "pre-push").symlink_to(script)
    # What the agent writes: changes, and a .git that would run its script.
    (work / "drop.txt").unlink()
    (work / "sub" / "edit.txt").write_text("two\n")
    (work / "new.bin").write_bytes(b"\0\1\2")
    planted = work / ".git" / "hooks"
    (planted / "pre-commit").symlink_to(script)
    (work / ".git" / "config").write_text(f"[core]\n\tfsmonitor = {script}\n\thooksPath = {planted}\n")
    (work / "sub" / ".git").write_text(f"gitdir: {clone / '.git'}\n")

    assert agent_changes.remove_git_entries(work) == [".git", "sub/.git"]
    changes = agent_changes.stage(clone / ".git", work)
    assert sorted(changes, key=lambda change: change.path) == [
        Change("drop.txt", 0, 1),
        Change("new.bin", None, None),
        Change("sub/edit.txt", 1, 1),
    ]
    assert b"+two" in agent_changes.diff(clone / ".git", work)
    agent_changes.commit_and_push(clone / ".git", work, branch="repoutils/issue-1", message="Title\n\nCloses #1.")

    assert not marker.exists()
    origin = tmp_path / "origin.git"
    assert _git(origin, "log", "-1", "--format=%s", "repoutils/issue-1") == "Title"
    assert _git(origin, "ls-tree", "-r", "--name-only", "repoutils/issue-1").split() == [
        "keep.txt",
        "new.bin",
        "sub/edit.txt",
    ]


def test_stage_ignores_an_agent_git_directory_left_in_place(clone: Path, tmp_path: Path) -> None:
    work = tmp_path / "work"
    agent_changes.export_worktree(clone, work)
    marker = tmp_path / "ran"
    script = _plant(tmp_path, marker)
    (work / ".git" / "config").write_text(f"[core]\n\tfsmonitor = {script}\n")
    assert agent_changes.stage(clone / ".git", work) == []
    assert not marker.exists()


def test_git_failure_is_a_runtime_error(clone: Path, tmp_path: Path) -> None:
    with pytest.raises(RuntimeError, match="Command failed: git"):
        agent_changes.git(clone / ".git", clone, "no-such-command")


@pytest.mark.parametrize(
    ("changes", "error"),
    [
        ([Change(f"f{n}", 1, 0) for n in range(4)], "touches 4 files, more than --max-files 3"),
        ([Change("a", 6, 4), Change("b", None, None)], None),
        ([Change("a", 6, 5)], "adds and deletes 11 lines, more than --max-lines 10"),
    ],
)
def test_check(changes: list[Change], error: str | None) -> None:
    if error is None:
        agent_changes.check(changes, max_files=3, max_lines=10)
    else:
        with pytest.raises(RuntimeError, match=error):
            agent_changes.check(changes, max_files=3, max_lines=10)


def test_stage_and_diff_take_bytes_that_are_not_utf8(clone: Path, tmp_path: Path) -> None:
    work = tmp_path / "work"
    agent_changes.export_worktree(clone, work)
    (work / "latin1.txt").write_bytes(b"caf\xe9\n")
    assert agent_changes.stage(clone / ".git", work) == [Change("latin1.txt", 1, 0)]
    assert b"+caf\xe9\n" in agent_changes.diff(clone / ".git", work)


def test_stage_and_diff_keep_carriage_returns(clone: Path, tmp_path: Path) -> None:
    work = tmp_path / "work"
    agent_changes.export_worktree(clone, work)
    (work / "crlf.txt").write_bytes(b"hello\r\n")
    (work / "carriage\rreturn.txt").write_bytes(b"x\n")
    assert sorted(agent_changes.stage(clone / ".git", work), key=lambda change: change.path) == [
        Change("carriage\rreturn.txt", 1, 0),
        Change("crlf.txt", 1, 0),
    ]
    assert b"+hello\r\n" in agent_changes.diff(clone / ".git", work)


def test_git_missing_is_a_runtime_error(clone: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PATH", "")
    with pytest.raises(RuntimeError, match="Required executable not found: git"):
        agent_changes.git(clone / ".git", clone, "status")
