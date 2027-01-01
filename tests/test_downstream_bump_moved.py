"""Tests for `repoutils downstream bump --pr --lock-commit`, when the
downstream has moved on from the commit that the lock files are from."""

from pathlib import Path

import pytest

from repoutils import downstream_bump
from repoutils.commands import downstream
from tests.downstream_support import (
    BRANCH,
    BUMP_COMMIT,
    DOWNSTREAM,
    PR_ARGS,
    Fakes,
    git,
    lock_text,
    make_upstream,
    pull,
    remote_branches,
    with_actions,
)


@pytest.fixture
def upstream(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """The upstream's checkout, from ``make_upstream``, with a lock file for
    0.4.0 in new.lock, and the downstream's main pushed to its origin."""
    root = make_upstream(tmp_path, monkeypatch)
    (root / "new.lock").write_text(lock_text("0.4.0"))
    git(root / "down", "push", "--quiet", "origin", "main")
    return root


def move_on(down: Path, name: str = "other.txt") -> tuple[str, str]:
    """Commit a file to main and push it, returning the commits before and after."""
    before = git(down, "rev-parse", "HEAD")
    (down / name).write_text("x\n")
    git(down, "add", name)
    git(down, "commit", "--quiet", "--message", "more")
    git(down, "push", "--quiet", "origin", "main")
    return before, git(down, "rev-parse", "HEAD")


def args(lock_commit: str) -> list[str]:
    return [*PR_ARGS, "--lock-file", "new.lock", "--lock-commit", lock_commit]


def test_opens_the_pr_from_the_lock_commit(
    upstream: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    down = upstream / "down"
    before, after = move_on(down)
    fakes = Fakes(monkeypatch)
    assert downstream.run(args(before)) == 0
    out = capsys.readouterr().out
    assert f"main has moved on from {before}, which the lock files are from, so the pull request starts from it" in out
    assert out.endswith("Opened https://github.com/d/down/pull/5\n")
    assert fakes.locked == []
    assert git(down, "rev-parse", f"origin/{BRANCH}^") == before
    assert git(down, "show", f"origin/{BRANCH}:uv.lock") + "\n" == lock_text("0.4.0")
    body = fakes.created[0]["body"]
    assert (
        f"This pull request starts from {before}, as `main` moved on while the bump ran, so it's behind `main`. "
        "Running the bump again rebuilds it from `main`, unless someone has pushed to it.\n\n"
    ) in body
    assert fakes.created[0]["base"] == "main"
    assert git(down, "branch", "--show-current") == "main"
    # main goes back to where it was.
    assert git(down, "rev-parse", "HEAD") == after
    assert not git(down, "status", "--porcelain")


def test_fetches_the_lock_commit_into_a_shallow_checkout(
    upstream: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    before, _ = move_on(upstream / "down")
    shallow = upstream / "shallow"
    git(
        upstream,
        "clone",
        "--quiet",
        "--depth=1",
        "--branch=main",
        f"file://{tmp_path / 'down-origin.git'}",
        str(shallow),
    )
    fakes = Fakes(monkeypatch)
    command = args(before)
    command[command.index("down")] = "shallow"
    assert downstream.run(command) == 0
    assert capsys.readouterr().out.endswith("Opened https://github.com/d/down/pull/5\n")
    # A shallow clone tracks only main.
    assert git(tmp_path / "down-origin.git", "rev-parse", f"{BRANCH}^") == before
    assert len(fakes.created) == 1


def test_does_nothing_if_the_downstream_already_has_the_bump(
    upstream: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    down = upstream / "down"
    before = git(down, "rev-parse", "HEAD")
    # Someone merged the bump's pull request.
    (down / "pyproject.toml").write_text(DOWNSTREAM.replace("0.3.0", "0.4.0"))
    git(down, "commit", "--quiet", "--all", "--message", "bump")
    fakes = Fakes(monkeypatch)
    assert downstream.run(args(before)) == 0
    assert "already pins pkg 0.4.0, so there's nothing to bump" in capsys.readouterr().out
    assert fakes.changes == []
    assert fakes.checked == []


def test_does_nothing_if_the_pr_is_open(
    upstream: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    down = upstream / "down"
    before, _ = move_on(down)
    fakes = Fakes(monkeypatch, [pull(4, BRANCH)], {4: [BUMP_COMMIT]})
    assert downstream.run(args(before)) == 0
    assert "Pull request https://github.com/d/down/pull/4 already bumps pkg to 0.4.0\n" in capsys.readouterr().out
    assert fakes.changes == []
    assert (down / "pyproject.toml").read_text() == DOWNSTREAM
    assert remote_branches(upstream) == ["refs/heads/main"]


def test_leaves_a_pr_behind_its_base_as_it_is(
    upstream: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    down = upstream / "down"
    before, after = move_on(down)
    fakes = Fakes(monkeypatch, [pull(4, BRANCH, sha=before)], {4: [BUMP_COMMIT]}, behind={before: 1}, base_tip=after)
    assert downstream.run(args(before)) == 0
    assert capsys.readouterr().out.endswith(
        "Pull request https://github.com/d/down/pull/4 already bumps pkg to 0.4.0, and is behind main, but the lock "
        "files are from an earlier commit, so it stays as it is: run the bump again to rebuild it\n"
    )
    assert fakes.changes == []
    assert git(down, "rev-parse", "HEAD") == after


def test_rebuilds_a_pr_behind_its_base_if_the_checkout_has_not_moved_on(
    upstream: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    down = upstream / "down"
    before, after = move_on(down)
    git(down, "push", "--quiet", "origin", f"{before}:refs/heads/{BRANCH}")
    Fakes(monkeypatch, [pull(4, BRANCH, sha=before)], {4: [BUMP_COMMIT]}, behind={before: 1}, base_tip=after)
    assert downstream.run(args(after)) == 0
    assert capsys.readouterr().out.endswith("Rebuilt https://github.com/d/down/pull/4\n")
    assert git(down, "rev-parse", f"origin/{BRANCH}^") == after


def test_fails_if_the_base_no_longer_contains_the_lock_commit(
    upstream: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    down = upstream / "down"
    before, _ = move_on(down)
    fakes = Fakes(monkeypatch, behind={"main": 1})
    assert downstream.run(args(before)) == 1
    assert capsys.readouterr().err == (
        f"main on GitHub doesn't contain {before}, which the lock files are from, so run the bump again\n"
    )
    assert fakes.created == []
    assert remote_branches(upstream) == ["refs/heads/main"]


def test_refuses_a_lock_commit_that_is_not_a_full_hash(
    upstream: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    fakes = Fakes(monkeypatch)
    assert downstream.run(args("HEAD")) == 1
    assert capsys.readouterr().err == "The lock commit 'HEAD' isn't a full commit hash\n"
    assert fakes.checked == []


def test_lock_commit_needs_pr(upstream: Path, capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as raised:
        downstream.run(["bump", "--version", "0.4.0", "--directory", "down", "--lock-commit", "a" * 40])
    assert raised.value.code == 2
    assert "bump --lock-commit needs --pr" in capsys.readouterr().err


def test_bump_refuses_a_lock_commit_without_pr(upstream: Path) -> None:
    with pytest.raises(RuntimeError, match="A lock commit needs --pr"):
        downstream_bump.bump(Path("down"), "pkg", "0.4.0", "u/up", lock_commit="a" * 40)


def test_does_nothing_if_the_lock_commit_already_has_the_bump(
    upstream: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    down = upstream / "down"
    (down / "pyproject.toml").write_text(DOWNSTREAM.replace("0.3.0", "0.4.0"))
    git(down, "commit", "--quiet", "--all", "--message", "bump")
    bumped = git(down, "rev-parse", "HEAD")
    # Someone reverted the bump after the bump job ran.
    git(down, "revert", "--no-edit", "--quiet", "HEAD")
    git(down, "push", "--quiet", "origin", "main")
    fakes = Fakes(monkeypatch)
    assert downstream.run(args(bumped)) == 0
    assert capsys.readouterr().out.endswith("already pins pkg 0.4.0, so there's nothing to bump\n")
    assert fakes.created == []
    assert remote_branches(upstream) == ["refs/heads/main"]


@pytest.mark.parametrize("removed", ["uv.lock", ".github/workflows/actions.lock"])
def test_refuses_to_lock_a_lock_commit_that_has_a_lock_file_without_one_given(
    upstream: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], removed: str
) -> None:
    down = with_actions(upstream / "down")
    git(down, "push", "--quiet", "origin", "main")
    before = git(down, "rev-parse", "HEAD")
    # The tip has no such file, so the push job's own check passed.
    git(down, "rm", "--quiet", removed)
    git(down, "commit", "--quiet", "--message", "drop")
    git(down, "push", "--quiet", "origin", "main")
    fakes = Fakes(monkeypatch)
    (upstream / "new.actions.lock").write_text(
        (down / ".github/workflows/actions.lock").read_text() if removed == "uv.lock" else ""
    )
    command = [*PR_ARGS, "--lock-commit", before]
    if removed == ".github/workflows/actions.lock":
        command += ["--lock-file", "new.lock"]
    else:
        command += ["--actions-lock-file", "new.actions.lock"]
    assert downstream.run(command) == 1
    assert capsys.readouterr().err == (f"{before} has {removed}, but no lock file for it was given, so it stops here\n")
    assert fakes.locked == []
    assert fakes.actions_locked == []
    assert fakes.created == []


def test_refuses_to_lock_the_tip_without_a_lock_file_if_it_has_not_moved_on(
    upstream: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    head = git(upstream / "down", "rev-parse", "HEAD")
    fakes = Fakes(monkeypatch)
    assert downstream.run([*PR_ARGS, "--lock-commit", head]) == 1
    assert capsys.readouterr().err == f"{head} has uv.lock, but no lock file for it was given, so it stops here\n"
    assert fakes.locked == []
    assert fakes.created == []
    assert remote_branches(upstream) == ["refs/heads/main"]


def test_puts_the_branch_back_if_the_bump_fails_after_moving_it(
    upstream: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    down = upstream / "down"
    before, after = move_on(down)
    fakes = Fakes(monkeypatch)
    command = [*PR_ARGS, "--lock-commit", before]
    assert downstream.run(command) == 1
    assert "has uv.lock, but no lock file for it was given" in capsys.readouterr().err
    assert fakes.created == []
    assert git(down, "rev-parse", "HEAD") == after
    assert not git(down, "status", "--porcelain")
