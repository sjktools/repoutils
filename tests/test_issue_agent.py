"""Tests for repoutils.issue_agent."""

import argparse
import errno
import itertools
import json
import subprocess
import time
from pathlib import Path
from typing import Any

import pytest

from repoutils import github, issue_agent
from repoutils.commands import agy_sandbox


class FakePopen:
    """Minimal stand-in for subprocess.Popen in run_agent tests."""

    def __init__(
        self,
        lines: list[str],
        *,
        returncode: int = 0,
        raise_during_iter: BaseException | None = None,
        timeout_on_terminate: bool = False,
    ) -> None:
        self._lines = lines
        self._returncode = returncode
        self._raise_during_iter = raise_during_iter
        self._timeout_on_terminate = timeout_on_terminate
        self.stdout: Any = self._iter_lines()
        self.terminated = False
        self.killed = False
        self._running = True

    def _iter_lines(self) -> Any:
        yield from self._lines
        if self._raise_during_iter is not None:
            raise self._raise_during_iter

    def __enter__(self) -> "FakePopen":
        return self

    def __exit__(self, *args: object) -> None:
        return None

    def poll(self) -> int | None:
        return None if self._running else self._returncode

    def terminate(self) -> None:
        self.terminated = True

    def kill(self) -> None:
        self.killed = True
        self._running = False

    def wait(self, timeout: float | None = None) -> int:
        if timeout is not None and self._timeout_on_terminate and not self.killed:
            raise subprocess.TimeoutExpired(["agy"], timeout)
        self._running = False
        return self._returncode


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("https://github.com/owner/repo/issues/42", ("owner/repo", 42)),
        ("http://www.github.com/owner/repo/issues/7/", ("owner/repo", 7)),
        ("  https://GitHub.com/owner/repo/issues/123  ", ("owner/repo", 123)),
        ("https://github.com/my-org/.github/issues/9", ("my-org/.github", 9)),
    ],
)
def test_parse_issue_url_valid(url: str, expected: tuple[str, int]) -> None:
    assert issue_agent.parse_issue_url(url) == expected


@pytest.mark.parametrize(
    "url",
    [
        "https://gitlab.com/owner/repo/issues/1",
        "ftp://github.com/owner/repo/issues/1",
        "https://github.com/owner/repo/pull/1",
        "https://github.com/owner/repo/issues/abc",
        "https://github.com/-owner/repo/issues/1",
        "https://github.com/owner/./issues/1",
        "https://github.com/owner/../issues/1",
        "not-a-url",
    ],
)
def test_parse_issue_url_invalid(url: str) -> None:
    with pytest.raises(ValueError):
        issue_agent.parse_issue_url(url)


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("https://github.com/owner/repo/pull/42", ("owner/repo", 42)),
        ("http://www.github.com/owner/repo/pull/7/", ("owner/repo", 7)),
        ("  https://GitHub.com/owner/repo/pull/123/files  ", ("owner/repo", 123)),
        ("https://github.com/owner/repo/pull/123/commits/", ("owner/repo", 123)),
        ("https://github.com/owner/repo/pull/123/checks", ("owner/repo", 123)),
        ("https://github.com/my-org/.github/pull/9", ("my-org/.github", 9)),
    ],
)
def test_parse_pr_url_valid(url: str, expected: tuple[str, int]) -> None:
    assert issue_agent.parse_pr_url(url) == expected


@pytest.mark.parametrize(
    "url",
    [
        "https://gitlab.com/owner/repo/pull/1",
        "ftp://github.com/owner/repo/pull/1",
        "https://github.com/owner/repo/issues/1",
        "https://github.com/owner/repo/pull/abc",
        "https://github.com/owner/repo/pull/1/other",
        "https://github.com/-owner/repo/pull/1",
        "https://github.com/owner/./pull/1",
        "https://github.com/owner/../pull/1",
        "not-a-url",
    ],
)
def test_parse_pr_url_invalid(url: str) -> None:
    with pytest.raises(ValueError):
        issue_agent.parse_pr_url(url)


