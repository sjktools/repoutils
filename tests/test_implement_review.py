"""Tests for repoutils.implement_review."""

import argparse
import urllib.error
from email.message import Message
from io import BytesIO
from typing import Any

import pytest

from repoutils import github, implement_review, pr_checks
from repoutils.commands import implement_issue, review_pr

ISSUE_URL = "https://github.com/o/r/issues/7"
PR_URL = "https://github.com/o/r/pull/8"
PULLS = f"{github.API_URL}/repos/o/r/pulls/8"

# They serve check runs as REST JSON.
pytestmark = pytest.mark.usefixtures("rest_check_runs")


def _args(*argv: str) -> argparse.Namespace:
    return implement_issue.parse_args([ISSUE_URL, *argv])


def run(name: str, status: str = "completed", conclusion: str | None = "success", run_id: int = 1) -> dict[str, Any]:
    return {
        "id": run_id,
        "name": name,
        "status": status,
        "conclusion": conclusion if status == "completed" else None,
        "app": {"id": 1},
    }


class GitHub:
    """A fake clock and GitHub that serve heads[i] and polls[i] on the i-th
    read of the pull request and of the checks, then the last of each."""

    def __init__(
        self,
        monkeypatch: pytest.MonkeyPatch,
        polls: list[list[dict[str, Any]]],
        heads: list[str] | None = None,
        state: str = "open",
        bases: list[str] | None = None,
    ) -> None:
        self.now = 0.0
        self.errors: dict[int, urllib.error.HTTPError] = {}
        self.polls = polls
        self.heads = heads or ["c"]
        self.state = state
        self.bases = bases or ["main"]
        # The branches whose required checks were read.
        self.required: list[str] = []
        self.reads = 0
        self.head_reads = 0
        self.shas: list[str] = []
        monkeypatch.setattr(implement_review, "sleep", self.sleep)
        monkeypatch.setattr(pr_checks, "sleep", self.sleep)
        monkeypatch.setattr(pr_checks, "monotonic", lambda: self.now)
        monkeypatch.setattr(implement_review, "monotonic", lambda: self.now)
        monkeypatch.setattr(pr_checks, "required_checks", self.required_checks)
        monkeypatch.setattr(github, "request", self.request)

    def sleep(self, seconds: float) -> None:
        self.now += seconds

    def required_checks(self, repo: str, token: str, branch: str) -> list[pr_checks.Required]:
        self.required.append(branch)
        return []

    def request(self, method: str, url: str, token: str) -> Any:
        assert token == "tok"
        if url == PULLS:
            sha = self.heads[min(self.head_reads, len(self.heads) - 1)]
            base = self.bases[min(self.head_reads, len(self.bases) - 1)]
            self.head_reads += 1
            if self.head_reads in self.errors:
                raise self.errors[self.head_reads]
            return {"state": self.state, "html_url": PR_URL, "head": {"sha": sha}, "base": {"ref": base}}
        if "/check-runs?" in url:
            self.shas.append(url.split("/commits/")[1].split("/")[0])
            self.reads += 1
            return {"check_runs": self.polls[min(self.reads - 1, len(self.polls) - 1)]}
        assert url.endswith("/status?per_page=100&page=1"), url
        return {"statuses": []}


@pytest.fixture
def reviews(monkeypatch: pytest.MonkeyPatch) -> list[list[str]]:
    """The arguments of each review-pr run, which succeeds."""
    seen: list[list[str]] = []

    def fake_main(argv: list[str]) -> int:
        seen.append(argv)
        return 0

    monkeypatch.setattr(review_pr, "main", fake_main)
    return seen


def _review(*argv: str) -> int:
    return implement_review.review(_args("--on-host", "--review", *argv), "o/r", "tok", number=8, url=PR_URL)


def _error(code: int = 404) -> urllib.error.HTTPError:
    return urllib.error.HTTPError(PULLS, code, "Error", Message(), BytesIO(b"details"))


