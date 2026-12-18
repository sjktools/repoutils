from typing import Any

import pytest

from repoutils import github, pr_checks

# They serve check runs as REST JSON.
pytestmark = pytest.mark.usefixtures("rest_check_runs")


def run(name: str, status: str = "completed", run_id: int = 1) -> dict[str, Any]:
    return {
        "id": run_id,
        "name": name,
        "status": status,
        "conclusion": "success" if status == "completed" else None,
        "app": {"id": 1},
    }


class Clock:
    def __init__(self, monkeypatch: pytest.MonkeyPatch, polls: list[list[dict[str, Any]]]) -> None:
        self.now = 0.0
        self.slept: list[float] = []
        self.polls = polls
        self.reads = 0
        monkeypatch.setattr(pr_checks, "sleep", self.sleep)
        monkeypatch.setattr(pr_checks, "monotonic", lambda: self.now)
        monkeypatch.setattr(github, "request", self.request)

    def sleep(self, seconds: float) -> None:
        self.slept.append(seconds)
        self.now += seconds

    def request(self, method: str, url: str, token: str) -> Any:
        if "/check-runs?" in url:
            self.reads += 1
            return {"check_runs": self.polls[min(self.reads - 1, len(self.polls) - 1)]}
        return {"statuses": []}


def settle(head: Any = lambda: "c", **options: Any) -> pr_checks.Outcome:
    defaults: dict[str, Any] = {"required": [], "expected": set(), "interval": 10, "quiet": 25, "deadline": 100}
    return pr_checks.settle("o/r", "tok", "c", head, **(defaults | options))


def test_waits_out_the_quiet_period_after_the_last_new_check(monkeypatch: pytest.MonkeyPatch) -> None:
    clock = Clock(monkeypatch, [[run("a")], [run("a"), run("b", run_id=2)]])
    outcome = settle()
    assert [c.name for c in outcome.checks] == ["a", "b"]
    assert not outcome.timed_out
    # b appeared at 10, so it waits until 35, and no longer than the quiet period needs.
    assert clock.slept == [10, 10, 10, 5]


def test_says_it_waited_for_any_check_to_start(monkeypatch: pytest.MonkeyPatch) -> None:
    Clock(monkeypatch, [[]])
    assert settle().waiting == ["any check to start"]


def test_says_it_waited_for_the_quiet_period(monkeypatch: pytest.MonkeyPatch) -> None:
    Clock(monkeypatch, [[run("a")]])
    assert settle(quiet=500).waiting == ["500 seconds with no new check"]


def test_waits_for_required_and_expected_checks(monkeypatch: pytest.MonkeyPatch) -> None:
    Clock(monkeypatch, [[run("a", "queued")]])
    outcome = settle(required=[pr_checks.Required("r", None)], expected={"e", "a"})
    assert outcome.waiting == ["r", "e", "a"]


def test_raises_if_the_head_moves(monkeypatch: pytest.MonkeyPatch) -> None:
    Clock(monkeypatch, [[run("a")]])
    with pytest.raises(pr_checks.HeadChanged, match="the head moved from c to d"):
        settle(lambda: "d")


def test_waits_for_a_check_unless_none_are_allowed(monkeypatch: pytest.MonkeyPatch) -> None:
    clock = Clock(monkeypatch, [[]])
    assert settle(allow_none=True).waiting == []
    # The quiet period only.
    assert clock.slept == [10, 10, 5]


def test_counts_the_quiet_period_from_when_github_says_a_check_finished(monkeypatch: pytest.MonkeyPatch) -> None:
    # It finished 20 seconds before the first read.
    finished = run("a") | {"started_at": "2026-01-01T00:00:00Z", "completed_at": "2026-01-01T00:01:00Z"}
    clock = Clock(monkeypatch, [[finished]])
    monkeypatch.setattr(pr_checks, "time", lambda: 1767225680.0)
    assert settle().waiting == []
    assert clock.slept == [5]


def test_a_check_finishing_restarts_the_quiet_period(monkeypatch: pytest.MonkeyPatch) -> None:
    clock = Clock(monkeypatch, [[run("a", "in_progress")], [run("a", "in_progress")], [run("a")]])
    assert settle().waiting == []
    # It finished at 20, so it waits until 45.
    assert clock.slept == [10, 10, 10, 10, 5]


