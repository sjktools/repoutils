import json
from pathlib import Path

import pytest

from repoutils.commands.claude_self_test_report import claude_result, report, run

RUN_URL = "https://github.com/o/r/actions/runs/1"
NO_REPORT = f"Claude produced no report. See the [workflow run]({RUN_URL})."


def write(tmp_path: Path, messages: object) -> str:
    file = tmp_path / "execution.json"
    file.write_text(json.dumps(messages), encoding="utf-8")
    return str(file)


def test_last_result_wins(tmp_path: Path) -> None:
    file = write(
        tmp_path,
        [
            {"type": "result", "result": "first"},
            {"type": "assistant", "result": "not a result"},
            {"type": "result", "result": "| Check | Result |\n| --- | --- |\n"},
            {"type": "user"},
        ],
    )
    assert claude_result(file) == "| Check | Result |\n| --- | --- |\n"
    assert report("claude.yml", file, RUN_URL) == "### Self-test of claude.yml\n\n| Check | Result |\n| --- | --- |\n"


@pytest.mark.parametrize(
    "messages",
    [
        [],
        [{"type": "assistant"}],
        [{"type": "result"}],
        [{"type": "result", "result": None}],
        [{"type": "result", "result": ""}],
        [{"type": "result", "result": "\n"}],
        [{"type": "result", "result": " \r\n\t"}],
        [{"type": "result", "result": "report"}, {"type": "result", "result": 3}],
        ["result", 1],
        {"type": "result", "result": "not in a list"},
    ],
)
def test_no_result(tmp_path: Path, messages: object) -> None:
    file = write(tmp_path, messages)
    assert (
        report("claude-code-review.yml", file, RUN_URL) == f"### Self-test of claude-code-review.yml\n\n{NO_REPORT}\n"
    )


def test_unreadable_files(tmp_path: Path) -> None:
    assert claude_result("") == ""
    assert claude_result(str(tmp_path / "missing.json")) == ""
    assert claude_result(str(tmp_path)) == ""
    (tmp_path / "bad.json").write_text("[{", encoding="utf-8")
    assert claude_result(str(tmp_path / "bad.json")) == ""
    (tmp_path / "binary.json").write_bytes(b"\xff\xfe[")
    assert claude_result(str(tmp_path / "binary.json")) == ""


def test_run_prints_report(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    file = write(tmp_path, [{"type": "result", "result": "\nAll passed. \r\n\n"}])
    argv = ["--workflow", "claude.yml", "--execution-file", file, "--run-url", RUN_URL]
    assert run(argv) == 0
    assert capsys.readouterr().out == "### Self-test of claude.yml\n\nAll passed.\n"


def test_run_with_no_execution_file(capsys: pytest.CaptureFixture[str]) -> None:
    assert run(["--workflow=claude.yml", "--execution-file=", f"--run-url={RUN_URL}"]) == 0
    assert capsys.readouterr().out == f"### Self-test of claude.yml\n\n{NO_REPORT}\n"


def test_run_refuses_unknown_workflow() -> None:
    with pytest.raises(SystemExit) as exit_info:
        run(["--workflow", "ci.yml", "--execution-file", "", "--run-url", RUN_URL])
    assert exit_info.value.code == 2
