from pathlib import Path
from typing import Any

import pytest

from repoutils import agent_harness, github, issue_agent, pr_checks, sandbox_volume
from repoutils.commands import agy_sandbox


@pytest.fixture(autouse=True)
def _no_microsandbox_version(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep a machine's own microsandbox version out of the commands that tests expect."""
    monkeypatch.delenv(agy_sandbox.MSB_VERSION_ENV_VAR, raising=False)


@pytest.fixture(autouse=True)
def _no_cached_gh_token() -> None:
    """Make each test ask gh for its token afresh, as tests fake gh differently."""
    github._gh_token.cache_clear()  # pyright: ignore[reportPrivateUsage]


@pytest.fixture(autouse=True)
def _locks_in_tmp(monkeypatch: pytest.MonkeyPatch, tmp_path_factory: pytest.TempPathFactory) -> None:
    """Keep the microsandbox volume locks out of the user's own cache."""
    locks = tmp_path_factory.mktemp("locks")
    monkeypatch.setattr(sandbox_volume, "lock_path", lambda volume: locks / f"{volume}.lock")


PLAN_MODEL = agent_harness.AgentModel("gemini-test", "Gemini Test")


@pytest.fixture
def plan_model_asks(monkeypatch: pytest.MonkeyPatch) -> list[bool]:
    """Route ``run_agent_result`` through ``run_agent``, which most
    plan-issue and implement-issue tests patch, naming ``PLAN_MODEL`` when asked.

    Returns the list of each call's ``ask_model``."""
    original_run = issue_agent.run_agent
    original_result = issue_agent.run_agent_result
    asks: list[bool] = []

    def result(repo_dir: Path, prompt: str, *, ask_model: bool = True, **kw: Any) -> agent_harness.AgentRun:
        asks.append(ask_model)
        if issue_agent.run_agent is original_run:
            # Unpatched: run the real code, which would otherwise call back into this function.
            return original_result(repo_dir, prompt, ask_model=ask_model, **kw)
        response = issue_agent.run_agent(repo_dir, prompt, **kw)
        return agent_harness.AgentRun(response, PLAN_MODEL if ask_model else None)

    monkeypatch.setattr(issue_agent, "run_agent_result", result)
    return asks


def _check_run_node(run: dict[str, Any]) -> dict[str, Any]:
    """A REST check run as the GraphQL CheckRun node of a status check rollup."""
    return {
        "__typename": "CheckRun",
        "databaseId": run["id"],
        "name": run["name"],
        "status": str(run.get("status") or "").upper() or None,
        "conclusion": None if run.get("conclusion") is None else str(run["conclusion"]).upper(),
        "startedAt": run.get("started_at"),
        "completedAt": run.get("completed_at"),
        "detailsUrl": run.get("html_url"),
        "url": None,
        "checkSuite": {
            "databaseId": (run.get("check_suite") or {}).get("id"),
            "app": {"databaseId": (run.get("app") or {}).get("id")},
        },
    }


@pytest.fixture
def rest_check_runs(monkeypatch: pytest.MonkeyPatch) -> None:
    """Answer pr_checks' status check rollup query with the check runs that
    a test's fake of github.request serves for a commit's REST check-runs
    URL, a page of 100 for each page of the query, so a fake can keep
    serving check runs as REST JSON."""
    real = github.graphql

    def graphql(query: str, variables: dict[str, Any], token: str) -> dict[str, Any]:
        if query != pr_checks.ROLLUP_QUERY:
            return real(query, variables, token)
        page = int(variables["after"] or 1)
        repo = f"{variables['owner']}/{variables['name']}"
        url = f"{github.API_URL}/repos/{repo}/commits/{variables['sha']}/check-runs?per_page=100&page={page}"
        runs: list[dict[str, Any]] = github.request("GET", url, token)["check_runs"]
        contexts = {
            "pageInfo": {"hasNextPage": len(runs) == 100, "endCursor": str(page + 1)},
            "nodes": [_check_run_node(r) for r in runs],
        }
        return {"repository": {"object": {"statusCheckRollup": {"contexts": contexts}}}}

    monkeypatch.setattr(github, "graphql", graphql)