@pytest.mark.parametrize("failures", [0, 1, len(github.RETRY_DELAYS)])
def test_retries_only_until_the_new_pull_is_visible(
    failures: int, monkeypatch: pytest.MonkeyPatch, reviews: list[list[str]], capsys: pytest.CaptureFixture[str]
) -> None:
    fake = GitHub(monkeypatch, [[]])
    fake.errors = {i + 1: _error() for i in range(failures)}
    assert _review() == 0
    delays = github.RETRY_DELAYS[:failures]
    assert fake.now == sum(delays) + implement_review.DEFAULT_QUIET_PERIOD
    assert fake.head_reads == failures + 1 + fake.reads
    assert all(error.closed for error in fake.errors.values())
    assert [line for line in capsys.readouterr().err.splitlines() if "retrying" in line] == [
        f"Reading o/r#8 returned 404, retrying in {delay:g} seconds." for delay in delays
    ]
    assert len(reviews) == 1
    assert reviews[0][-2:] == ["--expect-head", "c"]


@pytest.mark.parametrize(
    ("code", "timeout", "retries"),
    [(404, 100, len(github.RETRY_DELAYS)), (404, 7, 1), (404, 1, 0), (403, 100, 0)],
)
def test_initial_read_preserves_the_last_error(
    code: int,
    timeout: int,
    retries: int,
    monkeypatch: pytest.MonkeyPatch,
    reviews: list[list[str]],
    capsys: pytest.CaptureFixture[str],
) -> None:
    fake = GitHub(monkeypatch, [[]])
    fake.errors = {i + 1: _error(code) for i in range(retries + 1)}
    with pytest.raises(urllib.error.HTTPError) as raised:
        _review("--review-timeout", str(timeout))
    assert raised.value is fake.errors[retries + 1]
    with raised.value as error:
        assert error.read() == b"details"
    assert fake.head_reads == retries + 1
    assert fake.now == sum(github.RETRY_DELAYS[:retries])
    err = capsys.readouterr().err
    assert err.count("retrying") == retries
    assert f"Couldn't read {PR_URL}, so didn't review it. The pull request is still open" in err
    assert not reviews


def test_does_not_retry_a_later_404(monkeypatch: pytest.MonkeyPatch, reviews: list[list[str]]) -> None:
    fake = GitHub(monkeypatch, [[]])
    fake.errors[2] = _error()
    with pytest.raises(urllib.error.HTTPError) as raised:
        _review()
    assert raised.value is fake.errors[2]
    raised.value.close()
    assert fake.head_reads == 2
    assert not reviews


def test_initial_retry_counts_against_check_timeout(monkeypatch: pytest.MonkeyPatch, reviews: list[list[str]]) -> None:
    fake = GitHub(monkeypatch, [[]])
    fake.errors[1] = _error()
    assert _review("--review-timeout", "61") == 1
    assert fake.now == 61
    assert not reviews


def test_review_argv_forwards_the_agent_settings() -> None:
    args = _args(
        "--isolate",
        "--model",
        "m",
        "--effort",
        "high",
        "--setup",
        "a",
        "--setup",
        "b c",
        "--memory",
        "8G",
        "--microsandbox-version",
        "0.7.14",
        "--include-untrusted",
        "--no-github-token",
        "--plan",
        "--ready",
    )
    assert implement_review.review_argv(args, PR_URL) == [
        "--harness",
        "agy",
        PR_URL,
        "--isolate",
        "--model",
        "m",
        "--effort",
        "high",
        "--memory",
        "8G",
        "--microsandbox-version",
        "0.7.14",
        "--setup",
        "a",
        "--setup",
        "b c",
        "--no-github-token",
        "--include-untrusted",
    ]
    review_args = review_pr.parse_args(implement_review.review_argv(args, PR_URL))
    review_pr.validate_untrusted(review_args)
    implement_review.validate(args)


def test_review_argv_on_host() -> None:
    args = _args("--on-host", "--agy-cmd", "my agy", "--sandbox", "--dangerously-skip-permissions")
    assert implement_review.review_argv(args, PR_URL) == [
        "--harness",
        "agy",
        PR_URL,
        "--on-host",
        "--effort",
        "medium",
        "--agy-cmd",
        "my agy",
        "--sandbox",
        "--dangerously-skip-permissions",
    ]
    codex = _args("--harness", "codex", "--isolate", "--no-setup")
    assert implement_review.review_argv(codex, PR_URL) == ["--harness", "codex", PR_URL, "--isolate", "--no-setup"]