def test_reads_when_each_check_started_or_finished(monkeypatch: pytest.MonkeyPatch) -> None:
    started = run("a", "in_progress") | {"started_at": "2026-01-01T00:00:00Z", "completed_at": None}
    finished = run("b") | {"started_at": "2026-01-01T00:00:00Z", "completed_at": "2026-01-01T00:01:00+00:00"}

    def request(method: str, url: str, token: str) -> Any:
        if "/check-runs?" in url:
            return {"check_runs": [started, finished]}
        return {"statuses": [{"context": "c", "state": "success", "id": 3, "created_at": "2026-01-01T00:02:00Z"}]}

    monkeypatch.setattr(github, "request", request)
    assert [c.since for c in pr_checks.checks("o/r", "tok", "c")] == [1767225600.0, 1767225660.0, 1767225720.0]


def test_event_suites_filters_by_event_and_reads_every_page(monkeypatch: pytest.MonkeyPatch) -> None:
    urls: list[str] = []
    page1 = [{"event": "push", "check_suite_id": i} for i in range(99)] + [
        {"event": "workflow_dispatch", "check_suite_id": 200}
    ]
    page2 = [
        {"event": "schedule", "check_suite_id": 201},
        {"event": "schedule", "check_suite_id": None},
        {"event": "pull_request", "check_suite_id": 202},
    ]

    def request(method: str, url: str, token: str) -> Any:
        urls.append(url)
        return {"workflow_runs": page1 if "&page=1" in url else page2}

    monkeypatch.setattr(github, "request", request)
    assert pr_checks.event_suites("o/r", "tok", "abc", {"workflow_dispatch", "schedule"}) == {200, 201}
    assert urls == [
        f"{github.API_URL}/repos/o/r/actions/runs?head_sha=abc&per_page=100&page=1",
        f"{github.API_URL}/repos/o/r/actions/runs?head_sha=abc&per_page=100&page=2",
    ]


def test_checks_ignores_given_suites_and_keeps_others(monkeypatch: pytest.MonkeyPatch) -> None:
    check_runs = [
        run("a", run_id=1) | {"check_suite": {"id": 10}},
        run("b", run_id=2) | {"check_suite": {"id": 20}},
        run("c", run_id=3) | {"check_suite": {"id": 30}},
        run("d", run_id=4),
    ]

    def request(method: str, url: str, token: str) -> Any:
        if "/check-runs?" in url:
            return {"check_runs": check_runs}
        return {"statuses": [{"context": "s", "state": "success", "id": 5}]}

    monkeypatch.setattr(github, "request", request)
    found = pr_checks.checks("o/r", "tok", "c", ignore_suites={10, 20})
    assert [c.name for c in found] == ["c", "d", "s"]


def test_checks_ignores_workflow_runs_with_given_events(monkeypatch: pytest.MonkeyPatch) -> None:
    urls: list[str] = []
    check_runs = [
        run("ci", run_id=1) | {"check_suite": {"id": 1}},
        run("manual-fail", run_id=2) | {"conclusion": "failure", "check_suite": {"id": 2}},
        run("sched-pending", "in_progress", run_id=3) | {"conclusion": None, "check_suite": {"id": 3}},
        run("other-app", run_id=4) | {"app": {"id": 999}, "check_suite": {"id": 4}},
    ]
    workflow_runs = [
        {"event": "push", "check_suite_id": 1},
        {"event": "workflow_dispatch", "check_suite_id": 2},
        {"event": "schedule", "check_suite_id": 3},
    ]

    def request(method: str, url: str, token: str) -> Any:
        urls.append(url)
        if "/check-runs?" in url:
            return {"check_runs": check_runs}
        if "/actions/runs?" in url:
            return {"workflow_runs": workflow_runs}
        return {"statuses": [{"context": "status-check", "state": "failure", "id": 5}]}

    monkeypatch.setattr(github, "request", request)
    found = pr_checks.checks("o/r", "tok", "c", ignore_events={"workflow_dispatch", "schedule"})
    assert [c.name for c in found] == ["ci", "other-app", "status-check"]
    # /check-runs is read before /actions/runs so a run started between the two isn't left unignored.
    assert "/check-runs?" in urls[0]
    assert "/actions/runs?" in urls[1]


def test_checks_skips_workflow_runs_lookup_when_not_needed(monkeypatch: pytest.MonkeyPatch) -> None:
    def request(method: str, url: str, token: str) -> Any:
        if "/actions/runs?" in url:
            raise AssertionError("should not read workflow runs")
        if "/check-runs?" in url:
            return {"check_runs": check_runs}
        return {"statuses": []}

    monkeypatch.setattr(github, "request", request)
    check_runs = [run("a")]
    assert [c.name for c in pr_checks.checks("o/r", "tok", "c")] == ["a"]
    check_runs = []
    assert pr_checks.checks("o/r", "tok", "c", ignore_events={"workflow_dispatch"}) == []


