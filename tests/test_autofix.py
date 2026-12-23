import io
import re
import subprocess
import urllib.error
from email.message import Message
from pathlib import Path
from typing import Any

import pytest

from repoutils import autofix_merge, autofix_runs, autofix_start, github, workflow_summaries
from repoutils.commands import autofix

API = github.API_URL
REPO = f"{API}/repos/o/r"
FIX_RUN = f"{REPO}/actions/runs/7"
FIX_JOBS = f"{FIX_RUN}/jobs?per_page=100"
PUSH_RUN = f"{REPO}/actions/runs/8"
PUSH_RUNS = f"{REPO}/actions/workflows/fix-push.yml/runs?per_page=100&page=1"
PUSH_JOBS = f"{PUSH_RUN}/jobs?per_page=100"
REACTIONS = f"{REPO}/issues/comments/99/reactions"
FIX_PAGE = "https://github.com/o/r/actions/runs/7"
PUSH_PAGE = "https://github.com/o/r/actions/runs/8"


def _pr(**overrides: Any) -> dict[str, Any]:
    pr: dict[str, Any] = {
        "state": "open",
        "head": {"ref": "feature", "sha": "aaa", "repo": {"id": 1}},
        "base": {"repo": {"id": 1, "default_branch": "main"}},
    }
    pr.update(overrides)
    return pr


def _done(run_id: int, conclusion: str = "success", actor: str = "someone") -> dict[str, Any]:
    return {
        "id": run_id,
        "status": "completed",
        "conclusion": conclusion,
        "html_url": f"https://github.com/o/r/actions/runs/{run_id}",
        "triggering_actor": {"login": actor},
    }


class FakeGitHub:
    """Answers requests from a table, giving each poll the next answer in turn."""

    def __init__(
        self,
        *,
        prs: list[dict[str, Any]],
        fix_runs: list[dict[str, Any]],
        push_lists: list[list[dict[str, Any]]],
        push_runs: list[dict[str, Any]],
        report: str | None = "success",
        refused: dict[str, bytes] | None = None,
        push_ids: list[int] | None = None,
        fix_jobs: list[dict[str, Any]] | None = None,
        job_logs: dict[int, bytes | Exception] | None = None,
    ) -> None:
        # The workflows whose dispatch GitHub refuses with a 422, and the body it answers with.
        self.refused = refused or {}
        # The IDs of the push runs dispatched, in turn.
        self.push_ids = push_ids or [8]
        self.job_logs: dict[str, bytes | Exception] = {
            f"{REPO}/actions/jobs/{job_id}/logs": value for job_id, value in (job_logs or {}).items()
        }
        self.answers: dict[str, list[Any]] = {
            f"{REPO}/pulls/5": prs,
            FIX_RUN: fix_runs,
            PUSH_RUNS: [{"workflow_runs": runs} for runs in push_lists],
            PUSH_RUN: push_runs,
            REPO: [{"default_branch": "main"}],
            PUSH_JOBS: [
                {
                    "jobs": [
                        {"name": "push", "conclusion": "success"},
                        {"name": "report", "status": "completed" if report else "in_progress", "conclusion": report},
                    ]
                }
            ],
        }
        self.answers[FIX_JOBS] = [{"jobs": fix_jobs or []}]
        self.calls: list[tuple[str, str, object]] = []

    def request(self, method: str, url: str, token: str, *, json_body: object = None) -> Any:
        self.calls.append((method, url, json_body))
        assert token == "tok"
        if method == "POST" and url == REACTIONS:
            return {"content": "rocket"}
        if method == "POST":
            for workflow, body in self.refused.items():
                if url.endswith(f"/{workflow}/dispatches"):
                    raise urllib.error.HTTPError(url, 422, "Unprocessable Entity", Message(), io.BytesIO(body))
            if url.endswith("/fix.yml/dispatches"):
                return {"workflow_run_id": 7}
            return {"workflow_run_id": self.push_ids.pop(0) if len(self.push_ids) > 1 else self.push_ids[0]}
        answers = self.answers[url]
        return answers.pop(0) if len(answers) > 1 else answers[0]

    def request_bytes(self, method: str, url: str, token: str) -> bytes:
        self.calls.append((method, url, None))
        assert token == "tok"
        value = self.job_logs[url]
        if isinstance(value, Exception):
            raise value
        return value

    def posts(self) -> list[tuple[str, object]]:
        return [(url.removeprefix(REPO), body) for method, url, body in self.calls if method == "POST"]


@pytest.fixture(autouse=True)
def not_in_actions(monkeypatch: pytest.MonkeyPatch) -> None:
    """Outside GitHub Actions, as CI runs these tests in it, which makes errors annotations."""
    monkeypatch.delenv("GITHUB_ACTIONS", raising=False)


@pytest.fixture
def slept(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    """Sleeping advances a fake clock instead, so the grace and timeouts run instantly."""
    clock = [1000.0]
    naps: list[float] = []

    def nap(seconds: float) -> None:
        naps.append(seconds)
        clock[0] += seconds

    for module in (autofix_start, workflow_summaries):
        monkeypatch.setattr(module, "sleep", nap)
        monkeypatch.setattr(module, "monotonic", lambda: clock[0])
    return naps


def _install(monkeypatch: pytest.MonkeyPatch, fake: FakeGitHub) -> None:
    monkeypatch.setattr(github, "request", fake.request)
    monkeypatch.setattr(github, "request_bytes", fake.request_bytes)


def _run(progress: autofix_start.Progress | None = None) -> int:
    return autofix_start.autofix("o/r", 5, "tok", interval=10, timeout=600, progress=progress)


def _push_run(fix_run_id: int = 7) -> dict[str, Any]:
    return {"id": 8, "display_title": autofix_start.push_run_name(fix_run_id)}


def test_waits_for_the_push_run_github_starts(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], slept: list[float]
) -> None:
    fake = FakeGitHub(
        prs=[_pr(), _pr(head={"ref": "feature", "sha": "bbb", "repo": {"id": 1}})],
        fix_runs=[{"status": "in_progress"}, _done(7)],
        # The push run for another fix run doesn't count.
        push_lists=[[], [_push_run(6)], [_push_run(6), _push_run()]],
        push_runs=[{"status": "queued"}, _done(8, actor="github-actions[bot]")],
    )
    _install(monkeypatch, fake)
    progress = autofix_start.Progress()
    assert _run(progress) == 0
    assert progress.new_head == "bbb"
    captured = capsys.readouterr()
    # The command, not autofix(), prints the new head.
    assert captured.out == ""
    assert captured.err == (
        f"Started fix.yml on feature: {FIX_PAGE}\n"
        f"Waiting for fix-push.yml: {PUSH_PAGE}\n"
        "PR Fixes pushed its fixes to feature, which is now at bbb\n"
    )
    assert fake.posts() == [
        (
            "/actions/workflows/fix.yml/dispatches",
            {"ref": "feature", "return_run_details": True, "inputs": {"head-sha": "aaa", "pr-number": "5"}},
        )
    ]
    assert slept == [10, 10, 10, 10]


