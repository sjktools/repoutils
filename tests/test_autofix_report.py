import pytest

from repoutils.autofix_report import push_report
from repoutils.commands import autofix

FIX = "https://github.com/o/r/actions/runs/1"
RUN = "https://github.com/o/r/actions/runs/2"


@pytest.mark.parametrize(
    ("kind", "conclusion", "resolve", "push", "text"),
    [
        ("fix", "failure", "success", "skipped", f"PR Fixes [failed]({FIX}) on abc, so nothing was pushed."),
        ("fix", "timed_out", "success", "skipped", f"PR Fixes [failed]({FIX}) on abc, so nothing was pushed."),
        ("fix", "success", "success", "success", f"PR Fixes [pushed its fixes]({RUN}) on top of abc."),
        ("fix", "success", "success", "skipped", f"PR Fixes [found nothing to fix]({FIX}) on abc."),
        ("fix", "success", "success", "failure", f"PR Fixes ran on abc, but [didn't push its fixes]({RUN})."),
        ("fix", "success", "failure", "skipped", f"PR Fixes ran on abc, but [didn't push its fixes]({RUN})."),
        (
            "relock",
            "failure",
            "success",
            "skipped",
            f"/autofix [couldn't relock actions.lock]({FIX}) on abc, so nothing was pushed.",
        ),
        (
            "relock",
            "success",
            "success",
            "skipped",
            f"/autofix [relocked actions.lock]({FIX}) on abc, but that changed nothing.",
        ),
        (
            "relock",
            "success",
            "success",
            "failure",
            f"/autofix relocked actions.lock on abc, but [didn't push it]({RUN}).",
        ),
        (
            "relock",
            "success",
            "failure",
            "skipped",
            f"/autofix relocked actions.lock on abc, but [didn't push it]({RUN}).",
        ),
    ],
)
def test_push_report(kind: str, conclusion: str, resolve: str, push: str, text: str) -> None:
    report = push_report(
        kind=kind,
        start_sha="abc",
        fix_conclusion=conclusion,
        fix_url=FIX,
        resolve_result=resolve,
        push_result=push,
        run_url=RUN,
    )
    assert report == text + "\n"


def test_push_report_refuses_an_unknown_kind() -> None:
    with pytest.raises(ValueError, match="kind"):
        push_report(
            kind="other",
            start_sha="abc",
            fix_conclusion="success",
            fix_url=FIX,
            resolve_result="success",
            push_result="success",
            run_url=RUN,
        )


def _args(number: str) -> list[str]:
    return [
        "report",
        "--kind",
        "fix",
        "--number",
        number,
        "--branch",
        "topic",
        "--start-sha",
        "abc",
        "--fix-conclusion",
        "success",
        "--fix-url",
        FIX,
        "--resolve-result",
        "success",
        "--push-result",
        "success",
        "--run-url",
        RUN,
    ]


def test_command_prints_the_report(capsys: pytest.CaptureFixture[str]) -> None:
    assert autofix.main(_args("7")) == 0
    assert capsys.readouterr().out == f"PR Fixes [pushed its fixes]({RUN}) on top of abc.\n"


def test_command_fails_without_a_number(capsys: pytest.CaptureFixture[str]) -> None:
    assert autofix.main(_args("")) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == "::error::Couldn't tell which pull request to report to on branch topic.\n"
