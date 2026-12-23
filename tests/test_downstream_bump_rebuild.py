"""Tests for `repoutils downstream bump --pr` rebuilding a stale bump pull request."""

import email.message
import io
import subprocess
import urllib.error
from pathlib import Path
from typing import Any

import pytest

from repoutils import github, pull_request
from repoutils.commands import downstream
from tests.downstream_support import (
    BRANCH,
    BUMP_COMMIT,
    COMMIT,
    DEV,
    DEV_BRANCH,
    DEV_MARKER,
    DOWNSTREAM,
    MARKER,
    MOVED,
    OLD,
    PR_ARGS,
    Fakes,
    commit,
    git,
    make_upstream,
    pull,
    push_old,
    remote_branches,
    with_actions,
)


@pytest.fixture
def upstream(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """The upstream's checkout, from ``make_upstream``."""
    return make_upstream(tmp_path, monkeypatch)


def test_bump_pr_rebuilds_an_untouched_stale_pr(
    upstream: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    down = upstream / "down"
    # The PR branch was pushed from an earlier base, before main added a workflow.
    git(down, "push", "--quiet", "origin", f"main:refs/heads/{BRANCH}")
    old_head = git(down, "rev-parse", "main")
    with_actions(down)
    new_base = git(down, "rev-parse", "main")
    old_pr_sha = push_old(upstream)
    update_merge = commit(f"Merge branch 'main' into {BRANCH}", parents=2, committer="web-flow", git_committer="GitHub")
    fakes = Fakes(
        monkeypatch,
        [
            pull(4, BRANCH, sha=old_head),
            pull(3, OLD, sha=old_pr_sha),
            pull(2, "downstream/pkg-0.3.4"),
        ],
        {
            4: [BUMP_COMMIT, update_merge],
            3: [BUMP_COMMIT],
            2: [commit("Fix")],
        },
        behind={old_head: 1},
        base_tip=new_base,
    )
    assert downstream.run(PR_ARGS) == 0
    out = capsys.readouterr().out
    assert "Rebuilt https://github.com/d/down/pull/4\n" in out
    assert "Closed https://github.com/d/down/pull/3" in out
    assert "Left https://github.com/d/down/pull/2 open" in out
    assert fakes.created == []
    assert [(method, path) for method, path, _ in fakes.changes] == [
        ("PATCH", "/pulls/4"),
        ("POST", "/issues/3/comments"),
        ("PATCH", "/pulls/3"),
        ("POST", "/issues/2/comments"),
    ]
    body = fakes.changes[0][2]["body"]
    assert "- `.github/workflows/ci.yml`: `u/up/.github/actions/a@v0.3.0` to `@v0.4.0`\n" in body
    assert "#2 bumps pkg to 0.3.4, and stays open" in body
    assert git(down, "rev-parse", f"origin/{BRANCH}^") == new_base
    assert git(down, "show", f"origin/{BRANCH}:.github/workflows/ci.yml") + "\n" == MOVED
    assert git(down, "branch", "--show-current") == "main"
    assert not git(down, "status", "--porcelain")
    assert remote_branches(upstream) == [f"refs/heads/{BRANCH}"]


def test_bump_pr_rebuilds_a_stale_test_pr(
    upstream: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    down = upstream / "down"
    git(down, "push", "--quiet", "origin", f"main:refs/heads/{DEV_BRANCH}")
    old_head = git(down, "rev-parse", "main")
    with_actions(down)
    new_base = git(down, "rev-parse", "main")
    fakes = Fakes(
        monkeypatch,
        [pull(4, DEV_BRANCH, body=DEV_MARKER, sha=old_head)],
        {4: [commit(f"Bump pkg to {DEV}\n\nBumps pkg.\n\n{downstream.TRAILER}")]},
        behind={old_head: 1},
        base_tip=new_base,
    )
    args = ["bump", "--version", DEV, "--commit", COMMIT, "--directory", "down", "--pr", "--repo", "d/down"]
    assert downstream.run(args) == 0
    assert capsys.readouterr().out.endswith("Rebuilt https://github.com/d/down/pull/4\n")
    assert fakes.created == []
    assert [(method, path) for method, path, _ in fakes.changes] == [("PATCH", "/pulls/4")]
    body = fakes.changes[0][2]["body"]
    assert body.startswith(f"{DEV_MARKER}\n**This is a test")
    assert f"- `.github/workflows/ci.yml`: `u/up/.github/actions/a@v0.3.0` to `@{COMMIT}`\n" in body
    assert git(down, "rev-parse", f"origin/{DEV_BRANCH}^") == new_base
    assert git(down, "branch", "--show-current") == "main"
    assert not git(down, "status", "--porcelain")


def test_bump_pr_rebuild_fails_if_branch_moved_on(
    upstream: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    down = upstream / "down"
    git(down, "push", "--quiet", "origin", f"main:refs/heads/{BRANCH}")
    real_head = git(down, "rev-parse", "main")
    # Listed at a different SHA than origin/BRANCH is now at.
    fakes = Fakes(
        monkeypatch,
        [pull(4, BRANCH, sha="a" * 40)],
        {4: [BUMP_COMMIT]},
        behind={"a" * 40: 1},
        base_tip=real_head,
    )
    assert downstream.run(PR_ARGS) == 1
    assert (
        f"Rebuilding {BRANCH} failed, so https://github.com/d/down/pull/4 wasn't updated:\n" in capsys.readouterr().err
    )
    # The body was updated before the push, and put back when it failed.
    assert [(method, path) for method, path, _ in fakes.changes] == [("PATCH", "/pulls/4"), ("PATCH", "/pulls/4")]
    assert fakes.changes[0][2]["body"] != MARKER
    assert fakes.changes[1][2] == {"body": MARKER}
    assert git(down, "rev-parse", f"origin/{BRANCH}") == real_head
    # Not left behind here, so a rerun can rebuild it.
    assert not git(down, "branch", "--list", BRANCH)
    assert git(down, "branch", "--show-current") == "main"
    assert not git(down, "status", "--porcelain")


# Behind and untouched, so it would be rebuilt; behind with other commits; a rerun's; or one that lost its marker.
@pytest.mark.parametrize(
    ("commits", "behind", "body"),
    [
        ([BUMP_COMMIT], True, MARKER),
        ([commit("Fix")], True, MARKER),
        ([BUMP_COMMIT], False, MARKER),
        ([BUMP_COMMIT], False, "Edited."),
    ],
)
def test_bump_pr_leaves_a_pr_onto_another_base(
    upstream: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    commits: list[dict[str, object]],
    behind: bool,
    body: str,
) -> None:
    sha = push_old(upstream)
    # An earlier one that it would otherwise supersede.
    fakes = Fakes(
        monkeypatch,
        [pull(3, OLD, sha=sha), pull(4, BRANCH, base="other", body=body)],
        {3: [BUMP_COMMIT], 4: commits},
        behind={"a" * 40: 1} if behind else {},
    )
    assert downstream.run(PR_ARGS) == 1
    assert capsys.readouterr().err == (
        "Pull request https://github.com/d/down/pull/4 targets other, not main, so it's left as it is\n"
    )
    assert fakes.changes == []
    assert f"refs/heads/{OLD}" in remote_branches(upstream)
    assert (upstream / "down/pyproject.toml").read_text() == DOWNSTREAM


def test_bump_pr_refuses_to_rebuild_from_a_checkout_behind_its_base(
    upstream: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    down = upstream / "down"
    head = git(down, "rev-parse", "HEAD")
    fakes = Fakes(monkeypatch, [pull(4, BRANCH)], {4: [BUMP_COMMIT]}, behind={"a" * 40: 1}, base_tip="c" * 40)
    assert downstream.run(PR_ARGS) == 1
    assert capsys.readouterr().err == (
        f"The checkout is at {head}, but main is at {'c' * 40} on GitHub, "
        "so pull main and run again to rebuild https://github.com/d/down/pull/4\n"
    )
    assert fakes.changes == []
    assert (down / "pyproject.toml").read_text() == DOWNSTREAM


def test_bump_pr_keeps_the_rebuilt_body_if_only_switching_back_fails(
    upstream: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    down = upstream / "down"
    git(down, "push", "--quiet", "origin", f"main:refs/heads/{BRANCH}")
    old_head = git(down, "rev-parse", "main")
    with_actions(down)
    fakes = Fakes(
        monkeypatch,
        [pull(4, BRANCH, sha=old_head)],
        {4: [BUMP_COMMIT]},
        behind={old_head: 1},
        base_tip=git(down, "rev-parse", "main"),
    )
    real_git = pull_request.git

    def failing_switch_back(root: Path, *args: str) -> str:
        if args == ("switch", "main"):
            raise subprocess.CalledProcessError(1, ["git", *args], stderr="no")
        return real_git(root, *args)

    monkeypatch.setattr(pull_request, "git", failing_switch_back)
    assert downstream.run(PR_ARGS) == 1
    assert f"Rebuilding {BRANCH} failed" in capsys.readouterr().err
    # Pushed, so the new body stays.
    assert [(method, path) for method, path, _ in fakes.changes] == [("PATCH", "/pulls/4")]
    assert git(down, "rev-parse", f"origin/{BRANCH}") != old_head


def test_bump_pr_refuses_to_rebuild_over_a_local_branch_with_other_commits(
    upstream: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    down = upstream / "down"
    git(down, "branch", BRANCH)
    here = git(down, "rev-parse", BRANCH)
    fakes = Fakes(monkeypatch, [pull(4, BRANCH)], {4: [BUMP_COMMIT]}, behind={"a" * 40: 1}, base_tip=here)
    assert downstream.run(PR_ARGS) == 1
    assert capsys.readouterr().err == (
        f"Branch {BRANCH} is at {here} here, not at {'a' * 40} as on GitHub, "
        "so delete it here or push it, and run again to rebuild https://github.com/d/down/pull/4\n"
    )
    assert fakes.changes == []
    assert git(down, "rev-parse", BRANCH) == here


def test_bump_pr_keeps_a_body_edited_while_a_failed_rebuild_ran(
    upstream: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    down = upstream / "down"
    git(down, "push", "--quiet", "origin", f"main:refs/heads/{BRANCH}")
    # Listed at a different SHA than origin/BRANCH is now at, so the push fails.
    fakes = Fakes(
        monkeypatch,
        [pull(4, BRANCH)],
        {4: [BUMP_COMMIT]},
        behind={"a" * 40: 1},
        base_tip=git(down, "rev-parse", "main"),
    )
    request = fakes.request

    def editing(method: str, url: str, token: str, *, json_body: object = None) -> Any:
        result = request(method, url, token, json_body=json_body)
        if method == "PATCH":
            fakes.bodies[4] = "Edited"
        return result

    monkeypatch.setattr(github, "request", editing)
    assert downstream.run(PR_ARGS) == 1
    assert f"Rebuilding {BRANCH} failed" in capsys.readouterr().err
    assert [(method, path) for method, path, _ in fakes.changes] == [("PATCH", "/pulls/4")]
    assert fakes.bodies[4] == "Edited"


def test_bump_pr_rebuild_leaves_the_checkout_clean_if_the_body_update_fails(
    upstream: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    down = upstream / "down"
    git(down, "push", "--quiet", "origin", f"main:refs/heads/{BRANCH}")
    old_head = git(down, "rev-parse", "main")
    with_actions(down)
    fakes = Fakes(
        monkeypatch,
        [pull(4, BRANCH, sha=old_head)],
        {4: [BUMP_COMMIT]},
        behind={old_head: 1},
        base_tip=git(down, "rev-parse", "main"),
    )
    request = fakes.request

    def failing(method: str, url: str, token: str, *, json_body: object = None) -> Any:
        if method == "PATCH":
            raise urllib.error.HTTPError(url, 500, "no", email.message.Message(), io.BytesIO(b"no"))
        return request(method, url, token, json_body=json_body)

    monkeypatch.setattr(github, "request", failing)
    assert downstream.run(PR_ARGS) == 1
    assert "HTTP 500" in capsys.readouterr().err
    assert git(down, "rev-parse", f"origin/{BRANCH}") == old_head
    assert not git(down, "branch", "--list", BRANCH)
    assert git(down, "branch", "--show-current") == "main"
    assert not git(down, "status", "--porcelain")
    assert (down / "pyproject.toml").read_text() == DOWNSTREAM


def test_bump_pr_puts_back_a_body_edited_before_the_rebuild_updated_it(
    upstream: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    down = upstream / "down"
    git(down, "push", "--quiet", "origin", f"main:refs/heads/{BRANCH}")
    # Listed at a different SHA than origin/BRANCH is now at, so the push fails.
    fakes = Fakes(
        monkeypatch,
        [pull(4, BRANCH)],
        {4: [BUMP_COMMIT]},
        behind={"a" * 40: 1},
        base_tip=git(down, "rev-parse", "main"),
    )
    real_git = pull_request.git

    def editing_git(root: Path, *args: str) -> str:
        if args[0] == "commit":
            fakes.bodies[4] = "Edited"
        return real_git(root, *args)

    monkeypatch.setattr(pull_request, "git", editing_git)
    assert downstream.run(PR_ARGS) == 1
    assert f"Rebuilding {BRANCH} failed" in capsys.readouterr().err
    assert [(method, path) for method, path, _ in fakes.changes] == [("PATCH", "/pulls/4"), ("PATCH", "/pulls/4")]
    assert fakes.bodies[4] == "Edited"


def test_bump_pr_leaves_the_body_alone_if_the_rebuild_fails_before_updating_it(
    upstream: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    down = upstream / "down"
    fakes = Fakes(
        monkeypatch,
        [pull(4, BRANCH)],
        {4: [BUMP_COMMIT]},
        behind={"a" * 40: 1},
        base_tip=git(down, "rev-parse", "main"),
    )
    real_git = pull_request.git

    def failing_commit(root: Path, *args: str) -> str:
        if args[0] == "commit":
            raise subprocess.CalledProcessError(1, ["git", *args], stderr="no")
        return real_git(root, *args)

    monkeypatch.setattr(pull_request, "git", failing_commit)
    assert downstream.run(PR_ARGS) == 1
    assert f"Rebuilding {BRANCH} failed" in capsys.readouterr().err
    assert fakes.changes == []
    # The bump's changes are gone, so a rerun in this checkout bumps again.
    assert git(down, "branch", "--show-current") == "main"
    assert not git(down, "status", "--porcelain")
    assert (down / "pyproject.toml").read_text() == DOWNSTREAM
    assert not git(down, "branch", "--list", BRANCH)


def test_bump_pr_puts_the_body_back_if_both_push_and_switching_back_fail(
    upstream: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    down = upstream / "down"
    git(down, "push", "--quiet", "origin", f"main:refs/heads/{BRANCH}")
    # Listed at a different SHA than origin/BRANCH is now at, so the push fails.
    fakes = Fakes(
        monkeypatch,
        [pull(4, BRANCH)],
        {4: [BUMP_COMMIT]},
        behind={"a" * 40: 1},
        base_tip=git(down, "rev-parse", "main"),
    )
    real_git = pull_request.git

    def failing_switch_back(root: Path, *args: str) -> str:
        if args == ("switch", "main"):
            raise subprocess.CalledProcessError(1, ["git", *args], stderr="no")
        return real_git(root, *args)

    monkeypatch.setattr(pull_request, "git", failing_switch_back)
    assert downstream.run(PR_ARGS) == 1
    assert f"Rebuilding {BRANCH} failed" in capsys.readouterr().err
    assert [(method, path) for method, path, _ in fakes.changes] == [("PATCH", "/pulls/4"), ("PATCH", "/pulls/4")]
    assert fakes.bodies[4] == MARKER
    # Still checked out, so the branch stays as it is.
    assert git(down, "branch", "--show-current") == BRANCH
    assert git(down, "rev-parse", "HEAD") == git(down, "rev-parse", BRANCH)


def test_bump_pr_puts_a_local_branch_back_if_the_rebuild_push_fails(
    upstream: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    down = upstream / "down"
    git(down, "push", "--quiet", "origin", f"main:refs/heads/{BRANCH}")
    old_head = git(down, "rev-parse", "main")
    # A branch here from an earlier run, at the pull request's head.
    git(down, "branch", BRANCH)
    with_actions(down)
    Fakes(
        monkeypatch,
        [pull(4, BRANCH, sha=old_head)],
        {4: [BUMP_COMMIT]},
        behind={old_head: 1},
        base_tip=git(down, "rev-parse", "main"),
    )
    real_git = pull_request.git

    def failing_push(root: Path, *args: str) -> str:
        if args[0] == "push":
            raise subprocess.CalledProcessError(1, ["git", *args], stderr="no")
        return real_git(root, *args)

    monkeypatch.setattr(pull_request, "git", failing_push)
    assert downstream.run(PR_ARGS) == 1
    assert f"Rebuilding {BRANCH} failed" in capsys.readouterr().err
    assert git(down, "rev-parse", BRANCH) == old_head
    assert git(down, "branch", "--show-current") == "main"


def test_bump_pr_leaves_a_local_branch_that_moved_while_a_failed_rebuild_ran(
    upstream: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    down = upstream / "down"
    git(down, "push", "--quiet", "origin", f"main:refs/heads/{BRANCH}")
    old_head = git(down, "rev-parse", "main")
    with_actions(down)
    Fakes(
        monkeypatch,
        [pull(4, BRANCH, sha=old_head)],
        {4: [BUMP_COMMIT]},
        behind={old_head: 1},
        base_tip=git(down, "rev-parse", "main"),
    )
    real_git = pull_request.git

    def moving_git(root: Path, *args: str) -> str:
        if args[0] == "push":
            raise subprocess.CalledProcessError(1, ["git", *args], stderr="no")
        result = real_git(root, *args)
        if args == ("switch", "main"):
            # Someone else moves the branch once the rebuild has switched back.
            real_git(root, "branch", "--force", BRANCH, old_head)
        return result

    monkeypatch.setattr(pull_request, "git", moving_git)
    assert downstream.run(PR_ARGS) == 1
    assert f"Rebuilding {BRANCH} failed" in capsys.readouterr().err
    assert git(down, "rev-parse", BRANCH) == old_head


def test_bump_pr_leaves_an_earlier_local_branch_checked_out_if_switching_back_fails(
    upstream: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    down = upstream / "down"
    git(down, "push", "--quiet", "origin", f"main:refs/heads/{BRANCH}")
    old_head = git(down, "rev-parse", "main")
    git(down, "branch", BRANCH)
    with_actions(down)
    Fakes(
        monkeypatch,
        [pull(4, BRANCH, sha=old_head)],
        {4: [BUMP_COMMIT]},
        behind={old_head: 1},
        base_tip=git(down, "rev-parse", "main"),
    )
    real_git = pull_request.git

    def failing_git(root: Path, *args: str) -> str:
        if args[0] == "push" or args == ("switch", "main"):
            raise subprocess.CalledProcessError(1, ["git", *args], stderr="no")
        return real_git(root, *args)

    monkeypatch.setattr(pull_request, "git", failing_git)
    assert downstream.run(PR_ARGS) == 1
    assert f"Rebuilding {BRANCH} failed" in capsys.readouterr().err
    # The rebuild's commit, still checked out, with a working tree to match.
    assert git(down, "branch", "--show-current") == BRANCH
    assert git(down, "rev-parse", f"{BRANCH}^") == git(down, "rev-parse", "main")
    assert not git(down, "status", "--porcelain")


def test_bump_pr_leaves_no_branch_if_committing_a_new_pr_fails(
    upstream: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    down = upstream / "down"
    fakes = Fakes(monkeypatch)
    real_git = pull_request.git

    def failing_commit(root: Path, *args: str) -> str:
        if args[0] == "commit":
            raise subprocess.CalledProcessError(1, ["git", *args], stderr="no")
        return real_git(root, *args)

    monkeypatch.setattr(pull_request, "git", failing_commit)
    assert downstream.run(PR_ARGS) == 1
    capsys.readouterr()
    assert fakes.created == []
    # So a rerun in this checkout starts again.
    assert git(down, "branch", "--show-current") == "main"
    assert not git(down, "status", "--porcelain")
    assert not git(down, "branch", "--list", BRANCH)
    assert (down / "pyproject.toml").read_text() == DOWNSTREAM