@pytest.mark.parametrize(
    ("argv", "error"),
    [
        (["--on-host"], "With --review, --include-untrusted needs --isolate"),
        (["--isolate"], "With --review, --include-untrusted needs --no-setup or --setup"),
    ],
)
def test_review_with_include_untrusted_needs_what_review_pr_does(
    argv: list[str], error: str, capsys: pytest.CaptureFixture[str]
) -> None:
    assert implement_issue.main([ISSUE_URL, *argv, "--include-untrusted", "--review"]) == 1
    assert error in capsys.readouterr().err


@pytest.mark.parametrize("option", ["--review-timeout", "--review-quiet-period"])
def test_review_options_need_review(option: str, capsys: pytest.CaptureFixture[str]) -> None:
    assert implement_issue.main([ISSUE_URL, "--on-host", option, "5"]) == 1
    assert f"{option} needs --review." in capsys.readouterr().err


def test_review_timeout_must_be_positive(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit):
        implement_issue.main([ISSUE_URL, "--on-host", "--review", "--review-timeout", "0"])
    assert "must be a number more than 0" in capsys.readouterr().err


def test_reviews_once_the_last_check_finishes_after_one_fails(
    monkeypatch: pytest.MonkeyPatch, reviews: list[list[str]], capsys: pytest.CaptureFixture[str]
) -> None:
    pending = run("slow", "in_progress", run_id=2)
    failed = run("lint", conclusion="failure")
    fake = GitHub(monkeypatch, [[failed, pending], [failed, pending], [failed, run("slow", run_id=2)]])
    assert _review() == 0
    err = capsys.readouterr().err
    assert "Reviewing https://github.com/o/r/pull/8 although these checks failed:\n- lint: failure" in err
    assert "slow" not in err.split("failed:")[1]
    assert reviews == [["--harness", "agy", PR_URL, "--on-host", "--effort", "medium", "--expect-head", "c"]]
    # It kept polling after lint failed, and waited out the quiet period after slow finished.
    assert fake.reads > 3
    assert fake.now >= 40 + implement_review.DEFAULT_QUIET_PERIOD


def test_skipped_checks_count_as_finished(
    monkeypatch: pytest.MonkeyPatch, reviews: list[list[str]], capsys: pytest.CaptureFixture[str]
) -> None:
    GitHub(monkeypatch, [[run("a"), run("deploy", conclusion="skipped", run_id=2)]])
    assert _review() == 0
    assert "All 2 checks passed on https://github.com/o/r/pull/8." in capsys.readouterr().err
    assert len(reviews) == 1


def test_reviews_a_repository_with_no_checks_after_the_quiet_period(
    monkeypatch: pytest.MonkeyPatch, reviews: list[list[str]], capsys: pytest.CaptureFixture[str]
) -> None:
    fake = GitHub(monkeypatch, [[]])
    assert _review("--review-quiet-period", "30") == 0
    assert "No checks ran on https://github.com/o/r/pull/8." in capsys.readouterr().err
    assert fake.now == 30
    assert len(reviews) == 1


def test_waits_for_the_new_head_if_it_moves(
    monkeypatch: pytest.MonkeyPatch, reviews: list[list[str]], capsys: pytest.CaptureFixture[str]
) -> None:
    fake = GitHub(monkeypatch, [[run("a")]], heads=["c", "d"])
    assert _review() == 0
    err = capsys.readouterr().err
    assert "o/r#8 moved: the head moved from c to d" in err
    assert "Waiting for the checks on o/r#8 at d..." in err
    assert fake.shas[0] == "c"
    assert set(fake.shas[1:]) == {"d"}
    assert len(reviews) == 1


def test_times_out_without_reviewing(
    monkeypatch: pytest.MonkeyPatch, reviews: list[list[str]], capsys: pytest.CaptureFixture[str]
) -> None:
    GitHub(monkeypatch, [[run("a", "queued")]])
    assert _review("--review-timeout", "100") == 1
    err = capsys.readouterr().err
    assert "Gave up after 100 seconds waiting for a on https://github.com/o/r/pull/8 at c" in err
    assert "The pull request is still open" in err
    assert reviews == []