def test_settle_ignores_runs_that_start_while_polling(monkeypatch: pytest.MonkeyPatch) -> None:
    ignored = run("follow-up", "in_progress", run_id=2) | {"conclusion": None, "check_suite": {"id": 99}}
    polls = [[run("ci") | {"check_suite": {"id": 1}}], [run("ci") | {"check_suite": {"id": 1}}, ignored]]
    clock = Clock(monkeypatch, polls)
    real = clock.request

    def request(method: str, url: str, token: str) -> Any:
        if "/actions/runs?" in url:
            return {"workflow_runs": [{"event": "workflow_run", "check_suite_id": 99}]}
        return real(method, url, token)

    monkeypatch.setattr(github, "request", request)
    outcome = settle(ignore_events={"workflow_run"})
    assert [c.name for c in outcome.checks] == ["ci"]
    assert not outcome.timed_out
    # The ignored run on poll 2 didn't restart the quiet period.
    assert clock.slept == [10, 10, 5]


def test_event_suites_matches_workflow_path_prefixes(monkeypatch: pytest.MonkeyPatch) -> None:
    runs = [
        {"event": "dynamic", "path": "dynamic/dependabot/dependabot-updates", "check_suite_id": 1},
        {"event": "dynamic", "path": "dynamic/dependabot/update-graph", "check_suite_id": 2},
        {"event": "dynamic", "path": "dynamic/github-code-scanning/codeql", "check_suite_id": 3},
        {"event": "push", "path": ".github/workflows/ci.yml", "check_suite_id": 4},
        {"event": "schedule", "check_suite_id": 5},
    ]

    def request(method: str, url: str, token: str) -> Any:
        return {"workflow_runs": runs}

    monkeypatch.setattr(github, "request", request)
    assert pr_checks.event_suites("o/r", "tok", "abc", {"schedule"}, ("dynamic/dependabot/",)) == {1, 2, 5}
    assert pr_checks.event_suites("o/r", "tok", "abc", (), ("dynamic/dependabot/",)) == {1, 2}


def test_checks_reads_workflow_runs_for_ignore_paths_alone(monkeypatch: pytest.MonkeyPatch) -> None:
    check_runs = [
        run("ci", run_id=1) | {"check_suite": {"id": 1}},
        run("dependabot", run_id=2) | {"conclusion": "failure", "check_suite": {"id": 2}},
    ]

    def request(method: str, url: str, token: str) -> Any:
        if "/check-runs?" in url:
            return {"check_runs": check_runs}
        if "/actions/runs?" in url:
            return {"workflow_runs": [{"event": "dynamic", "path": "dynamic/dependabot/x", "check_suite_id": 2}]}
        return {"statuses": []}

    monkeypatch.setattr(github, "request", request)
    found = pr_checks.checks("o/r", "tok", "c", ignore_paths=("dynamic/dependabot/",))
    assert [c.name for c in found] == ["ci"]


def test_treats_a_check_run_with_a_conclusion_as_finished(monkeypatch: pytest.MonkeyPatch) -> None:
    passed = run("passed", "in_progress", run_id=1) | {
        "conclusion": "success",
        "started_at": "2026-01-01T00:00:00Z",
        "completed_at": "2026-01-01T00:01:00Z",
    }
    failed = run("failed", "in_progress", run_id=2) | {"conclusion": "failure"}
    empty = run("empty", "in_progress", run_id=3) | {"conclusion": ""}
    completed_none = run("done-none", "completed", run_id=4) | {"conclusion": None}

    def request(method: str, url: str, token: str) -> Any:
        if "/check-runs?" in url:
            return {"check_runs": [passed, failed, empty, completed_none]}
        return {"statuses": []}

    monkeypatch.setattr(github, "request", request)
    found = pr_checks.checks("o/r", "tok", "c")
    assert [(c.name, c.state, c.detail, c.since) for c in found] == [
        ("passed", "passed", "success", 1767225660.0),
        ("failed", "failed", "failure", None),
        ("empty", "pending", "in_progress", None),
        ("done-none", "failed", "None", None),
    ]


def test_settle_finishes_when_a_concluded_check_is_stuck_in_progress(monkeypatch: pytest.MonkeyPatch) -> None:
    stuck = run("secrets-export", "in_progress") | {
        "conclusion": "success",
        "started_at": "2026-01-01T00:00:00Z",
        "completed_at": "2026-01-01T00:01:00Z",
    }
    clock = Clock(monkeypatch, [[stuck]])
    monkeypatch.setattr(pr_checks, "time", lambda: 1767225680.0)
    outcome = settle(required=[pr_checks.Required("secrets-export", 1)])
    assert not outcome.timed_out
    assert outcome.failed == []
    assert clock.slept == [5]