def test_nothing_to_fix(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], slept: list[float]
) -> None:
    fake = FakeGitHub(prs=[_pr()], fix_runs=[_done(7)], push_lists=[[_push_run()]], push_runs=[_done(8)])
    _install(monkeypatch, fake)
    progress = autofix_start.Progress()
    assert _run(progress) == 0
    assert progress.new_head is None
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err.endswith("PR Fixes found nothing to fix on feature at aaa\n")
    assert slept == []


def test_starts_the_push_run_for_a_fix_run_a_github_token_started(
    monkeypatch: pytest.MonkeyPatch, slept: list[float]
) -> None:
    fake = FakeGitHub(
        prs=[_pr()],
        fix_runs=[_done(7, actor="github-actions[bot]")],
        push_lists=[[]],
        push_runs=[_done(8)],
    )
    _install(monkeypatch, fake)
    assert _run() == 0
    # GitHub starts no push run for it, so this doesn't wait for one.
    assert PUSH_RUNS not in [url for _, url, _ in fake.calls]
    assert fake.posts()[1] == (
        "/actions/workflows/fix-push.yml/dispatches",
        {"ref": "main", "return_run_details": True, "inputs": {"run-id": "7"}},
    )
    assert slept == []


def test_starts_the_push_run_if_github_does_not(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], slept: list[float]
) -> None:
    fake = FakeGitHub(prs=[_pr()], fix_runs=[_done(7)], push_lists=[[]], push_runs=[_done(8)])
    _install(monkeypatch, fake)
    assert _run() == 0
    assert sum(slept) == autofix_start.PUSH_GRACE
    assert "GitHub didn't start fix-push.yml for run 7, so starting it here\n" in capsys.readouterr().err
    assert fake.posts()[1][0] == "/actions/workflows/fix-push.yml/dispatches"


@pytest.mark.parametrize(("report", "reported"), [("success", True), ("skipped", False)])
def test_failed_fix_run_still_goes_to_a_push_run(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    slept: list[float],
    report: str,
    reported: bool,
) -> None:
    fake = FakeGitHub(
        prs=[_pr()], fix_runs=[_done(7, "failure")], push_lists=[[_push_run()]], push_runs=[_done(8)], report=report
    )
    _install(monkeypatch, fake)
    progress = autofix_start.Progress()
    assert autofix_start.autofix("o/r", 5, "tok", interval=10, timeout=600, progress=progress) == 1
    assert capsys.readouterr().err == (
        f"Started fix.yml on feature: {FIX_PAGE}\n"
        f"fix.yml run 7 finished with conclusion failure, so it has nothing to push: {FIX_PAGE}\n"
        f"Waiting for fix-push.yml: {PUSH_PAGE}\n"
    )
    assert progress == autofix_start.Progress(fix_url=FIX_PAGE, push_url=PUSH_PAGE, reported=reported)


def test_starts_the_push_run_for_a_failed_fix_run_a_github_token_started(
    monkeypatch: pytest.MonkeyPatch, slept: list[float]
) -> None:
    fake = FakeGitHub(
        prs=[_pr()], fix_runs=[_done(7, "failure", actor="github-actions[bot]")], push_lists=[[]], push_runs=[_done(8)]
    )
    _install(monkeypatch, fake)
    assert _run() == 1
    assert fake.posts()[1] == (
        "/actions/workflows/fix-push.yml/dispatches",
        {"ref": "main", "return_run_details": True, "inputs": {"run-id": "7"}},
    )


@pytest.mark.parametrize(("report", "reported"), [("success", True), ("failure", False)])
def test_failed_push_run(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    slept: list[float],
    report: str,
    reported: bool,
) -> None:
    fake = FakeGitHub(
        prs=[_pr()], fix_runs=[_done(7)], push_lists=[[_push_run()]], push_runs=[_done(8, "failure")], report=report
    )
    _install(monkeypatch, fake)
    progress = autofix_start.Progress()
    assert autofix_start.autofix("o/r", 5, "tok", interval=10, timeout=600, progress=progress) == 1
    assert capsys.readouterr().err.endswith(
        f"fix-push.yml run 8 finished with conclusion failure, so the fixes may not have been pushed: {PUSH_PAGE}\n"
    )
    assert progress.reported is reported


@pytest.mark.parametrize(("report", "reported"), [("success", True), (None, False)])
def test_checks_the_report_job_when_waiting_for_the_push_run_fails(
    monkeypatch: pytest.MonkeyPatch, slept: list[float], report: str | None, reported: bool
) -> None:
    fake = FakeGitHub(prs=[_pr()], fix_runs=[_done(7)], push_lists=[[_push_run()]], push_runs=[], report=report)

    def request(method: str, url: str, token: str, *, json_body: object = None) -> Any:
        if url == PUSH_RUN:
            raise urllib.error.HTTPError(url, 502, "Bad Gateway", Message(), io.BytesIO(b"{}"))
        return fake.request(method, url, token, json_body=json_body)

    monkeypatch.setattr(github, "request", request)
    progress = autofix_start.Progress()
    with pytest.raises(urllib.error.HTTPError) as caught:
        autofix_start.autofix("o/r", 5, "tok", interval=10, timeout=600, progress=progress)
    caught.value.close()
    assert progress == autofix_start.Progress(fix_url=FIX_PAGE, push_url=PUSH_PAGE, reported=reported)


