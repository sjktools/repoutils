from pathlib import Path
from typing import Any

import pytest

from repoutils import issue_agent
from repoutils.commands import agy_sandbox


@pytest.fixture(autouse=True)
def _no_microsandbox_version(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep a machine's own microsandbox version out of the commands that tests expect."""
    monkeypatch.delenv(agy_sandbox.MSB_VERSION_ENV_VAR, raising=False)


PLAN_MODEL = issue_agent.AgyModel("gemini-test", "Gemini Test")


@pytest.fixture
def plan_model_asks(monkeypatch: pytest.MonkeyPatch) -> list[bool]:
    """Route ``run_antigravity_result`` through ``run_antigravity``, which most
    plan-issue and implement-issue tests patch, naming ``PLAN_MODEL`` when asked.

    Returns the list of each call's ``ask_model``."""
    original_run = issue_agent.run_antigravity
    original_result = issue_agent.run_antigravity_result
    asks: list[bool] = []

    def result(repo_dir: Path, prompt: str, *, ask_model: bool = True, **kw: Any) -> issue_agent.AgyRun:
        asks.append(ask_model)
        if issue_agent.run_antigravity is original_run:
            # Unpatched: run the real code, which would otherwise call back into this function.
            return original_result(repo_dir, prompt, ask_model=ask_model, **kw)
        response = issue_agent.run_antigravity(repo_dir, prompt, **kw)
        return issue_agent.AgyRun(response, PLAN_MODEL if ask_model else None)

    monkeypatch.setattr(issue_agent, "run_antigravity_result", result)
    return asks