def test_check_runs_reads_every_page_of_the_rollup(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[dict[str, Any]] = []
    first = {"__typename": "CheckRun", "databaseId": 1, "name": "a"}
    second = {"__typename": "CheckRun", "databaseId": 2, "name": "b"}
    pages = {
        None: {"pageInfo": {"hasNextPage": True, "endCursor": "x"}, "nodes": [first, {"__typename": "StatusContext"}]},
        "x": {"pageInfo": {"hasNextPage": False, "endCursor": None}, "nodes": [None, second]},
    }

    def graphql(query: str, variables: dict[str, Any], token: str) -> dict[str, Any]:
        assert query == pr_checks.ROLLUP_QUERY
        calls.append(dict(variables))
        contexts = pages[variables["after"]]
        return {"repository": {"object": {"statusCheckRollup": {"contexts": contexts}}}}

    monkeypatch.setattr(github, "graphql", graphql)
    # Commit statuses come from the REST API, so the rollup's are left out.
    assert pr_checks.check_runs("o/r", "tok", "abc") == [first, second]
    assert calls == [
        {"owner": "o", "name": "r", "sha": "abc", "after": None},
        {"owner": "o", "name": "r", "sha": "abc", "after": "x"},
    ]


@pytest.mark.parametrize("commit", [None, {}, {"statusCheckRollup": None}])
def test_check_runs_of_a_commit_with_no_rollup(monkeypatch: pytest.MonkeyPatch, commit: dict[str, None] | None) -> None:
    monkeypatch.setattr(github, "graphql", lambda query, variables, token: {"repository": {"object": commit}})
    assert pr_checks.check_runs("o/r", "tok", "abc") == []


def test_checks_reads_graphql_check_runs(monkeypatch: pytest.MonkeyPatch) -> None:
    node = {
        "__typename": "CheckRun",
        "databaseId": 7,
        "name": "test",
        "status": "COMPLETED",
        "conclusion": "FAILURE",
        "startedAt": "2026-01-01T00:00:00Z",
        "completedAt": "2026-01-01T00:01:00Z",
        "detailsUrl": None,
        "url": "https://github.com/o/r/runs/7",
        "checkSuite": {"databaseId": 70, "app": {"databaseId": 15368}},
    }
    contexts = {"pageInfo": {"hasNextPage": False, "endCursor": None}, "nodes": [node]}
    monkeypatch.setattr(
        github,
        "graphql",
        lambda query, variables, token: {"repository": {"object": {"statusCheckRollup": {"contexts": contexts}}}},
    )
    monkeypatch.setattr(github, "request", lambda method, url, token: {"statuses": []})
    assert pr_checks.checks("o/r", "tok", "abc") == [
        pr_checks.Check("test", 15368, "failed", "failure", "https://github.com/o/r/runs/7", 7, 1767225660.0)
    ]


def test_check_runs_keeps_the_latest_attempt_of_each_check(monkeypatch: pytest.MonkeyPatch) -> None:
    def node(
        run_id: int, name: str, event: str = "pull_request", workflow: str = "CI", app: int = 15368
    ) -> dict[str, Any]:
        suite = {"app": {"databaseId": app}, "workflowRun": {"event": event, "workflow": {"name": workflow}}}
        return {"__typename": "CheckRun", "databaseId": run_id, "name": name, "checkSuite": suite}

    nodes = [
        node(1, "test"),
        node(2, "test"),
        # A re-run has a higher ID, even before it starts, whatever order the rollup lists them in.
        node(6, "lint"),
        node(5, "lint"),
        # The same name from another event, workflow or app is another check.
        node(3, "test", event="pull_request_review"),
        node(4, "test", workflow="Other"),
        node(7, "cubic", app=1),
        {"__typename": "CheckRun", "databaseId": 8, "name": "cubic", "checkSuite": {"app": {"databaseId": 2}}},
    ]
    contexts = {"pageInfo": {"hasNextPage": False, "endCursor": None}, "nodes": nodes}
    monkeypatch.setattr(
        github,
        "graphql",
        lambda query, variables, token: {"repository": {"object": {"statusCheckRollup": {"contexts": contexts}}}},
    )
    assert [n["databaseId"] for n in pr_checks.check_runs("o/r", "tok", "abc")] == [2, 6, 3, 4, 7, 8]