def test_run_cmd_errors(monkeypatch: pytest.MonkeyPatch) -> None:
    def raise_missing(*args: Any, **kwargs: Any) -> Any:
        raise FileNotFoundError("nope")

    monkeypatch.setattr(subprocess, "run", raise_missing)
    with pytest.raises(RuntimeError, match="Required executable not found: gh"):
        issue_agent.run_cmd(["gh", "repo", "clone"])

    def raise_stderr(*args: Any, **kwargs: Any) -> Any:
        raise subprocess.CalledProcessError(2, ["gh", "has space"], output="out", stderr="bad err")

    monkeypatch.setattr(subprocess, "run", raise_stderr)
    with pytest.raises(RuntimeError, match="Command failed: gh 'has space'\nbad err"):
        issue_agent.run_cmd(["gh", "has space"])

    def raise_stdout_only(*args: Any, **kwargs: Any) -> Any:
        raise subprocess.CalledProcessError(3, ["gh"], output="from stdout", stderr="")

    monkeypatch.setattr(subprocess, "run", raise_stdout_only)
    with pytest.raises(RuntimeError, match="from stdout"):
        issue_agent.run_cmd(["gh"])

    def raise_empty(*args: Any, **kwargs: Any) -> Any:
        raise subprocess.CalledProcessError(4, ["gh"], output="", stderr="")

    monkeypatch.setattr(subprocess, "run", raise_empty)
    with pytest.raises(RuntimeError, match="exit code 4"):
        issue_agent.run_cmd(["gh"])


def test_fetch_open_issue_paginates_comments(monkeypatch: pytest.MonkeyPatch) -> None:
    page1 = [{"id": i, "body": f"c{i}", "user": {"login": "u"}, "created_at": "2026-01-01"} for i in range(100)]
    page2 = [{"id": 100, "body": "last", "user": {"login": "u"}, "created_at": "2026-01-02"}]

    def fake_request(method: str, url: str, token: str, **kwargs: Any) -> Any:
        assert method == "GET"
        assert token == "tok"
        if url.endswith("/issues/5"):
            return {"number": 5, "title": "Bug", "state": "open", "html_url": "https://github.com/o/r/issues/5"}
        if url.endswith("&page=1"):
            return page1
        if url.endswith("&page=2"):
            return page2
        raise AssertionError(url)

    monkeypatch.setattr(github, "request", fake_request)
    issue, comments = issue_agent.fetch_open_issue("o/r", 5, "tok")
    assert issue["number"] == 5
    assert len(comments) == 101


