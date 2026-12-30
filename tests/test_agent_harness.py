"""Tests for repoutils.agent_harness."""

import argparse
import re

import pytest

from repoutils import agent_harness


def test_harness_table_and_cli_choices() -> None:
    parser = argparse.ArgumentParser()
    agent_harness.add_harness_argument(parser)
    harness_action = next(action for action in parser._actions if action.dest == "harness")
    assert harness_action.choices == tuple(agent_harness.HARNESSES)
    assert harness_action.default == agent_harness.DEFAULT_HARNESS
    for name, spec in agent_harness.HARNESSES.items():
        assert agent_harness.harness_spec(name) is spec
    with pytest.raises(ValueError, match="Unknown harness: 'unknown'"):
        agent_harness.harness_spec("unknown")


def test_validate_harness_rejects_empty_agy_cmd_for_codex() -> None:
    args = argparse.Namespace(
        harness="codex", sandbox=False, dangerously_skip_permissions=False, agy_cmd="", effort=None
    )
    with pytest.raises(ValueError, match=re.escape("--harness codex cannot be combined with --agy-cmd.")):
        agent_harness.validate_harness(args)


_IMPLEMENT_NOTE = " Say in the description which tests and checks you couldn't run, rather than claiming they pass."


@pytest.mark.parametrize(
    ("harness", "read_only", "isolate", "expected"),
    [
        ("agy", True, False, ""),
        ("agy", False, False, ""),
        ("agy", True, True, ""),
        ("agy", False, True, ""),
        ("codex", True, False, agent_harness.codex_sandbox_note(read_only=True)),
        ("codex", False, False, agent_harness.codex_sandbox_note(read_only=False) + _IMPLEMENT_NOTE),
        ("codex", True, True, ""),
        ("codex", False, True, _IMPLEMENT_NOTE),
        ("claude", True, True, ""),
        ("claude", False, True, _IMPLEMENT_NOTE),
    ],
)
def test_sandbox_note(harness: str, read_only: bool, isolate: bool, expected: str) -> None:
    assert agent_harness.sandbox_note(harness, read_only=read_only, isolate=isolate) == expected


@pytest.mark.parametrize(
    ("isolate", "github_token", "says"),
    [
        (False, False, ""),
        (True, True, "Its token works only for `api.github.com`"),
        (True, False, "There is no GitHub token here"),
    ],
)
def test_github_note(isolate: bool, github_token: bool, says: str) -> None:
    note = agent_harness.github_note(isolate=isolate, github_token=github_token, report_in="the plan")
    assert "use `gh` (such as `gh issue view`" in note
    assert "Use `gh` only to read" in note
    assert note.endswith("say so in the plan rather than guess what it says.")
    assert ("token" in note) == bool(says)
    assert says in note


def _token_args(*argv: str) -> argparse.Namespace:
    parser = argparse.ArgumentParser()
    parser.add_argument("--isolate", action="store_true")
    parser.add_argument("--include-untrusted", action="store_true")
    agent_harness.add_github_token_argument(parser)
    return parser.parse_args(list(argv))


@pytest.mark.parametrize(
    ("argv", "expected"),
    [
        (["--isolate"], "tok"),
        ([], None),
        (["--isolate", "--no-github-token"], None),
        # Untrusted text could steer the agent to write to GitHub with it.
        (["--isolate", "--include-untrusted"], None),
    ],
)
def test_vm_github_token(argv: list[str], expected: str | None) -> None:
    args = _token_args(*argv)
    agent_harness.validate_github_token_args(args)
    assert agent_harness.vm_github_token(args, "tok") == expected


def test_vm_github_token_without_an_include_untrusted_option() -> None:
    assert agent_harness.vm_github_token(argparse.Namespace(isolate=True, no_github_token=False), "tok") == "tok"


def test_no_github_token_needs_isolate() -> None:
    with pytest.raises(ValueError, match="--no-github-token needs --isolate"):
        agent_harness.validate_github_token_args(_token_args("--no-github-token"))