def test_says_the_pull_request_is_open_when_the_review_fails(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    GitHub(monkeypatch, [[run("a")]])
    monkeypatch.setattr(review_pr, "main", lambda argv: 1)
    assert _review() == 1
    assert "Reviewing https://github.com/o/r/pull/8 failed. The pull request is still open." in (
        capsys.readouterr().err
    )


@pytest.mark.parametrize("failures", [0, 1])
def test_refuses_a_closed_pull_request(
    failures: int, monkeypatch: pytest.MonkeyPatch, reviews: list[list[str]]
) -> None:
    fake = GitHub(monkeypatch, [[run("a")]], state="closed")
    fake.errors = {i + 1: _error() for i in range(failures)}
    with pytest.raises(RuntimeError, match="is no longer open, so there's nothing to review"):
        _review()
    assert reviews == []


def test_times_out_if_the_head_keeps_moving(
    monkeypatch: pytest.MonkeyPatch, reviews: list[list[str]], capsys: pytest.CaptureFixture[str]
) -> None:
    fake = GitHub(monkeypatch, [[run("a", "queued")]], heads=[str(n) for n in range(1000)])
    # Each read of the checks takes 30 seconds.
    real_request = fake.request

    def slow_request(method: str, url: str, token: str) -> Any:
        if "/check-runs?" in url:
            fake.now += 30
        return real_request(method, url, token)

    monkeypatch.setattr(github, "request", slow_request)
    assert _review("--review-timeout", "100") == 1
    assert "waiting for the head to stop moving on https://github.com/o/r/pull/8" in capsys.readouterr().err
    assert reviews == []


def test_waits_again_if_the_head_moves_before_the_review(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    fake = GitHub(monkeypatch, [[run("a")]])
    heads: list[str] = []

    def fake_main(argv: list[str]) -> int:
        heads.append(argv[-1])
        if len(heads) == 1:
            # A push lands after the wait, so review-pr refuses the head it was given.
            fake.heads, fake.head_reads = ["d"], 0
            return 1
        return 0

    monkeypatch.setattr(review_pr, "main", fake_main)
    assert _review() == 0
    assert heads == ["c", "d"]
    assert "https://github.com/o/r/pull/8 moved from c to d before the review, so waiting again." in (
        capsys.readouterr().err
    )


def test_fails_if_the_review_fails_on_an_unmoved_head(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    GitHub(monkeypatch, [[run("a")]])
    calls: list[list[str]] = []

    def fake_main(argv: list[str]) -> int:
        calls.append(argv)
        return 2

    monkeypatch.setattr(review_pr, "main", fake_main)
    assert _review() == 2
    assert len(calls) == 1
    assert "moved" not in capsys.readouterr().err


def test_stops_retrying_at_the_timeout_if_the_head_keeps_moving_before_the_review(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    fake = GitHub(monkeypatch, [[run("a")]])
    heads: list[str] = []

    def fake_main(argv: list[str]) -> int:
        heads.append(argv[-1])
        # Each review takes 50 seconds, and a push lands during it, so review-pr refuses the head it was given.
        fake.now += 50
        fake.heads, fake.head_reads = [f"h{len(heads)}"], 0
        return 1

    monkeypatch.setattr(review_pr, "main", fake_main)
    assert _review("--review-timeout", "200", "--review-quiet-period", "5") == 1
    err = capsys.readouterr().err
    assert "The pull request is still open" in err
    # It gave up once the timeout passed, rather than retrying for ever.
    assert 1 < len(heads) < 5
    assert fake.now >= 200


def test_waits_for_the_new_base_branchs_required_checks_if_it_changes(
    monkeypatch: pytest.MonkeyPatch, reviews: list[list[str]], capsys: pytest.CaptureFixture[str]
) -> None:
    fake = GitHub(monkeypatch, [[run("a")]], bases=["main", "release"])
    assert _review() == 0
    assert "o/r#8 moved: the base branch changed from main to release" in capsys.readouterr().err
    assert fake.required == ["main", "release"]
    assert len(reviews) == 1
