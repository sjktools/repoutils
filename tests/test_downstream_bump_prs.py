"""Tests for `repoutils downstream bump --pr`'s handling of open bump pull requests and upgrade issues."""

import email.message
import io
import json
import urllib.error
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from repoutils import github
from repoutils.commands import downstream
from tests.downstream_support import (
    API,
    BRANCH,
    BUMP_COMMIT,
    DEV,
    DEV_BRANCH,
    DEV_MARKER,
    DOWNSTREAM,
    LINK_4,
    MARKER,
    OLD,
    PR_ARGS,
    REBASED,
    UPDATE_MERGE,
    Fakes,
    closes,
    commit,
    git,
    issue,
    make_upstream,
    pull,
    push_old,
    remote_branches,
)


@pytest.fixture
def upstream(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """The upstream's checkout, from ``make_upstream``."""
    return make_upstream(tmp_path, monkeypatch)


def test_bump_pr_supersedes_an_untouched_pr(
    upstream: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    sha = push_old(upstream)
    # An Update branch merge still counts as untouched.
    fakes = Fakes(monkeypatch, [pull(3, OLD, sha=sha)], {3: [BUMP_COMMIT, UPDATE_MERGE, BUMP_COMMIT]})
    assert downstream.run(PR_ARGS) == 0
    assert capsys.readouterr().out.endswith(
        "Opened https://github.com/d/down/pull/5\n"
        "Closed https://github.com/d/down/pull/3, which #5 supersedes, and deleted its branch\n"
    )
    assert [(method, path) for method, path, _ in fakes.changes] == [
        ("POST", "/pulls"),
        ("PATCH", "/pulls/3"),
        ("POST", "/issues/3/comments"),
    ]
    assert fakes.changes[1][2] == {"state": "closed"}
    assert fakes.changes[2][2] == {"body": "<!-- up-downstream-pkg-0.4.0 -->\nSuperseded by #5."}
    assert "stays open" not in fakes.created[0]["body"]
    assert remote_branches(upstream) == [f"refs/heads/{BRANCH}"]


@pytest.mark.parametrize(
    "commits",
    [
        [BUMP_COMMIT, commit("Fix the tests")],
        # Amended, or rebased, by a person, who becomes its committer, or rebased by Update branch.
        [commit(BUMP_COMMIT["commit"]["message"], git_committer="simon")],
        # Amended by the identity that made it.
        [commit(BUMP_COMMIT["commit"]["message"], committed="2026-11-21T01:00:00Z")],
        [REBASED],
        # The trailer must be in the message's last paragraph.
        [commit(f"Bump\n\n{downstream.TRAILER}\n\nmore")],
        # A merge made by hand, or of another branch.
        [BUMP_COMMIT, commit(UPDATE_MERGE["commit"]["message"], parents=2)],
        [BUMP_COMMIT, commit("Merge branch 'other' into downstream/pkg-0.3.5", parents=2, committer="web-flow")],
        [BUMP_COMMIT, commit(UPDATE_MERGE["commit"]["message"], parents=2, committer=None)],
        # GitHub lists no more than 250 commits.
        [BUMP_COMMIT] * 250,
        [],
    ],
)
def test_bump_pr_warns_on_a_pr_with_other_commits(
    upstream: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    commits: list[dict[str, object]],
) -> None:
    push_old(upstream)
    fakes = Fakes(monkeypatch, [pull(3, OLD)], {3: commits})
    assert downstream.run(PR_ARGS) == 0
    assert capsys.readouterr().out.endswith(
        "Left https://github.com/d/down/pull/3 open, as it has other commits, and commented that #5 bumps 0.4.0\n"
    )
    assert [(method, path) for method, path, _ in fakes.changes] == [("POST", "/pulls"), ("POST", "/issues/3/comments")]
    assert fakes.changes[1][2] == {
        "body": "<!-- up-downstream-pkg-0.4.0 -->\n#5 bumps pkg to 0.4.0. "
        "This pull request has commits that `repoutils downstream bump` didn't make, so it stays open, "
        "but its changes probably need moving across to #5."
    }
    assert (
        "\n\n#3 bumps pkg to 0.3.5, and stays open, as it has commits that `repoutils downstream bump` didn't make. "
        "Its changes probably need moving across.\n\nOpened by "
    ) in fakes.created[0]["body"]
    assert f"refs/heads/{OLD}" in remote_branches(upstream)


def test_bump_pr_pages_through_commits(upstream: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    sha = push_old(upstream)
    fakes = Fakes(monkeypatch, [pull(3, OLD, sha=sha)], {3: [BUMP_COMMIT] * 100 + [commit("Fix")]})
    assert downstream.run(PR_ARGS) == 0
    assert [path for _, path, _ in fakes.changes] == ["/pulls", "/issues/3/comments"]


def test_bump_pr_ignores_other_prs(upstream: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    sha = push_old(upstream)
    others = [
        pull(10, OLD, body="no marker"),
        pull(11, OLD, body=None),
        pull(12, OLD, source="fork/down"),
        pull(13, OLD, source=None),
        pull(14, "downstream/pkg-extra-0.3"),
        pull(15, "other/pkg-0.3.5"),
        # The one it closes.
        pull(3, OLD, sha=sha),
    ]
    # They're on the second page.
    fakes = Fakes(monkeypatch, [pull(n, f"x{n}", body="") for n in range(100)] + others, {3: [BUMP_COMMIT]})
    assert downstream.run(PR_ARGS) == 0
    assert [path for _, path, _ in fakes.changes] == ["/pulls", "/pulls/3", "/issues/3/comments"]


@pytest.mark.parametrize("version", ["0.4.1", "0.5"])
def test_bump_pr_leaves_a_newer_pr(
    upstream: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], version: str
) -> None:
    fakes = Fakes(monkeypatch, [pull(3, OLD), pull(6, f"downstream/pkg-{version}")], {3: [BUMP_COMMIT]})
    assert downstream.run(PR_ARGS) == 0
    assert capsys.readouterr().out.endswith(
        f"Pull request https://github.com/d/down/pull/6 already bumps pkg to {version}, so there's nothing to do\n"
    )
    assert fakes.changes == []
    assert (upstream / "down/pyproject.toml").read_text() == DOWNSTREAM


def test_bump_pr_ignores_test_prs(upstream: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    sha = push_old(upstream)
    pulls = [
        # A test bump's, to a newer version.
        pull(6, "downstream-test/pkg-0.4.1.dev2", body="<!-- up-downstream-test-pkg -->"),
        # A dev version's, from before test bumps had their own marker and branch.
        pull(7, "downstream/pkg-0.4.1.dev1"),
        pull(3, OLD, sha=sha),
    ]
    fakes = Fakes(monkeypatch, pulls, {3: [BUMP_COMMIT]})
    assert downstream.run(PR_ARGS) == 0
    assert [path for _, path, _ in fakes.changes] == ["/pulls", "/pulls/3", "/issues/3/comments"]


def test_bump_pr_test_supersedes_only_test_prs(
    upstream: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    old = "downstream-test/pkg-0.4.1.dev2"
    down = upstream / "down"
    git(down, "push", "--quiet", "origin", f"main:refs/heads/{old}")
    pulls = [
        # A release's, to a newer version, and to an older one.
        pull(6, "downstream/pkg-0.5"),
        pull(3, OLD),
        # Its own marker, on a release's branch.
        pull(8, "downstream/pkg-0.3.6", body=DEV_MARKER),
        pull(4, old, body=DEV_MARKER, sha=git(down, "rev-parse", "main")),
    ]
    commits = {4: [commit(f"Bump pkg to 0.4.1.dev2\n\nBumps pkg.\n\n{downstream.TRAILER}")]}
    fakes = Fakes(monkeypatch, pulls, commits)
    assert downstream.run(["bump", "--version", DEV, "--directory", "down", "--pr", "--repo", "d/down"]) == 0
    assert capsys.readouterr().out.endswith(
        "Closed https://github.com/d/down/pull/4, which #5 supersedes, and deleted its branch\n"
    )
    assert [path for _, path, _ in fakes.changes] == ["/pulls", "/pulls/4", "/issues/4/comments"]
    assert fakes.changes[2][2] == {"body": f"<!-- up-downstream-test-pkg-{DEV} -->\nSuperseded by #5."}
    assert remote_branches(upstream) == [f"refs/heads/{DEV_BRANCH}"]


# Whether the run that opened #5 had already seen #4's other commits, and linked it.
@pytest.mark.parametrize("linked", [False, True])
def test_bump_pr_rerun_finishes_earlier_prs(
    upstream: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], linked: bool
) -> None:
    sha = push_old(upstream)
    # The run that opened #5 commented on #3 and #4, then failed.
    fakes = Fakes(
        monkeypatch,
        [
            pull(3, OLD, sha=sha),
            pull(4, "downstream/pkg-0.3.6"),
            pull(5, "downstream/pkg-0.4"),
        ],
        {3: [BUMP_COMMIT], 4: [commit("Fix")]},
    )
    # Edited since it was listed, and linking keeps the edit.
    fakes.bodies[5] = f"{MARKER}\n\n{LINK_4}\n" if linked else f"{MARKER}\n\nEdited."
    done = {"user": {"login": "bot"}, "body": "<!-- up-downstream-pkg-0.4.0 -->\nSuperseded by #5."}
    # A deleted account's comment has a null user.
    fakes.comments = {
        3: [{"user": None, "body": "hi"}, {"user": {"login": "someone"}, "body": done["body"]}],
        4: [done],
    }
    assert downstream.run(PR_ARGS) == 0
    out = capsys.readouterr().out
    assert "Pull request https://github.com/d/down/pull/5 already bumps pkg to 0.4.0\n" in out
    assert "Closed https://github.com/d/down/pull/3" in out
    assert "Left https://github.com/d/down/pull/4 open" in out
    # The comments are there already, but #5's body may not link #4 yet.
    closing = [("PATCH", "/pulls/3", {"state": "closed"})]
    linking = [] if linked else [("PATCH", "/pulls/5", {"body": f"{MARKER}\n\nEdited.\n\n{LINK_4}"})]
    assert fakes.changes == linking + closing
    assert remote_branches(upstream) == []
    assert (upstream / "down/pyproject.toml").read_text() == DOWNSTREAM


def test_bump_pr_finishes_earlier_prs_when_its_pr_lost_its_marker(
    upstream: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    sha = push_old(upstream)
    # Only its branch shows #5 is this bump, and an upgrade issue was opened since it was.
    fakes = Fakes(
        monkeypatch,
        [pull(3, OLD, sha=sha), pull(4, "downstream/pkg-0.3.6"), pull(5, BRANCH, body="Edited.")],
        {3: [BUMP_COMMIT], 4: [commit("Fix")]},
        issues=[issue(10, "upgrade:up")],
    )
    assert downstream.run(PR_ARGS) == 0
    out = capsys.readouterr().out
    assert "Pull request https://github.com/d/down/pull/5 already bumps pkg to 0.4.0\n" in out
    assert "Closed https://github.com/d/down/pull/3, which #5 supersedes" in out
    assert "Left https://github.com/d/down/pull/4 open, as it has other commits, and commented that #5" in out
    assert [(method, path) for method, path, _ in fakes.changes] == [
        ("PATCH", "/pulls/5"),
        ("PATCH", "/pulls/3"),
        ("POST", "/issues/3/comments"),
        ("POST", "/issues/4/comments"),
    ]
    assert fakes.changes[0][2] == {"body": f"Edited.\n\n{LINK_4}\n\n{closes(10)}"}
    assert remote_branches(upstream) == []
    assert (upstream / "down/pyproject.toml").read_text() == DOWNSTREAM


def test_bump_pr_keeps_a_branch_that_moved_on(
    upstream: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    push_old(upstream)
    # Listed at another commit than the branch is at now, and a second one to show the next is still handled.
    fakes = Fakes(monkeypatch, [pull(3, OLD), pull(4, "downstream/pkg-0.3.6")], {3: [BUMP_COMMIT], 4: [commit("Fix")]})
    assert downstream.run(PR_ARGS) == 1
    captured = capsys.readouterr()
    assert (
        f"Handling https://github.com/d/down/pull/3 failed: Deleting the branch {OLD} failed, so it's still open:\n"
    ) in captured.err
    assert "Left https://github.com/d/down/pull/4 open" in captured.out
    # Left open, for a rerun to judge again.
    assert [path for _, path, _ in fakes.changes] == ["/pulls", "/issues/4/comments"]
    assert f"refs/heads/{OLD}" in remote_branches(upstream)


@pytest.mark.parametrize(
    ("make_error", "message"),
    [
        (
            lambda: urllib.error.HTTPError(
                f"{API}/issues/3/comments", 403, "no", email.message.Message(), io.BytesIO(b"no")
            ),
            f"HTTP 403 from {API}/issues/3/comments:\nno",
        ),
        (lambda: json.JSONDecodeError("Expecting value", "<", 0), "Expecting value: line 1 column 1 (char 0)"),
    ],
)
def test_bump_pr_reports_a_failed_request_on_an_earlier_pr(
    upstream: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    make_error: Callable[[], Exception],
    message: str,
) -> None:
    # The second is still handled.
    fakes = Fakes(
        monkeypatch, [pull(3, OLD), pull(4, "downstream/pkg-0.3.6")], {3: [commit("Fix")], 4: [commit("Fix")]}
    )
    request = fakes.request

    def failing(method: str, url: str, token: str, *, json_body: object = None) -> Any:
        if url.endswith("/issues/3/comments"):
            raise make_error()
        return request(method, url, token, json_body=json_body)

    monkeypatch.setattr(github, "request", failing)
    assert downstream.run(PR_ARGS) == 1
    assert capsys.readouterr().err == f"Handling https://github.com/d/down/pull/3 failed: {message}\n"
    assert [path for _, path, _ in fakes.changes] == ["/pulls", "/issues/4/comments"]


@pytest.mark.parametrize(
    ("make_error", "message"),
    [
        (
            lambda: urllib.error.HTTPError(f"{API}/pulls/5", 403, "no", email.message.Message(), io.BytesIO(b"no")),
            "HTTP 403:\nno",
        ),
        (lambda: json.JSONDecodeError("Expecting value", "<", 0), "Expecting value: line 1 column 1 (char 0)"),
        (lambda: RuntimeError("too many redirects"), "too many redirects"),
    ],
)
def test_bump_pr_rerun_still_handles_earlier_prs_if_linking_fails(
    upstream: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    make_error: Callable[[], Exception],
    message: str,
) -> None:
    sha = push_old(upstream)
    fakes = Fakes(
        monkeypatch,
        [pull(3, OLD, sha=sha), pull(4, "downstream/pkg-0.3.6"), pull(5, BRANCH)],
        {3: [BUMP_COMMIT], 4: [commit("Fix")]},
    )
    request = fakes.request

    def failing(method: str, url: str, token: str, *, json_body: object = None) -> Any:
        if (method, url) == ("PATCH", f"{API}/pulls/5"):
            raise make_error()
        return request(method, url, token, json_body=json_body)

    monkeypatch.setattr(github, "request", failing)
    assert downstream.run(PR_ARGS) == 1
    captured = capsys.readouterr()
    assert captured.err == (f"Adding notes to the body of https://github.com/d/down/pull/5 failed: {message}\n")
    assert "Closed https://github.com/d/down/pull/3" in captured.out
    assert "Left https://github.com/d/down/pull/4 open" in captured.out


def test_bump_pr_closes_upgrade_issues(upstream: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    sha = push_old(upstream)
    # GitHub lists the newest first, and pages through more than 100.
    issues = [issue(n, "upgrade:up") for n in range(250, 20, -1)]
    issues += [issue(12, "upgrade:up", pr=True), issue(11, "upgrade:other"), issue(10, "upgrade:up")]
    fakes = Fakes(
        monkeypatch,
        [pull(3, OLD, sha=sha), pull(4, "downstream/pkg-0.3.6")],
        {3: [BUMP_COMMIT], 4: [commit("Fix")]},
        issues=issues,
    )
    assert downstream.run(PR_ARGS) == 0
    assert fakes.issue_labels == ["upgrade:up"] * 3
    body = fakes.created[0]["body"]
    closing = "\n\n".join(closes(n) for n in [10, *range(21, 251)])
    assert f"{LINK_4}\n\n{closing}\n\nOpened by" in body
    # Neither the pull request nor the other upstream's issue.
    assert "#12," not in body
    assert "#11," not in body


def test_bump_pr_test_closes_no_issues(upstream: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    fakes = Fakes(monkeypatch, issues=[issue(10, "upgrade:up")])
    assert downstream.run(["bump", "--version", DEV, "--directory", "down", "--pr", "--repo", "d/down"]) == 0
    assert fakes.issue_labels == []
    assert "Closes" not in fakes.created[0]["body"]


# The run that opened #5 closed #10, or someone reworded its note, and #11 was opened since.
@pytest.mark.parametrize("closing", [closes(10), "Resolves #10.", "fixed: #10"])
def test_bump_pr_rerun_adds_new_upgrade_issues(upstream: Path, monkeypatch: pytest.MonkeyPatch, closing: str) -> None:
    fakes = Fakes(
        monkeypatch,
        # #100 isn't #10.
        [pull(5, BRANCH, body=f"{MARKER}\n\nCloses #100.\n\n{closing}\n")],
        issues=[issue(11, "upgrade:up"), issue(10, "upgrade:up")],
    )
    assert downstream.run(PR_ARGS) == 0
    body = f"{MARKER}\n\nCloses #100.\n\n{closing}\n\n{closes(11)}"
    assert fakes.changes == [("PATCH", "/pulls/5", {"body": body})]


def test_bump_pr_fails_before_changing_anything_if_listing_issues_fails(
    upstream: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    fakes = Fakes(monkeypatch)
    request = fakes.request

    def failing(method: str, url: str, token: str, *, json_body: object = None) -> Any:
        if url.startswith(f"{API}/issues?"):
            raise urllib.error.HTTPError(url, 403, "no", email.message.Message(), io.BytesIO(b"no"))
        return request(method, url, token, json_body=json_body)

    monkeypatch.setattr(github, "request", failing)
    assert downstream.run(PR_ARGS) == 1
    assert capsys.readouterr().err.startswith("HTTP 403 from ")
    assert fakes.changes == []
    assert (upstream / "down/pyproject.toml").read_text() == DOWNSTREAM
    assert remote_branches(upstream) == []


def test_bump_pr_warns_on_a_stale_pr_with_other_commits(
    upstream: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    down = upstream / "down"
    git(down, "push", "--quiet", "origin", f"main:refs/heads/{BRANCH}")
    old_head = git(down, "rev-parse", "main")
    old_pr_sha = push_old(upstream)
    fakes = Fakes(
        monkeypatch,
        [pull(4, BRANCH, sha=old_head), pull(3, OLD, sha=old_pr_sha), pull(2, "downstream/pkg-0.3.4")],
        {4: [BUMP_COMMIT, commit("Fix")], 3: [BUMP_COMMIT], 2: [commit("Other")]},
        behind={old_head: 2},
    )
    assert downstream.run(PR_ARGS) == 0
    out = capsys.readouterr().out
    assert (
        "Pull request https://github.com/d/down/pull/4 already bumps pkg to 0.4.0, "
        "and is behind main, but has other commits, so it stays as it is\n"
    ) in out
    assert "Closed https://github.com/d/down/pull/3" in out
    assert "Left https://github.com/d/down/pull/2 open" in out
    stale_body = (
        "<!-- up-downstream-pkg-0.4.0-stale -->\n"
        "`main` has moved on since this pull request was opened, "
        "but it has commits that `repoutils downstream bump` didn't make, so it wasn't rebuilt."
    )
    assert fakes.changes[0] == ("POST", "/issues/4/comments", {"body": stale_body})
    assert fakes.changes[1][0:2] == ("PATCH", "/pulls/4")
    assert git(down, "rev-parse", f"origin/{BRANCH}") == old_head
    assert (down / "pyproject.toml").read_text() == DOWNSTREAM

    # A rerun does not post the stale warning a second time.
    fakes.changes.clear()
    fakes.comments[4] = [{"user": {"login": "bot"}, "body": stale_body}]
    fakes.pulls = [pull(4, BRANCH, sha=old_head)]
    assert downstream.run(PR_ARGS) == 0
    assert fakes.changes == []


@pytest.mark.parametrize(
    ("make_error", "message"),
    [
        (
            lambda: urllib.error.HTTPError(
                f"{API}/issues/4/comments", 403, "no", email.message.Message(), io.BytesIO(b"no")
            ),
            "HTTP 403:\nno",
        ),
        (lambda: RuntimeError("too many redirects"), "too many redirects"),
    ],
)
def test_bump_pr_stale_warn_failure_still_handles_earlier_prs(
    upstream: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    make_error: Callable[[], Exception],
    message: str,
) -> None:
    sha = push_old(upstream)
    fakes = Fakes(
        monkeypatch,
        [pull(4, BRANCH), pull(3, OLD, sha=sha)],
        {4: [commit("Fix")], 3: [BUMP_COMMIT]},
        behind={"a" * 40: 1},
    )
    request = fakes.request

    def failing(method: str, url: str, token: str, *, json_body: object = None) -> Any:
        if (method, url) == ("POST", f"{API}/issues/4/comments"):
            raise make_error()
        return request(method, url, token, json_body=json_body)

    monkeypatch.setattr(github, "request", failing)
    assert downstream.run(PR_ARGS) == 1
    captured = capsys.readouterr()
    assert captured.err == f"Commenting on https://github.com/d/down/pull/4 failed: {message}\n"
    assert "Closed https://github.com/d/down/pull/3" in captured.out