def test_a_failed_report_lookup_keeps_the_wait_error(monkeypatch: pytest.MonkeyPatch, slept: list[float]) -> None:
    fake = FakeGitHub(prs=[_pr()], fix_runs=[_done(7)], push_lists=[[_push_run()]], push_runs=[])

    def request(method: str, url: str, token: str, *, json_body: object = None) -> Any:
        if url in (PUSH_RUN, PUSH_JOBS):
            raise urllib.error.HTTPError(url, 502, "Bad Gateway", Message(), io.BytesIO(b"{}"))
        return fake.request(method, url, token, json_body=json_body)

    monkeypatch.setattr(github, "request", request)
    progress = autofix_start.Progress()
    with pytest.raises(urllib.error.HTTPError) as caught:
        autofix_start.autofix("o/r", 5, "tok", interval=10, timeout=600, progress=progress)
    caught.value.close()
    assert caught.value.filename == PUSH_RUN
    assert progress.reported is False


def test_reads_no_jobs_when_the_fixes_were_pushed(monkeypatch: pytest.MonkeyPatch, slept: list[float]) -> None:
    fake = FakeGitHub(prs=[_pr()], fix_runs=[_done(7)], push_lists=[[_push_run()]], push_runs=[_done(8)])
    _install(monkeypatch, fake)
    assert _run() == 0
    assert PUSH_JOBS not in [url for _, url, _ in fake.calls]


def test_reacts_to_the_comment_once_the_fix_run_starts(monkeypatch: pytest.MonkeyPatch, slept: list[float]) -> None:
    fake = FakeGitHub(prs=[_pr()], fix_runs=[_done(7)], push_lists=[[_push_run()]], push_runs=[_done(8)])
    _install(monkeypatch, fake)
    assert autofix_start.autofix("o/r", 5, "tok", interval=10, timeout=600, comment_id=99) == 0
    assert [url for url, _ in fake.posts()] == [
        "/actions/workflows/fix.yml/dispatches",
        "/issues/comments/99/reactions",
    ]
    assert fake.posts()[1][1] == {"content": "rocket"}


@pytest.mark.parametrize(("actions", "prefix"), [("true", "::warning::"), (None, "")])
def test_a_failed_reaction_only_warns(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    slept: list[float],
    actions: str | None,
    prefix: str,
) -> None:
    fake = FakeGitHub(prs=[_pr()], fix_runs=[_done(7)], push_lists=[[_push_run()]], push_runs=[_done(8)])

    def request(method: str, url: str, token: str, *, json_body: object = None) -> Any:
        if url == REACTIONS:
            raise urllib.error.HTTPError(url, 403, "Forbidden", Message(), io.BytesIO(b"{}"))
        return fake.request(method, url, token, json_body=json_body)

    monkeypatch.setattr(github, "request", request)
    if actions is not None:
        monkeypatch.setenv("GITHUB_ACTIONS", actions)
    assert autofix_start.autofix("o/r", 5, "tok", interval=10, timeout=600, comment_id=99) == 0
    assert f"{prefix}Couldn't react to comment 99: HTTP Error 403: Forbidden\n" in capsys.readouterr().err


def test_report() -> None:
    run = "https://github.com/o/r/actions/runs/1"
    assert autofix.report(autofix_start.Progress(), run) == f"/autofix [couldn't start PR Fixes]({run}).\n"
    assert autofix.report(autofix_start.Progress(fix_url=FIX_PAGE), run) == (
        f"/autofix started [PR Fixes]({FIX_PAGE}), but [couldn't start pushing its fixes]({run}).\n"
    )
    assert autofix.report(autofix_start.Progress(fix_url=FIX_PAGE, push_url=PUSH_PAGE), run) == (
        f"/autofix started [PR Fixes]({FIX_PAGE}), "
        f"but [PR Fixes Push]({PUSH_PAGE}) didn't report whether it pushed the fixes.\n"
    )
    assert autofix.report(autofix_start.Progress(fix_url=FIX_PAGE, push_url=PUSH_PAGE, reported=True), run) is None


def test_report_gives_the_reason_github_refused_a_run() -> None:
    run = "https://github.com/o/r/actions/runs/1"
    assert autofix.report(autofix_start.Progress(refused="HTTP 403: Resource not accessible"), run) == (
        f"/autofix [couldn't start PR Fixes]({run}), as GitHub refused:\n\n"
        "```\nHTTP 403: Resource not accessible\n```\n"
    )
    # A fence longer than any run of backticks in the reason.
    assert autofix.report(autofix_start.Progress(fix_url=FIX_PAGE, refused="a ```` b"), run) == (
        f"/autofix started [PR Fixes]({FIX_PAGE}), but [couldn't start pushing its fixes]({run}), "
        "as GitHub refused:\n\n`````\na ```` b\n`````\n"
    )


LOCKFILE_422 = (
    b'{"message": "Invalid Argument - failed to parse workflow: Invalid dependency lockfile '
    b'\\".github/workflows/actions.lock\\": workflow \\".github/workflows/fix.yml\\" references actions '
    b"not present in the lockfile: sjktools/repoutils@v0.5.1 Run 'gh actions-lock' to regenerate the lockfile.\", "
    b'"documentation_url": "https://docs.github.com/rest", "status": "422"}'
)
LOCKFILE_REASON = (
    "HTTP 422: Invalid Argument - failed to parse workflow: Invalid dependency lockfile "
    '".github/workflows/actions.lock": workflow ".github/workflows/fix.yml" references actions '
    "not present in the lockfile: sjktools/repoutils@v0.5.1 Run 'gh actions-lock' to regenerate the lockfile."
)