def test_fetch_open_issue_rejects_closed(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(github, "request", lambda *a, **kw: {"number": 5, "state": "closed"})
    with pytest.raises(RuntimeError, match="not open"):
        issue_agent.fetch_open_issue("o/r", 5, "tok")


def test_fetch_open_issue_rejects_pull_request(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        github,
        "request",
        lambda *a, **kw: {"number": 5, "state": "open", "pull_request": {"url": "https://api.github.com/..."}},
    )
    with pytest.raises(RuntimeError, match="pull request, not an issue"):
        issue_agent.fetch_open_issue("o/r", 5, "tok")


def test_format_issue_context_filters_marker_and_handles_missing_fields() -> None:
    issue = {"number": 9, "title": "Fix it", "html_url": "https://github.com/o/r/issues/9", "body": "", "user": None}
    marker = "<!-- repoutils-implementation-plan -->"
    comments: list[dict[str, Any]] = [
        {"body": f"{marker}\nold plan", "user": {"login": "bot"}, "created_at": "2026-01-01"},
        {"body": "real comment", "user": None, "created_at": "2026-01-02"},
    ]
    text = issue_agent.format_issue_context(issue, comments, marker=marker)
    assert "_No description provided._" in text
    assert "Author: @unknown" in text
    assert "old plan" not in text
    assert "### Comment 1 by @unknown (2026-01-02)" in text
    assert "real comment" in text

    # When only marked comments exist, the Comments heading is omitted.
    only_marked = issue_agent.format_issue_context(issue, [comments[0]], marker=marker)
    assert "## Comments" not in only_marked


def test_run_agent_success_and_flags(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    seen_cmd: list[str] = []
    seen_kwargs: dict[str, Any] = {}
    stream = [
        "\n",
        "not json\n",
        "[1, 2, 3]\n",
        json.dumps({"event": "unknown_event"}) + "\n",
        json.dumps({"event": "init", "conversation_id": "conv-1"}) + "\n",
        json.dumps({"event": "step_update", "step_update": "not-a-dict"}) + "\n",
        json.dumps({"event": "step_update", "step_update": {"step_type": "thinking", "state": "ACTIVE"}}) + "\n",
        json.dumps({"event": "step_update", "step_update": {"step_type": "tool", "state": "ACTIVE", "tool_name": "rg"}})
        + "\n",
        json.dumps(
            {
                "event": "step_update",
                "step_update": {"step_type": "agent_response", "state": "DONE", "duration_seconds": 1.25},
            }
        )
        + "\n",
        json.dumps({"event": "result", "result": {"status": "SUCCESS", "response": "## Plan\nStep 1\n"}}) + "\n",
    ]

    def fake_popen(cmd: list[str], **kwargs: Any) -> FakePopen:
        seen_cmd.clear()
        seen_cmd.extend(cmd)
        seen_kwargs.clear()
        seen_kwargs.update(kwargs)
        assert kwargs["cwd"] == tmp_path
        assert kwargs["stdin"] == subprocess.DEVNULL
        return FakePopen(stream)

    monkeypatch.setattr(subprocess, "Popen", fake_popen)
    # Each run reads the clock twice, 125.4 seconds apart.
    clock = itertools.count(100.0, 125.4)
    monkeypatch.setattr(time, "monotonic", lambda: next(clock))
    result = issue_agent.run_agent(tmp_path, "prompt text", model="m1", effort="high", agy_cmd=["agy"])
    assert result == "## Plan\nStep 1"
    assert seen_cmd[0] == "agy"
    assert "--model" in seen_cmd and "m1" in seen_cmd
    assert "--mode" not in seen_cmd
    assert "--sandbox" not in seen_cmd
    assert "--dangerously-skip-permissions" not in seen_cmd
    assert "--disable-slash-commands" in seen_cmd
    assert "env" not in seen_kwargs
    err = capsys.readouterr().err
    assert "[agy] started (conversation conv-1)" in err
    assert "[agy] tool: rg..." in err
    assert "[agy] response ready (1.2s)" in err
    assert "[agy] not json" in err
    assert "[agy] [1, 2, 3]" in err
    assert "[agy] finished in 2m 5s" in err

    # When model is None, --model is omitted; opt-in flags and a custom agy_cmd are forwarded.
    result = issue_agent.run_agent(
        tmp_path,
        "prompt text",
        model=None,
        effort="medium",
        agy_cmd=["msb", "run", "img", "--", "agy"],
        sandbox=True,
        dangerously_skip_permissions=True,
    )
    assert result == "## Plan\nStep 1"
    assert seen_cmd[:5] == ["msb", "run", "img", "--", "agy"]
    assert "--model" not in seen_cmd
    assert "--sandbox" in seen_cmd
    assert "--dangerously-skip-permissions" in seen_cmd

    # run_agent_result then asks agy for its model, the way it ran.
    asked: list[dict[str, Any]] = []

    def fake_query(**kwargs: Any) -> issue_agent.AgentModel:
        asked.append(kwargs)
        return issue_agent.AgentModel("gemini-x-low", "Gemini X (Low)")

    monkeypatch.setattr(issue_agent, "query_model", fake_query)
    run = issue_agent.run_agent_result(tmp_path, "p", model="m1", effort="low", agy_cmd=["agy"])
    assert run == issue_agent.AgentRun("## Plan\nStep 1", issue_agent.AgentModel("gemini-x-low", "Gemini X (Low)"))
    assert asked == [
        {
            "model": "m1",
            "effort": "low",
            "agy_cmd": ["agy"],
            "cwd": tmp_path,
            "sandbox_name": None,
            "msb_cmd": agy_sandbox.MSB_CMD,
        }
    ]


REPO = Path("/repo")
LONG_CMD = "echo " + "x" * 150
LONG_PATH = "/repo/" + "d/" * 70 + "f.py"


@pytest.mark.parametrize(
    ("tool_info", "repo_dir", "expected"),
    [
        ({"parameters": {"CommandLine": "git status\n--short"}}, REPO, "git status --short"),
        (
            {"parameters": {"CommandLine": LONG_CMD}},
            REPO,
            f"{LONG_CMD[: issue_agent.MAX_TOOL_DETAIL_LEN - 3]}...",
        ),
        ({"parameters": {"CommandLine": "echo \x1b[31mred\x07"}}, REPO, "echo [31mred"),
        ({"parameters": {"Path": "/repo/src/app.py", "StartLine": 1, "EndLine": 20}}, REPO, "src/app.py:1-20"),
        ({"parameters": {"Path": "/repo/README.md", "StartLine": 5}}, REPO, "README.md:5-"),
        ({"parameters": {"Path": "/repo/a.py", "StartLine": True, "EndLine": 2}}, REPO, "a.py"),
        (
            {"parameters": {"Path": LONG_PATH, "StartLine": 10, "EndLine": 20}},
            REPO,
            f"{LONG_PATH.removeprefix('/repo/')[: issue_agent.MAX_TOOL_DETAIL_LEN - 9]}...:10-20",
        ),
        ({"parameters": {"Path": "/outside/file.txt"}}, REPO, "/outside/file.txt"),
        ({"parameters": {"Path": "/abs/path.py"}}, None, "/abs/path.py"),
        ({"parameters": {"SearchPath": "/repo", "Query": "TODO"}}, REPO, "TODO"),
        ({"parameters": {"query": "agy stream-json"}}, REPO, "agy stream-json"),
        ({"parameters": {"CommandLine": "   ", "Path": 123, "other": "val"}}, REPO, None),
        ({"parameters": "not-a-dict"}, REPO, None),
        ("not-a-dict", REPO, None),
    ],
)
def test_format_tool_detail(tool_info: object, repo_dir: Path | None, expected: str | None) -> None:
    step = {"tool_info": tool_info}
    assert issue_agent._format_tool_detail(step, repo_dir=repo_dir) == expected


def test_stream_tool_details(capsys: pytest.CaptureFixture[str]) -> None:
    def tool_event(tool_info: dict[str, Any]) -> dict[str, Any]:
        step = {"step_type": "tool", "state": "ACTIVE", "tool_name": "read_file", "tool_info": tool_info}
        return {"event": "step_update", "step_update": step}

    issue_agent._handle_stream_event(tool_event({"parameters": {"Path": "/repo/src/app.py"}}), repo_dir=REPO)
    issue_agent._handle_stream_event(tool_event({"parameters": {}}), repo_dir=REPO)

    assert capsys.readouterr().err.splitlines() == [
        "[agy] tool: read_file: src/app.py",
        "[agy] tool: read_file...",
    ]


def test_run_agent_error_cases(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def raise_missing(*args: Any, **kwargs: Any) -> Any:
        raise FileNotFoundError("agy")

    monkeypatch.setattr(subprocess, "Popen", raise_missing)
    with pytest.raises(RuntimeError, match="Required executable not found: agy"):
        issue_agent.run_agent(tmp_path, "p", model="m", effort="low", agy_cmd=["agy"])

    def raise_e2big(*args: Any, **kwargs: Any) -> Any:
        raise OSError(errno.E2BIG, "Argument list too long")

    monkeypatch.setattr(subprocess, "Popen", raise_e2big)
    with pytest.raises(RuntimeError, match="Prompt is too large"):
        issue_agent.run_agent(tmp_path, "p", model="m", effort="low", agy_cmd=["agy"])

    def raise_other_oserror(*args: Any, **kwargs: Any) -> Any:
        raise OSError(errno.EACCES, "Permission denied")

    monkeypatch.setattr(subprocess, "Popen", raise_other_oserror)
    with pytest.raises(OSError):
        issue_agent.run_agent(tmp_path, "p", model="m", effort="low", agy_cmd=["agy"])

    monkeypatch.setattr(subprocess, "Popen", lambda *a, **kw: FakePopen([], returncode=2))
    with pytest.raises(RuntimeError, match="exited with code 2"):
        issue_agent.run_agent(tmp_path, "p", model="m", effort="low", agy_cmd=["agy"])

    monkeypatch.setattr(subprocess, "Popen", lambda *a, **kw: FakePopen([]))
    with pytest.raises(RuntimeError, match="without a final result event"):
        issue_agent.run_agent(tmp_path, "p", model="m", effort="low", agy_cmd=["agy"])

    failed_line = json.dumps({"event": "result", "result": {"status": "ERROR", "error": "boom"}}) + "\n"
    monkeypatch.setattr(subprocess, "Popen", lambda *a, **kw: FakePopen([failed_line]))
    with pytest.raises(RuntimeError, match="Antigravity headless run failed: boom"):
        issue_agent.run_agent(tmp_path, "p", model="m", effort="low", agy_cmd=["agy"])

    monkeypatch.setattr(subprocess, "Popen", lambda *a, **kw: FakePopen([failed_line], returncode=1))
    with pytest.raises(RuntimeError, match=r"Antigravity headless run failed \(exit code 1\): boom"):
        issue_agent.run_agent(tmp_path, "p", model="m", effort="low", agy_cmd=["agy"])

    empty_line = json.dumps({"event": "result", "result": {"status": "SUCCESS", "response": "   "}}) + "\n"
    monkeypatch.setattr(subprocess, "Popen", lambda *a, **kw: FakePopen([empty_line]))
    with pytest.raises(RuntimeError, match="empty response"):
        issue_agent.run_agent(tmp_path, "p", model="m", effort="low", agy_cmd=["agy"])


def test_run_agent_terminates_and_kills_on_interrupt(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    proc = FakePopen([], raise_during_iter=KeyboardInterrupt(), timeout_on_terminate=True)
    monkeypatch.setattr(subprocess, "Popen", lambda *a, **kw: proc)
    with pytest.raises(KeyboardInterrupt):
        issue_agent.run_agent(tmp_path, "p", model="m", effort="low", agy_cmd=["agy"])
    assert proc.terminated
    assert proc.killed

    # If the process already exited before the exception, don't try to terminate it.
    exited = FakePopen([], raise_during_iter=KeyboardInterrupt())
    exited._running = False
    monkeypatch.setattr(subprocess, "Popen", lambda *a, **kw: exited)
    with pytest.raises(KeyboardInterrupt):
        issue_agent.run_agent(tmp_path, "p", model="m", effort="low", agy_cmd=["agy"])
    assert not exited.terminated
    assert not exited.killed


ISOLATED_STREAM = [
    json.dumps(
        {
            "event": "step_update",
            "step_update": {
                "step_type": "tool",
                "state": "ACTIVE",
                "tool_name": "read_file",
                "tool_info": {"parameters": {"Path": "/home/agent/repo/src/app.py"}},
            },
        }
    )
    + "\n",
    json.dumps({"event": "result", "result": {"status": "SUCCESS", "response": "## Isolated Plan"}}) + "\n",
]


class FakeMicrosandbox:
    """Records the create, exec and remove commands that an isolated run makes."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, popen: FakePopen, *, remove_returncode: int = 0) -> None:
        self.created: list[list[str]] = []
        self.execs: list[tuple[list[str], dict[str, Any]]] = []
        self.removed: list[list[str]] = []
        self.setups: list[list[str]] = []
        self.setup_error: Exception | None = None
        self.events: list[str] = []
        self._popen = popen
        self._remove_returncode = remove_returncode
        monkeypatch.setattr(issue_agent, "run_cmd", self._run_cmd)
        monkeypatch.setattr(subprocess, "Popen", self._fake_popen)
        monkeypatch.setattr(subprocess, "run", self._run)

    def _run_cmd(self, cmd: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        if "exec" in cmd:
            self.events.append("setup")
            self.setups.append(cmd)
            if self.setup_error is not None:
                raise self.setup_error
        else:
            self.events.append("create")
            self.created.append(cmd)
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    def _fake_popen(self, cmd: list[str], **kwargs: Any) -> FakePopen:
        self.events.append("exec")
        self.execs.append((cmd, kwargs))
        return self._popen

    def _run(self, cmd: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        self.events.append("remove")
        self.removed.append(cmd)
        return subprocess.CompletedProcess(cmd, self._remove_returncode, stdout="", stderr="oops")

    @property
    def name(self) -> str:
        return self.created[0][self.created[0].index("--name") + 1]


def test_run_agent_isolate_streams_from_microsandbox_exec(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    msb = FakeMicrosandbox(monkeypatch, FakePopen(ISOLATED_STREAM))
    prompt_with_sep = "Plan this -- carefully"
    result = issue_agent.run_agent(
        tmp_path,
        prompt_with_sep,
        model="m1",
        effort="high",
        agy_cmd=["agy"],
        sandbox=True,
        dangerously_skip_permissions=True,
        isolate=True,
        name_prefix="plan-issue",
    )
    assert result == "## Isolated Plan"
    assert msb.events == ["create", "exec", "remove"]
    name = msb.name
    assert name.startswith("plan-issue-")
    expected_mount = f"{tmp_path.resolve()}:{agy_sandbox.GUEST_REPO_DIR}:ro,{agy_sandbox.GUEST_UID_GID}"
    assert msb.created == [agy_sandbox.build_create_command(name, ["--memory=4G", "--mount-dir", expected_mount])]
    cmd, kwargs = msb.execs[0]
    assert kwargs["cwd"] is None
    assert kwargs["stdin"] == subprocess.DEVNULL
    expected_env = (
        f"export UV_PROJECT_ENVIRONMENT={agy_sandbox.GUEST_VENV_DIR} "
        f'PATH="{agy_sandbox.GUEST_VENV_DIR}/bin:/home/agent/.local/bin:$PATH"'
    )
    assert cmd == [
        "uvx",
        "microsandbox",
        "exec",
        "--stream",
        "--no-stdin",
        "--workdir",
        agy_sandbox.GUEST_REPO_DIR,
        name,
        "--",
        "sh",
        "-c",
        f'{expected_env}; exec "$@"',
        "_",
        "agy",
        "-p",
        prompt_with_sep,
        "--model",
        "m1",
        "--effort",
        "high",
        "--sandbox",
        "--dangerously-skip-permissions",
        "--disable-slash-commands",
        "--output-format",
        "stream-json",
    ]
    assert msb.removed == [["uvx", "microsandbox", "remove", "--force", "--quiet", name]]
    err = capsys.readouterr().err
    assert f"Starting microsandbox VM {name}..." in err
    assert "[agy] tool: read_file: src/app.py" in err
    assert "Warning" not in err


def test_run_agent_isolate_removes_vm_when_agy_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    msb = FakeMicrosandbox(monkeypatch, FakePopen([], returncode=3))
    with pytest.raises(RuntimeError, match="exited with code 3"):
        issue_agent.run_agent(tmp_path, "p", effort="high", agy_cmd=["agy"], isolate=True)
    assert msb.events == ["create", "exec", "remove"]


def test_run_agent_isolate_explains_exit_code_255(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    FakeMicrosandbox(monkeypatch, FakePopen([], returncode=255))
    with pytest.raises(RuntimeError, match=r"code 255, which microsandbox gives a command that a signal killed"):
        issue_agent.run_agent(tmp_path, "p", effort="high", agy_cmd=["agy"], isolate=True)


@pytest.mark.parametrize(
    ("returncode", "isolated", "expected"),
    [
        (255, True, "often because the VM ran out of memory (give it more with --memory)"),
        (255, False, "Antigravity exited with code 255."),
        (-9, False, "Antigravity was killed by signal 9."),
        (1, True, "Antigravity exited with code 1."),
    ],
)
def test_exit_error(returncode: int, isolated: bool, expected: str) -> None:
    assert expected in issue_agent.exit_error(returncode, isolated=isolated)


def test_run_agent_isolate_warns_when_remove_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    msb = FakeMicrosandbox(monkeypatch, FakePopen(ISOLATED_STREAM), remove_returncode=1)
    assert issue_agent.run_agent(tmp_path, "p", effort="high", agy_cmd=["agy"], isolate=True) == "## Isolated Plan"
    err = capsys.readouterr().err
    assert f"Warning: failed to remove microsandbox VM {msb.name!r}." in err
    assert f"`uvx microsandbox remove --force {msb.name}`" in err


def test_run_agent_isolate_can_mount_the_repository_writable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    msb = FakeMicrosandbox(monkeypatch, FakePopen(ISOLATED_STREAM))
    result = issue_agent.run_agent(
        tmp_path,
        "p",
        effort="high",
        agy_cmd=["agy"],
        isolate=True,
        name_prefix="implement-issue",
        read_only=False,
        memory="8G",
    )
    assert result == "## Isolated Plan"
    name = msb.name
    assert name.startswith("implement-issue-")
    expected_mount = f"{tmp_path.resolve()}:{agy_sandbox.GUEST_REPO_DIR}:{agy_sandbox.GUEST_UID_GID}"
    assert msb.created == [agy_sandbox.build_create_command(name, ["--memory=8G", "--mount-dir", expected_mount])]


def test_run_agent_isolate_runs_setup_commands_first(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    msb = FakeMicrosandbox(monkeypatch, FakePopen(ISOLATED_STREAM))
    setup = ["uv tool install rust-just", "echo 'a b' > x"]
    result = issue_agent.run_agent(tmp_path, "p", effort="high", agy_cmd=["agy"], isolate=True, setup=setup)
    assert result == "## Isolated Plan"
    assert msb.events == ["create", "setup", "setup", "exec", "remove"]
    exec_cmd = ["uvx", "microsandbox", "exec", "--no-stdin", "--workdir", agy_sandbox.GUEST_REPO_DIR, msb.name, "--"]
    expected_env = (
        f"export UV_PROJECT_ENVIRONMENT={agy_sandbox.GUEST_VENV_DIR} "
        f'PATH="{agy_sandbox.GUEST_VENV_DIR}/bin:/home/agent/.local/bin:$PATH"'
    )
    assert msb.setups == [[*exec_cmd, "sh", "-c", f"{expected_env}\n{step}"] for step in setup]
    err = capsys.readouterr().err
    assert "Running setup command: uv tool install rust-just" in err
    assert "Running setup command: echo 'a b' > x" in err


def test_run_agent_isolate_removes_vm_when_setup_fails(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    msb = FakeMicrosandbox(monkeypatch, FakePopen(ISOLATED_STREAM))
    msb.setup_error = RuntimeError("Command failed: setup")
    with pytest.raises(RuntimeError, match="Command failed: setup"):
        issue_agent.run_agent(tmp_path, "p", effort="high", agy_cmd=["agy"], isolate=True, setup=["false", "x"])
    assert msb.events == ["create", "setup", "remove"]


@pytest.mark.parametrize(
    ("seconds", "expected"),
    [(0.4, "0s"), (59.6, "1m 0s"), (125.4, "2m 5s"), (3723, "1h 2m 3s")],
)
def test_format_duration(seconds: float, expected: str) -> None:
    assert issue_agent.format_duration(seconds) == expected


def test_run_agent_isolate_uses_msb_cmd(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    msb = FakeMicrosandbox(monkeypatch, FakePopen(ISOLATED_STREAM), remove_returncode=1)
    msb_cmd = ["uvx", "microsandbox==0.7.14"]
    result = issue_agent.run_agent(
        tmp_path, "p", effort="high", agy_cmd=["agy"], isolate=True, setup=["true"], msb_cmd=msb_cmd
    )
    assert result == "## Isolated Plan"
    assert [cmd[:2] for cmd in [*msb.created, *msb.setups, msb.execs[0][0], *msb.removed]] == [msb_cmd] * 4
    assert f"`uvx microsandbox==0.7.14 remove --force {msb.name}`" in capsys.readouterr().err


def test_ensure_sandbox_volume_names_msb_cmd(monkeypatch: pytest.MonkeyPatch) -> None:
    def raise_missing(**kwargs: Any) -> None:
        assert kwargs == {"msb_cmd": ["uvx", "microsandbox==0.7.14"]}
        raise FileNotFoundError

    monkeypatch.setattr(agy_sandbox, "ensure_volume", raise_missing)
    with pytest.raises(RuntimeError, match="Required executable not found: uvx"):
        issue_agent.ensure_sandbox_volume(msb_cmd=["uvx", "microsandbox==0.7.14"])


MODEL_RESULT = json.dumps(
    {
        "event": "command_result",
        "command": {"name": "model", "data": {"id": "gemini-4-neon-medium", "label": "Gemini 4 Neon (Medium)"}},
    }
)


@pytest.mark.parametrize(
    ("stdout", "expected"),
    [
        (
            f"not json\n[1]\n{json.dumps({'event': 'other'})}\n{MODEL_RESULT}\n",
            issue_agent.AgentModel("gemini-4-neon-medium", "Gemini 4 Neon (Medium)"),
        ),
        (
            json.dumps({"event": "command_result", "command": {"data": {"id": "m", "label": ""}}}),
            issue_agent.AgentModel("m"),
        ),
        (json.dumps({"event": "command_result", "command": {"data": {"id": ""}}}), None),
        (json.dumps({"event": "command_result", "command": "x"}), None),
        ("", None),
    ],
)
def test_query_model(
    stdout: str,
    expected: issue_agent.AgentModel | None,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    seen: list[list[str]] = []

    def fake_run(cmd: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        seen.append(cmd)
        assert kwargs["cwd"] == tmp_path
        return subprocess.CompletedProcess(cmd, 0 if expected else 2, stdout=stdout, stderr="")

    monkeypatch.setattr(subprocess, "run", fake_run)
    assert issue_agent.query_model(model=None, effort="medium", agy_cmd=["agy"], cwd=tmp_path) == expected
    assert seen == [["agy", "-p", "/model", "--effort", "medium", "--output-format", "stream-json"]]
    if expected is None:
        assert "Warning: agy's /model gave no model (exit code 2)." in capsys.readouterr().err


def test_query_model_in_the_vm_with_a_model(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[list[str]] = []

    def fake_run(cmd: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        seen.append(cmd)
        return subprocess.CompletedProcess(cmd, 0, stdout=MODEL_RESULT, stderr="")

    monkeypatch.setattr(subprocess, "run", fake_run)
    issue_agent.query_model(model="m1", effort="low", agy_cmd=["agy"], cwd=None, sandbox_name="vm", msb_cmd=["msb"])
    assert seen[0][:7] == ["msb", "exec", "--stream", "--no-stdin", "--workdir", agy_sandbox.GUEST_REPO_DIR, "vm"]
    assert seen[0][-9:] == ["agy", "-p", "/model", "--model", "m1", "--effort", "low", "--output-format", "stream-json"]


@pytest.mark.parametrize("error", [OSError("no agy"), subprocess.TimeoutExpired(["agy"], 120)])
def test_query_model_failure_only_warns(
    error: Exception, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def fail(cmd: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        raise error

    monkeypatch.setattr(subprocess, "run", fail)
    assert issue_agent.query_model(model=None, effort="low", agy_cmd=["agy"], cwd=None) is None
    assert "Warning: couldn't ask agy for its model" in capsys.readouterr().err


def test_harness_table_and_cli_choices() -> None:
    parser = argparse.ArgumentParser()
    issue_agent.add_harness_argument(parser)
    harness_action = next(action for action in parser._actions if action.dest == "harness")
    assert harness_action.choices == tuple(issue_agent.HARNESSES)
    assert harness_action.default == issue_agent.DEFAULT_HARNESS
    for name, spec in issue_agent.HARNESSES.items():
        assert issue_agent.harness_spec(name) is spec
    with pytest.raises(ValueError, match="Unknown harness: 'unknown'"):
        issue_agent.harness_spec("unknown")


def test_validate_harness_rejects_empty_agy_cmd_for_codex() -> None:
    args = argparse.Namespace(
        harness="codex", sandbox=False, dangerously_skip_permissions=False, agy_cmd="", effort=None
    )
    with pytest.raises(ValueError, match="--harness codex cannot be combined with --agy-cmd."):
        issue_agent.validate_harness(args)


@pytest.mark.parametrize(
    ("harness", "read_only", "isolate", "expected_substrings", "forbidden_substrings"),
    [
        ("agy", True, False, (), ("sandbox", "couldn't run")),
        ("agy", False, False, (), ("sandbox", "couldn't run")),
        ("agy", True, True, (), ("sandbox", "couldn't run")),
        ("agy", False, True, (), ("sandbox", "couldn't run")),
        ("codex", True, False, ("can't write files",), ("couldn't run",)),
        ("codex", False, False, ("can write only in the current working directory", "couldn't run"), ()),
        ("codex", True, True, (), ("sandbox", "couldn't run")),
        ("codex", False, True, ("couldn't run",), ("no network access",)),
    ],
)
def test_sandbox_note(
    harness: str,
    read_only: bool,
    isolate: bool,
    expected_substrings: tuple[str, ...],
    forbidden_substrings: tuple[str, ...],
) -> None:
    note = issue_agent.sandbox_note(harness, read_only=read_only, isolate=isolate)
    for text in expected_substrings:
        assert text in note
    for text in forbidden_substrings:
        assert text not in note
