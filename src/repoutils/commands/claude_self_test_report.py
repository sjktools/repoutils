"""Prints the report of a Claude workflow's self-test, from Claude Code's output.

A self-test of ``claude.yml`` or ``claude-code-review.yml`` ends with Claude's
report, which the workflow posts on the pull request. This command reads the
report from claude-code-action's execution file, the JSON list of messages
that Claude Code gave, and prints it under a ``### Self-test of <workflow>``
heading. If the file holds no report, as when Claude Code failed before it
gave one, it prints that Claude gave no report, with a link to the run. The
``claude-self-test-report`` action runs this command, so a repoutils upgrade
brings its changes along with the action's.

The workflows run it with the runner's own ``python3``, before anything is
installed, so it must run on the Ubuntu runner image's Python as well as ours.
"""

import argparse
import json
from pathlib import Path

from repoutils.commands.claude_self_test_prompt import WORKFLOWS
from repoutils.docstrings import summary


def claude_result(execution_file: str) -> str:
    """The result of the last result message in execution_file, or "" if there is none.

    The file may be missing or not hold what Claude Code writes, if Claude Code
    failed, so anything but a list of messages with a result counts as no
    result rather than as an error.
    """
    if not execution_file:
        return ""
    try:
        messages = json.loads(Path(execution_file).read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, ValueError):
        return ""
    if not isinstance(messages, list):
        return ""
    results = [m for m in messages if isinstance(m, dict) and m.get("type") == "result"]
    if not results:
        return ""
    result = results[-1].get("result")
    return result if isinstance(result, str) else ""


def report(workflow: str, execution_file: str, run_url: str) -> str:
    """The self-test report of workflow, from execution_file, linking to run_url if it holds none."""
    result = (
        claude_result(execution_file).strip("\n") or f"Claude produced no report. See the [workflow run]({run_url})."
    )
    return f"### Self-test of {workflow}\n\n{result}\n"


def main(workflow: str, execution_file: str, run_url: str) -> int:
    print(report(workflow, execution_file, run_url), end="")
    return 0


def run(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(prog="repoutils claude-self-test-report", description=summary(__doc__))
    parser.add_argument("--workflow", required=True, choices=sorted(WORKFLOWS), help="the workflow's file name")
    parser.add_argument(
        "--execution-file",
        required=True,
        help="claude-code-action's execution_file output, or empty if the action gave none",
    )
    parser.add_argument("--run-url", required=True, help="the URL of the workflow run, linked if there is no report")
    args = parser.parse_args(argv)
    return main(args.workflow, args.execution_file, args.run_url)