def test_command_line_explains_a_fix_run_refused_for_the_lockfile(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    run = _actions_env(monkeypatch)
    fake = FakeGitHub(prs=[_pr()], fix_runs=[], push_lists=[], push_runs=[], refused={"fix.yml": LOCKFILE_422})
    _install(monkeypatch, fake)
    report = tmp_path / "report.md"
    assert autofix.main(["5", "--comment-id", "99", "--report", str(report)]) == 1
    assert report.read_text() == (
        f"/autofix [couldn't start PR Fixes]({run}), as GitHub refused:\n\n```\n{LOCKFILE_REASON}\n```\n\n"
        + autofix_start.LOCKFILE_FIX
    )
    assert "gh actions-lock" in autofix_start.LOCKFILE_FIX
    assert capsys.readouterr().err == (
        f"::error::GitHub refused to start fix.yml on feature: {LOCKFILE_REASON}\n{autofix_start.LOCKFILE_FIX}\n"
    )
    # No run started, so nothing to react to.
    assert REACTIONS not in [url for _, url, _ in fake.calls]


def test_command_line_gives_the_reason_github_refused_the_push_run(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path, slept: list[float]
) -> None:
    run = _actions_env(monkeypatch)
    fake = FakeGitHub(
        prs=[_pr()],
        fix_runs=[_done(7, actor="github-actions[bot]")],
        push_lists=[],
        push_runs=[],
        refused={"fix-push.yml": b"not JSON\n"},
    )
    _install(monkeypatch, fake)
    report = tmp_path / "report.md"
    assert autofix.main(["5", "--report", str(report)]) == 1
    assert report.read_text() == (
        f"/autofix started [PR Fixes]({FIX_PAGE}), but [couldn't start pushing its fixes]({run}), "
        "as GitHub refused:\n\n```\nHTTP 422: not JSON\n```\n"
    )
    assert capsys.readouterr().err.endswith(
        "::error::GitHub refused to start fix-push.yml on main: HTTP 422: not JSON\n"
    )


@pytest.mark.parametrize(
    ("detail", "message"),
    [
        (
            '{"message": "Workflow does not have \'workflow_dispatch\' trigger"}',
            "Workflow does not have 'workflow_dispatch' trigger",
        ),
        ('{"message": ""}', '{"message": ""}'),
        ("[1]", "[1]"),
        (" plain \n", "plain"),
    ],
)
def test_api_message(detail: str, message: str) -> None:
    assert autofix_start._api_message(detail) == message  # pyright: ignore[reportPrivateUsage]


def test_find_push_run_reads_every_page_since_the_fix_run(monkeypatch: pytest.MonkeyPatch) -> None:
    since = f"{REPO}/actions/workflows/fix-push.yml/runs?created=%3E%3D2026-11-20T22%3A00%3A00Z&per_page=100"
    pages = {
        f"{since}&page=1": [{"id": n, "display_title": "other"} for n in range(autofix_runs.PER_PAGE)],
        f"{since}&page=2": [_push_run()],
    }

    def request(method: str, url: str, token: str) -> Any:
        return {"workflow_runs": pages[url]}

    monkeypatch.setattr(github, "request", request)
    assert autofix_start.find_push_run("o/r", "fix-push.yml", 7, "tok", "2026-11-20T22:00:00Z") == _push_run()
    pages[f"{since}&page=2"] = []
    assert autofix_start.find_push_run("o/r", "fix-push.yml", 7, "tok", "2026-11-20T22:00:00Z") is None


def test_starts_no_push_run_after_the_timeout(monkeypatch: pytest.MonkeyPatch, slept: list[float]) -> None:
    fake = FakeGitHub(prs=[_pr()], fix_runs=[_done(7)], push_lists=[[]], push_runs=[])
    _install(monkeypatch, fake)
    with pytest.raises(TimeoutError, match=re.escape("Gave up before starting fix-push.yml for run 7")):
        autofix_start.autofix("o/r", 5, "tok", interval=10, timeout=60)
    assert len(fake.posts()) == 1


def test_starts_no_push_run_if_the_timeout_passes_while_it_reads_the_default_branch(
    monkeypatch: pytest.MonkeyPatch, slept: list[float]
) -> None:
    fake = FakeGitHub(prs=[_pr()], fix_runs=[_done(7)], push_lists=[[]], push_runs=[])
    _install(monkeypatch, fake)

    def slow_default_branch(repo: str, token: str) -> str:
        # The deadline passes while it reads.
        monkeypatch.setattr(autofix_start, "monotonic", lambda: float("inf"))
        return "main"

    monkeypatch.setattr(workflow_summaries, "default_branch", slow_default_branch)
    with pytest.raises(TimeoutError, match=re.escape("Gave up before starting fix-push.yml for run 7")):
        autofix_start.autofix("o/r", 5, "tok", interval=10, timeout=600)
    assert len(fake.posts()) == 1


def test_times_out(monkeypatch: pytest.MonkeyPatch, slept: list[float]) -> None:
    fake = FakeGitHub(
        prs=[_pr()], fix_runs=[{"status": "in_progress", "html_url": FIX_PAGE}], push_lists=[[]], push_runs=[]
    )
    _install(monkeypatch, fake)
    with pytest.raises(TimeoutError, match="Run 7 hadn't finished after 600 seconds"):
        _run()


@pytest.mark.parametrize(
    ("pr", "message"),
    [
        (_pr(state="closed"), "Pull request #5 is not open"),
        (_pr(head={"ref": "feature", "sha": "aaa", "repo": {"id": 2}}), "is from a fork"),
        (_pr(head={"ref": "feature", "sha": "aaa", "repo": None}), "is from a fork"),
        (_pr(head={"ref": "main", "sha": "aaa", "repo": {"id": 1}}), "branch is main"),
    ],
)
def test_refuses_a_pr_it_cannot_push_to(monkeypatch: pytest.MonkeyPatch, pr: dict[str, object], message: str) -> None:
    fake = FakeGitHub(prs=[pr], fix_runs=[], push_lists=[], push_runs=[])
    _install(monkeypatch, fake)
    with pytest.raises(ValueError, match=message):
        _run()
    assert fake.posts() == []


def test_command_line(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    calls: list[tuple[Any, ...]] = []

    def fake_autofix(repo: str, pr: int, token: str, **options: Any) -> int:
        calls.append((repo, pr, token, options))
        return 0

    monkeypatch.setenv("GITHUB_TOKEN", "tok")
    monkeypatch.setattr(autofix_start, "autofix", fake_autofix)
    assert autofix.main(["5", "--repo", "o/r", "--timeout", "2", "--interval", "3", "--workflow", "f.yml"]) == 0
    assert calls == [
        (
            "o/r",
            5,
            "tok",
            {
                "workflow": "f.yml",
                "push_workflow": "fix-push.yml",
                "interval": 3.0,
                "timeout": 120.0,
                "comment_id": None,
                "progress": autofix_start.Progress(),
                "relock": None,
                "relocked_run": None,
            },
        )
    ]
    assert capsys.readouterr().out == ""


def test_command_line_prints_the_new_head(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    def fake_autofix(repo: str, pr: int, token: str, *, progress: autofix_start.Progress, **options: Any) -> int:
        progress.new_head = "bbb"
        return 0

    monkeypatch.setenv("GITHUB_TOKEN", "tok")
    monkeypatch.setattr(autofix_start, "autofix", fake_autofix)
    assert autofix.main(["5", "--repo", "o/r"]) == 0
    assert capsys.readouterr().out == "bbb\n"


def _actions_env(monkeypatch: pytest.MonkeyPatch) -> str:
    monkeypatch.setenv("GITHUB_TOKEN", "tok")
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    monkeypatch.setenv("GITHUB_SERVER_URL", "https://github.com")
    monkeypatch.setenv("GITHUB_REPOSITORY", "o/r")
    monkeypatch.setenv("GITHUB_RUN_ID", "1")
    return "https://github.com/o/r/actions/runs/1"


def test_command_line_writes_a_report_when_the_push_run_did_not(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path, slept: list[float]
) -> None:
    run = _actions_env(monkeypatch)
    fake = FakeGitHub(
        prs=[_pr()],
        fix_runs=[_done(7)],
        push_lists=[[_push_run()]],
        push_runs=[_done(8, "cancelled")],
        report="skipped",
    )
    _install(monkeypatch, fake)
    report = tmp_path / "report.md"
    assert autofix.main(["5", "--comment-id", "99", "--report", str(report)]) == 1
    assert report.read_text() == autofix.report(autofix_start.Progress(fix_url=FIX_PAGE, push_url=PUSH_PAGE), run)
    assert REACTIONS in [url for _, url, _ in fake.calls]


def test_command_line_writes_no_report_when_the_push_run_reported(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path, slept: list[float]
) -> None:
    _actions_env(monkeypatch)
    fake = FakeGitHub(prs=[_pr()], fix_runs=[_done(7, "failure")], push_lists=[[_push_run()]], push_runs=[_done(8)])
    _install(monkeypatch, fake)
    report = tmp_path / "report.md"
    assert autofix.main(["5", "--report", str(report)]) == 1
    assert not report.exists()
    assert capsys.readouterr().err.endswith(
        "The push run reported on the pull request, so there's nothing more to report.\n"
    )


def test_command_line_reports_a_pr_it_cannot_fix(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    run = _actions_env(monkeypatch)
    fake = FakeGitHub(prs=[_pr(state="closed")], fix_runs=[], push_lists=[], push_runs=[])
    _install(monkeypatch, fake)
    report = tmp_path / "report.md"
    assert autofix.main(["5", "--report", str(report)]) == 1
    assert report.read_text() == f"/autofix [couldn't start PR Fixes]({run}).\n"
    assert capsys.readouterr().err == "::error::Pull request #5 is not open.\n"


def test_command_line_report_needs_actions(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    monkeypatch.setenv("GITHUB_TOKEN", "tok")
    monkeypatch.delenv("GITHUB_SERVER_URL", raising=False)
    fake = FakeGitHub(prs=[_pr(state="closed")], fix_runs=[], push_lists=[], push_runs=[])
    _install(monkeypatch, fake)
    report = tmp_path / "report.md"
    assert autofix.main(["5", "--repo", "o/r", "--report", str(report)]) == 1
    assert not report.exists()
    assert capsys.readouterr().err.endswith("$GITHUB_SERVER_URL isn't set: run this in a GitHub Actions job.\n")


def test_command_line_reports_errors(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    def refuse(method: str, url: str, token: str, **kwargs: Any) -> Any:
        raise urllib.error.HTTPError(url, 404, "Not Found", Message(), io.BytesIO(b'{"message": "Not Found"}'))

    monkeypatch.setenv("GITHUB_TOKEN", "tok")
    monkeypatch.setattr(github, "request", refuse)
    assert autofix.main(["5", "--repo", "o/r"]) == 1
    assert capsys.readouterr().err == f'HTTP 404 from {REPO}/pulls/5:\n{{"message": "Not Found"}}\n'


def test_command_line_reports_a_timeout(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], slept: list[float]
) -> None:
    fake = FakeGitHub(
        prs=[_pr()], fix_runs=[{"status": "in_progress", "html_url": FIX_PAGE}], push_lists=[[]], push_runs=[]
    )
    _install(monkeypatch, fake)
    monkeypatch.setenv("GITHUB_TOKEN", "tok")
    assert autofix.main(["5", "--repo", "o/r", "--timeout", "1"]) == 1
    assert capsys.readouterr().err.endswith(f"Run 7 hadn't finished after 60 seconds: {FIX_PAGE}\n")


def test_command_line_reports_a_failed_gh(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    def fail(*args: str) -> str:
        raise subprocess.CalledProcessError(1, ["gh", *args], stderr="not logged in\n")

    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    monkeypatch.setattr(github, "gh_output", fail)
    assert autofix.main(["5", "--repo", "o/r"]) == 1
    assert capsys.readouterr().err == "gh auth token failed:\nnot logged in\n\n"


RELOCK_JOBS = f"{REPO}/actions/runs/3/jobs?per_page=100"
RELOCK_ARTIFACTS = f"{REPO}/actions/runs/3/artifacts?per_page=100&page=1"
RELOCK_PUSH_RUN = f"{REPO}/actions/runs/6"
RELOCK_PUSH_JOBS = f"{RELOCK_PUSH_RUN}/jobs?per_page=100"
RELOCK_PAGE = "https://github.com/o/r/actions/runs/3/job/30"
RELOCK_PUSH_PAGE = "https://github.com/o/r/actions/runs/6"


def _relocked(
    fake: FakeGitHub,
    *,
    conclusion: str = "success",
    fixes: bool = True,
    push: str = "success",
    report: str | None = "success",
) -> FakeGitHub:
    """fake, with run 3's relock job, and run 6 that pushes its commit."""
    fake.answers[RELOCK_JOBS] = [
        {"jobs": [{"name": "relock", "status": "completed", "conclusion": conclusion, "html_url": RELOCK_PAGE}]}
    ]
    fake.answers[RELOCK_ARTIFACTS] = [{"artifacts": [{"name": f"fixes-{'a' * 40}"}] if fixes else []}]
    fake.answers[RELOCK_PUSH_RUN] = [_done(6, push)]
    fake.answers[RELOCK_PUSH_JOBS] = [{"jobs": [{"name": "report", "conclusion": report}]}]
    return fake


def _moved(sha: str) -> dict[str, Any]:
    return _pr(head={"ref": "feature", "sha": sha, "repo": {"id": 1}})


def test_asks_for_a_relock_when_github_refuses_for_the_lockfile(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    _actions_env(monkeypatch)
    fake = FakeGitHub(prs=[_pr()], fix_runs=[], push_lists=[], push_runs=[], refused={"fix.yml": LOCKFILE_422})
    _install(monkeypatch, fake)
    output = tmp_path / "output"
    output.write_text("earlier=1\n")
    report = tmp_path / "report.md"
    assert autofix.main(["5", "--comment-id", "99", "--report", str(report), "--relock", str(output)]) == 0
    assert output.read_text() == "earlier=1\nrelock=true\nhead_sha=aaa\n"
    assert not report.exists()
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err.endswith("Relocking actions.lock on feature at aaa first.\n")


def _setup_failed_job(job_id: int = 70) -> dict[str, Any]:
    return {
        "id": job_id,
        "conclusion": "failure",
        "steps": [{"name": "Set up job", "conclusion": "failure"}],
    }


def test_asks_for_a_relock_when_fix_run_fails_at_set_up_job_on_missing_pin(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path, slept: list[float]
) -> None:
    _actions_env(monkeypatch)
    fake = FakeGitHub(
        prs=[_pr()],
        fix_runs=[_done(7, "failure", actor="github-actions[bot]")],
        push_lists=[],
        push_runs=[],
        fix_jobs=[_setup_failed_job(70)],
        job_logs={70: b"2026-12-09T08:00:00Z ##[error]lockfile missing pin for astral-sh/setup-uv@v10.4.1\r\n"},
    )
    _install(monkeypatch, fake)
    output = tmp_path / "output"
    output.write_text("earlier=1\n")
    report = tmp_path / "report.md"
    assert autofix.main(["5", "--comment-id", "99", "--report", str(report), "--relock", str(output)]) == 0
    assert output.read_text() == "earlier=1\nrelock=true\nhead_sha=aaa\n"
    assert not report.exists()
    assert [url for url, _ in fake.posts()] == [
        "/actions/workflows/fix.yml/dispatches",
        "/issues/comments/99/reactions",
    ]
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == (
        f"Started fix.yml on feature: {FIX_PAGE}\n"
        "fix.yml run 7 failed at Set up job: lockfile missing pin for astral-sh/setup-uv@v10.4.1\n"
        "Relocking actions.lock on feature at aaa first.\n"
    )


def test_does_not_relock_when_a_later_step_fails(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path, slept: list[float]
) -> None:
    _actions_env(monkeypatch)
    fake = FakeGitHub(
        prs=[_pr()],
        fix_runs=[_done(7, "failure", actor="github-actions[bot]")],
        push_lists=[],
        push_runs=[_done(8)],
        fix_jobs=[
            {
                "id": 70,
                "conclusion": "failure",
                "steps": [
                    {"name": "Set up job", "conclusion": "success"},
                    {"name": "Run fixes", "conclusion": "failure"},
                ],
            }
        ],
    )
    _install(monkeypatch, fake)
    output = tmp_path / "output"
    report = tmp_path / "report.md"
    assert autofix.main(["5", "--report", str(report), "--relock", str(output)]) == 1
    assert not output.exists()
    assert f"{REPO}/actions/jobs/70/logs" not in [url for _, url, _ in fake.calls]
    assert fake.posts()[1][0] == "/actions/workflows/fix-push.yml/dispatches"


def test_does_not_relock_when_set_up_job_fails_for_another_reason(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path, slept: list[float]
) -> None:
    _actions_env(monkeypatch)
    fake = FakeGitHub(
        prs=[_pr()],
        fix_runs=[_done(7, "failure", actor="github-actions[bot]")],
        push_lists=[],
        push_runs=[_done(8)],
        fix_jobs=[_setup_failed_job(70)],
        job_logs={70: b"2026-12-09T08:00:00Z ##[error]Unable to resolve action\n"},
    )
    _install(monkeypatch, fake)
    output = tmp_path / "output"
    report = tmp_path / "report.md"
    assert autofix.main(["5", "--report", str(report), "--relock", str(output)]) == 1
    assert not output.exists()
    assert fake.posts()[1][0] == "/actions/workflows/fix-push.yml/dispatches"


@pytest.mark.parametrize("conclusion", ["cancelled", "timed_out"])
def test_does_not_relock_on_non_failure_conclusion(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
    slept: list[float],
    conclusion: str,
) -> None:
    _actions_env(monkeypatch)
    fake = FakeGitHub(
        prs=[_pr()],
        fix_runs=[_done(7, conclusion, actor="github-actions[bot]")],
        push_lists=[],
        push_runs=[_done(8)],
    )
    _install(monkeypatch, fake)
    output = tmp_path / "output"
    report = tmp_path / "report.md"
    assert autofix.main(["5", "--report", str(report), "--relock", str(output)]) == 1
    assert not output.exists()
    assert FIX_JOBS not in [url for _, url, _ in fake.calls]
    assert fake.posts()[1][0] == "/actions/workflows/fix-push.yml/dispatches"


def test_does_not_relock_a_second_time_when_retry_fails_at_set_up_job(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path, slept: list[float]
) -> None:
    _actions_env(monkeypatch)
    fake = _relocked(
        FakeGitHub(
            prs=[_pr(), _moved("rrr")],
            fix_runs=[_done(7, "failure", actor="github-actions[bot]")],
            push_lists=[],
            push_runs=[_done(8)],
            push_ids=[6, 8],
            fix_jobs=[_setup_failed_job(70)],
            job_logs={70: b"##[error]lockfile missing pin for astral-sh/setup-uv@v10.4.1\n"},
        )
    )
    _install(monkeypatch, fake)
    report = tmp_path / "report.md"
    assert autofix.main(["5", "--report", str(report), "--relocked", "3"]) == 1
    err = capsys.readouterr().err
    assert (
        "fix.yml run 7 failed at Set up job: lockfile missing pin for astral-sh/setup-uv@v10.4.1\n"
        + autofix_start.SETUP_LOCKFILE_FIX
    ) in err
    assert "Relocking" not in err
    assert [url for url, _ in fake.posts()] == [
        "/actions/workflows/fix-push.yml/dispatches",
        "/actions/workflows/fix.yml/dispatches",
        "/actions/workflows/fix-push.yml/dispatches",
    ]


def test_warns_and_reports_when_reading_fix_run_jobs_fails(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path, slept: list[float]
) -> None:
    _actions_env(monkeypatch)
    fake = FakeGitHub(
        prs=[_pr()],
        fix_runs=[_done(7, "failure", actor="github-actions[bot]")],
        push_lists=[],
        push_runs=[_done(8)],
    )
    err_body = io.BytesIO(b"{}")

    def request(method: str, url: str, token: str, *, json_body: object = None) -> Any:
        if url == FIX_JOBS:
            raise urllib.error.HTTPError(url, 502, "Bad Gateway", Message(), err_body)
        return fake.request(method, url, token, json_body=json_body)

    monkeypatch.setattr(github, "request", request)
    monkeypatch.setattr(github, "request_bytes", fake.request_bytes)
    output = tmp_path / "output"
    report = tmp_path / "report.md"
    assert autofix.main(["5", "--report", str(report), "--relock", str(output)]) == 1
    assert err_body.closed
    assert not output.exists()
    assert "::warning::Couldn't read jobs for run 7: HTTP Error 502: Bad Gateway\n" in capsys.readouterr().err
    assert fake.posts()[1][0] == "/actions/workflows/fix-push.yml/dispatches"


def test_warns_and_reports_when_reading_job_log_fails(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path, slept: list[float]
) -> None:
    _actions_env(monkeypatch)
    err_body = io.BytesIO(b"")
    fake = FakeGitHub(
        prs=[_pr()],
        fix_runs=[_done(7, "failure", actor="github-actions[bot]")],
        push_lists=[],
        push_runs=[_done(8)],
        fix_jobs=[_setup_failed_job(70)],
        job_logs={70: urllib.error.HTTPError(f"{REPO}/actions/jobs/70/logs", 410, "Gone", Message(), err_body)},
    )
    _install(monkeypatch, fake)
    output = tmp_path / "output"
    report = tmp_path / "report.md"
    assert autofix.main(["5", "--report", str(report), "--relock", str(output)]) == 1
    assert err_body.closed
    assert not output.exists()
    assert "::warning::Couldn't read log for job 70 of run 7: HTTP Error 410: Gone\n" in capsys.readouterr().err
    assert fake.posts()[1][0] == "/actions/workflows/fix-push.yml/dispatches"


def test_checks_multiple_jobs_for_set_up_job_lockfile_error(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path, slept: list[float]
) -> None:
    _actions_env(monkeypatch)
    fake = FakeGitHub(
        prs=[_pr()],
        fix_runs=[_done(7, "failure", actor="github-actions[bot]")],
        push_lists=[],
        push_runs=[],
        fix_jobs=[
            {"id": 70, "conclusion": "success", "steps": [{"name": "Set up job", "conclusion": "success"}]},
            _setup_failed_job(71),
            _setup_failed_job(72),
        ],
        job_logs={
            71: OSError("temporary network error"),
            72: b"##[error]lockfile missing pin for actions/checkout@v7.0.1\n",
        },
    )
    _install(monkeypatch, fake)
    output = tmp_path / "output"
    report = tmp_path / "report.md"
    assert autofix.main(["5", "--report", str(report), "--relock", str(output)]) == 0
    assert output.read_text() == "relock=true\nhead_sha=aaa\n"
    assert not report.exists()
    err = capsys.readouterr().err
    assert "::warning::Couldn't read log for job 71 of run 7: temporary network error\n" in err
    assert "fix.yml run 7 failed at Set up job: lockfile missing pin for actions/checkout@v7.0.1\n" in err


def test_reports_another_refusal_even_with_relock(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    run = _actions_env(monkeypatch)
    fake = FakeGitHub(prs=[_pr()], fix_runs=[], push_lists=[], push_runs=[], refused={"fix.yml": b"nope"})
    _install(monkeypatch, fake)
    output = tmp_path / "output"
    report = tmp_path / "report.md"
    assert autofix.main(["5", "--report", str(report), "--relock", str(output)]) == 1
    assert not output.exists()
    assert (
        report.read_text()
        == f"/autofix [couldn't start PR Fixes]({run}), as GitHub refused:\n\n```\nHTTP 422: nope\n```\n"
    )


def test_relock_output_refuses_a_line_break(tmp_path: Path) -> None:
    write = autofix._file_output(tmp_path / "output")  # pyright: ignore[reportPrivateUsage]
    with pytest.raises(ValueError, match="head_sha's value has a line break in it"):
        write("head_sha", "a\nrelock=false")


def test_relock_and_relocked_are_exclusive(capsys: pytest.CaptureFixture[str], tmp_path: Path) -> None:
    with pytest.raises(SystemExit) as exit_info:
        autofix.main(["5", "--relock", str(tmp_path / "output"), "--relocked", "3"])
    assert exit_info.value.code == 2
    assert "not allowed with argument" in capsys.readouterr().err


def test_pushes_the_relock_then_runs_pr_fixes(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], slept: list[float]
) -> None:
    fake = _relocked(
        FakeGitHub(
            prs=[_pr(), _moved("rrr")],
            fix_runs=[_done(7, actor="github-actions[bot]")],
            push_lists=[],
            push_runs=[_done(8)],
            push_ids=[6, 8],
        )
    )
    _install(monkeypatch, fake)
    progress = autofix_start.Progress()
    assert autofix_start.autofix("o/r", 5, "tok", interval=10, timeout=600, relocked_run=3, progress=progress) == 0
    # PR Fixes found nothing more, but the relock moved the branch on.
    assert progress.new_head == "rrr"
    captured = capsys.readouterr()
    assert captured.err == (
        f"Waiting for fix-push.yml to push the relocked actions.lock: {RELOCK_PUSH_PAGE}\n"
        f"Started fix.yml on feature: {FIX_PAGE}\n"
        f"Waiting for fix-push.yml: {PUSH_PAGE}\n"
        "PR Fixes found nothing to fix on feature at rrr\n"
    )
    assert fake.posts() == [
        (
            "/actions/workflows/fix-push.yml/dispatches",
            {"ref": "main", "return_run_details": True, "inputs": {"run-id": "3"}},
        ),
        (
            "/actions/workflows/fix.yml/dispatches",
            {"ref": "feature", "return_run_details": True, "inputs": {"head-sha": "rrr", "pr-number": "5"}},
        ),
        (
            "/actions/workflows/fix-push.yml/dispatches",
            {"ref": "main", "return_run_details": True, "inputs": {"run-id": "7"}},
        ),
    ]


@pytest.mark.parametrize(
    ("conclusion", "fixes", "note"),
    [
        ("failure", True, f"/autofix tried to relock `actions.lock` first, but [that failed]({RELOCK_PAGE}).\n"),
        (
            "success",
            False,
            f"/autofix tried to relock `actions.lock` first, but [that changed nothing]({RELOCK_PAGE}).\n",
        ),
    ],
)
def test_reports_a_relock_that_pushed_nothing(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
    conclusion: str,
    fixes: bool,
    note: str,
) -> None:
    run = _actions_env(monkeypatch)
    fake = _relocked(
        FakeGitHub(prs=[_pr()], fix_runs=[], push_lists=[], push_runs=[], refused={"fix.yml": LOCKFILE_422}),
        conclusion=conclusion,
        fixes=fixes,
    )
    _install(monkeypatch, fake)
    report = tmp_path / "report.md"
    assert autofix.main(["5", "--report", str(report), "--relocked", "3"]) == 1
    assert report.read_text() == (
        f"/autofix [couldn't start PR Fixes]({run}), as GitHub refused:\n\n```\n{LOCKFILE_REASON}\n```\n\n"
        + autofix_start.LOCKFILE_FIX
        + "\n"
        + note
    )
    # Nothing pushed, so the PR Fixes run starts on the same head, and GitHub refuses it again.
    assert [url for url, _ in fake.posts()] == ["/actions/workflows/fix.yml/dispatches"]


def test_reports_a_relock_and_a_second_refusal(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path, slept: list[float]
) -> None:
    run = _actions_env(monkeypatch)
    fake = _relocked(
        FakeGitHub(
            prs=[_pr(), _moved("rrr")], fix_runs=[], push_lists=[], push_runs=[], refused={"fix.yml": LOCKFILE_422}
        ),
    )
    fake.push_ids = [6]
    _install(monkeypatch, fake)
    report = tmp_path / "report.md"
    assert autofix.main(["5", "--report", str(report), "--relocked", "3"]) == 1
    assert report.read_text() == (
        f"/autofix [couldn't start PR Fixes]({run}), as GitHub refused:\n\n```\n{LOCKFILE_REASON}\n```\n\n"
        + autofix_start.LOCKFILE_FIX
        + f"\n/autofix relocked `actions.lock` first, and [pushed it]({RELOCK_PUSH_PAGE}).\n"
    )


@pytest.mark.parametrize("report_job", ["success", "skipped"])
def test_a_relock_that_was_not_pushed(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
    slept: list[float],
    report_job: str,
) -> None:
    _actions_env(monkeypatch)
    fake = _relocked(
        FakeGitHub(prs=[_pr()], fix_runs=[], push_lists=[], push_runs=[], push_ids=[6]),
        push="failure",
        report=report_job,
    )
    _install(monkeypatch, fake)
    report = tmp_path / "report.md"
    assert autofix.main(["5", "--report", str(report), "--relocked", "3"]) == 1
    if report_job == "success":
        # PR Fixes Push said so on the PR.
        assert not report.exists()
    else:
        assert report.read_text() == (
            f"/autofix [relocked `actions.lock`]({RELOCK_PAGE}), "
            f"but [PR Fixes Push]({RELOCK_PUSH_PAGE}) didn't report whether it pushed it.\n"
        )
    assert "so the relocked actions.lock may not have been pushed" in capsys.readouterr().err
    assert [url for url, _ in fake.posts()] == ["/actions/workflows/fix-push.yml/dispatches"]


def test_reports_a_relock_it_could_not_start_pushing(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    run = _actions_env(monkeypatch)
    fake = _relocked(FakeGitHub(prs=[_pr()], fix_runs=[], push_lists=[], push_runs=[], refused={"fix-push.yml": b"no"}))
    _install(monkeypatch, fake)
    report = tmp_path / "report.md"
    assert autofix.main(["5", "--report", str(report), "--relocked", "3"]) == 1
    assert report.read_text() == (
        f"/autofix [relocked `actions.lock`]({RELOCK_PAGE}), but [couldn't start pushing it]({run}), "
        "as GitHub refused:\n\n```\nHTTP 422: no\n```\n"
    )


def test_merge_subcommand_needs_no_github_env(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[str, tuple[str, ...]]] = []

    def fake_merge(base_ref: str, *, allow_conflict_paths: tuple[str, ...] = ()) -> None:
        calls.append((base_ref, tuple(allow_conflict_paths)))

    monkeypatch.setattr(autofix_merge, "merge", fake_merge)
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    monkeypatch.delenv("GITHUB_REPOSITORY", raising=False)
    # Must not invoke gh either.
    monkeypatch.setattr(github, "gh_output", lambda *a, **kw: pytest.fail("gh should not be called"))

    assert autofix.main(["merge", "origin/main"]) == 0
    assert calls == [("origin/main", autofix_merge.DEFAULT_ALLOW_CONFLICT_PATHS)]

    calls.clear()
    assert autofix.main(["merge", "origin/main", "--allow-conflict-path", "uv.lock"]) == 0
    assert calls == [("origin/main", ("uv.lock",))]


def test_merge_subcommand_formats_error_as_annotation(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def fail_merge(base_ref: str, *, allow_conflict_paths: tuple[str, ...] = ()) -> None:
        raise RuntimeError(f"conflict with {base_ref}")

    monkeypatch.setattr(autofix_merge, "merge", fail_merge)
    assert autofix.main(["merge", "origin/main"]) == 1
    assert capsys.readouterr().err == "::error::conflict with origin/main\n"
