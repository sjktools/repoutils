"""Checks that this repository's autofix workflows give the run names that
autofix_runs parses or builds, and declare the inputs that autofix_start
starts them with, as a mismatch would otherwise show only on a live /autofix."""

import re
from pathlib import Path
from typing import Any

import pytest

from repoutils import autofix_runs, autofix_start, block_yaml

WORKFLOWS = Path(__file__).resolve().parent.parent / ".github/workflows"

# The tokens of the GitHub Actions expressions the run names use: a string,
# &&, ||, a parenthesis, a comma, or a name such as format or inputs.pr-number.
_TOKEN = re.compile(r"\s*(?:('(?:[^']|'')*')|(&&|\|\||[(),])|([A-Za-z_][\w.-]*))")
_EXPRESSION = re.compile(r"\$\{\{(.*?)\}\}")


class _Expression:
    """Evaluates the part of the GitHub Actions expression syntax that the run
    names use: strings, context names, format(), && and ||. A name that isn't
    in the context is null, which is falsy and formats as an empty string, as
    in GitHub Actions."""

    def __init__(self, text: str, context: dict[str, str]) -> None:
        self.tokens: list[tuple[str, str]] = []
        position = 0
        while text[position:].strip():
            match = _TOKEN.match(text, position)
            assert match is not None, f"can't read {text[position:]!r}"
            string, operator, name = match.groups()
            if string is not None:
                self.tokens.append(("string", string[1:-1].replace("''", "'")))
            elif operator is not None:
                self.tokens.append(("operator", operator))
            else:
                self.tokens.append(("name", name))
            position = match.end()
        self.context = context

    def evaluate(self) -> str:
        value = self._or()
        assert not self.tokens, f"unexpected {self.tokens}"
        return value

    def _take(self, operator: str) -> bool:
        if self.tokens and self.tokens[0] == ("operator", operator):
            self.tokens.pop(0)
            return True
        return False

    def _or(self) -> str:
        value = self._and()
        while self._take("||"):
            right = self._and()
            value = value or right
        return value

    def _and(self) -> str:
        value = self._atom()
        while self._take("&&"):
            right = self._atom()
            value = right if value else value
        return value

    def _atom(self) -> str:
        kind, text = self.tokens.pop(0)
        if kind == "string":
            return text
        assert kind == "name", f"unexpected {text}"
        if text != "format":
            return self.context.get(text, "")
        assert self._take("("), "format without ("
        arguments = [self._or()]
        while self._take(","):
            arguments.append(self._or())
        assert self._take(")"), "format without )"
        template, *values = arguments
        return re.sub(r"\{(\d+)\}", lambda m: values[int(m.group(1))], template)


def render(text: str, context: dict[str, str]) -> str:
    """text with each ${{ }} expression in it evaluated in context."""
    return _EXPRESSION.sub(lambda m: _Expression(m.group(1), context).evaluate(), text)


def workflow(name: str) -> dict[str, Any]:
    parsed = block_yaml.parse((WORKFLOWS / name).read_text(encoding="utf-8"))
    assert isinstance(parsed, dict)
    return parsed


def run_name(name: str, context: dict[str, str]) -> str:
    template = workflow(name)["run-name"]
    assert isinstance(template, str)
    return render(template, context)


def inputs_context(inputs: dict[str, str]) -> dict[str, str]:
    return {f"inputs.{key}": value for key, value in inputs.items()}


@pytest.mark.parametrize(
    ("text", "context", "expected"),
    [
        ("a ${{ x }} b", {"x": "1"}, "a 1 b"),
        ("${{ x }}", {}, ""),
        ("${{ x && 'y' || 'z' }}", {"x": "1"}, "y"),
        ("${{ x && 'y' || 'z' }}", {}, "z"),
        ("${{ x || y }}", {"y": "2"}, "2"),
        ("${{ format('{1}-{0}', 'a', 'b') }}", {}, "b-a"),
        ("${{ 'it''s' }}", {}, "it's"),
    ],
)
def test_render(text: str, context: dict[str, str], expected: str) -> None:
    assert render(text, context) == expected


def test_fix_run_name_with_pr_number() -> None:
    name = run_name(autofix_runs.FIX_WORKFLOW, inputs_context(autofix_start.fix_inputs("0" * 40, 7)))
    assert autofix_runs.fix_run_pr(name) == 7


@pytest.mark.parametrize("inputs", [{}, {"pr-number": ""}])
def test_fix_run_name_without_pr_number(inputs: dict[str, str]) -> None:
    # As when someone starts PR Fixes from the Actions tab, leaving pr-number empty.
    name = run_name(autofix_runs.FIX_WORKFLOW, inputs_context(inputs))
    assert name == autofix_runs.FIX_RUN_NAME
    assert autofix_runs.fix_run_pr(name) is None


def test_relock_run_name() -> None:
    name = run_name(autofix_runs.RELOCK_WORKFLOW, {"github.event.issue.number": "7"})
    assert autofix_runs.relock_run_pr(name) == 7


@pytest.mark.parametrize(
    "context",
    [
        # GitHub started it after a PR Fixes run.
        {"github.event.workflow_run.id": "123"},
        # autofix_start started it.
        inputs_context(autofix_start.push_inputs(123)),
    ],
)
def test_push_run_name(context: dict[str, str]) -> None:
    assert run_name(autofix_runs.PUSH_WORKFLOW, context) == autofix_runs.push_run_name(123)


@pytest.mark.parametrize(
    ("name", "inputs"),
    [
        (autofix_runs.FIX_WORKFLOW, autofix_start.fix_inputs("0" * 40, 7)),
        (autofix_runs.PUSH_WORKFLOW, autofix_start.push_inputs(123)),
    ],
)
def test_dispatch_inputs(name: str, inputs: dict[str, str]) -> None:
    declared = workflow(name)["on"]["workflow_dispatch"]["inputs"]
    assert isinstance(declared, dict)
    assert set(inputs) <= set(declared)
    required = {key for key, spec in declared.items() if isinstance(spec, dict) and spec.get("required") == "true"}
    assert required <= set(inputs)
