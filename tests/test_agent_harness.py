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
