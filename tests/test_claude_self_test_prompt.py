import re
from pathlib import Path

import pytest

from repoutils.commands.claude_self_test_prompt import WORKFLOWS, prompt, run


@pytest.mark.parametrize("workflow", sorted(WORKFLOWS))
def test_prompt_names_workflow_pr_and_base(workflow: str) -> None:
    text = prompt(workflow, 42, "develop")
    assert text.startswith("This is a self-test, not a normal ")
    assert "Pull request #42\n" in text
    assert f"changes .github/workflows/{workflow}, and" in text
    assert f"1. Read the PR's copy of .github/workflows/{workflow}. " in text
    assert ".github/actions/claude-code/action.yml" in text
    assert "`Bash(git diff:*)`, `Bash(git log:*)` and\n   `Bash(git show:*)`." in text
    assert "`git diff --stat origin/develop...HEAD`" in text
    assert "issue 94008" in text
    assert "A `uses:` value that starts with `$/`" in text
    assert "{" not in text
    assert text.endswith("fail or skipped, then any problems found.\n")


def test_claude_prompt() -> None:
    text = prompt("claude.yml", 1, "main")
    assert text.startswith("This is a self-test, not a normal request.")
    assert 'A normal run does what an "@claude" comment on an issue or PR asks.\n' in text
    assert "check that your\nenvironment works as the workflow intends:\n" in text
    assert 'stop a normal "@claude" run working.' in text


def test_review_prompt() -> None:
    text = prompt("claude-code-review.yml", 1, "main")
    assert text.startswith("This is a self-test, not a normal review.")
    assert 'A normal run reviews a PR when someone comments "@claude review" on it.\n' in text
    assert "check that your\nenvironment lets you do a review, as the workflow intends:\n" in text
    assert "stop a normal review working." in text


def test_run_prints_prompt(capsys: pytest.CaptureFixture[str]) -> None:
    assert run(["--workflow", "claude.yml", "--pr", "7", "--base-ref", "main"]) == 0
    assert capsys.readouterr().out == prompt("claude.yml", 7, "main")


@pytest.mark.parametrize(
    "argv",
    [
        ["--workflow", "ci.yml", "--pr", "7", "--base-ref", "main"],
        ["--workflow", "claude.yml", "--pr", "seven", "--base-ref", "main"],
        ["--workflow", "claude.yml", "--pr", "7"],
    ],
)
def test_run_rejects_bad_arguments(argv: list[str]) -> None:
    with pytest.raises(SystemExit) as excinfo:
        run(argv)
    assert excinfo.value.code == 2


def test_prompt_names_the_patterns_the_action_allows() -> None:
    action = (Path(__file__).parent.parent / ".github" / "actions" / "claude-code" / "action.yml").read_text(
        encoding="utf-8"
    )
    allowed = re.search(r"--allowedTools \"([^\"]*)\"", action)
    assert allowed is not None
    text = " ".join(prompt("claude.yml", 1, "main").split())
    patterns = [f"`{pattern}`" for pattern in allowed.group(1).split(",")]
    assert f"{', '.join(patterns[:-1])} and {patterns[-1]}." in text
