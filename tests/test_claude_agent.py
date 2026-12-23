"""Claude Code on the host: its command line, stream-json output and harness entry."""

import json
import os
import re
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from repoutils import agent_comments, agent_harness, claude_agent, config, issue_agent
from repoutils.commands import implement_issue, plan_issue, review_pr

INIT = {"type": "system", "subtype": "init", "model": "claude-opus-5-5", "sandbox_enabled": True}
RESULT = {"type": "result", "subtype": "success", "is_error": False, "result": "Final answer"}


def _events(*events: Mapping[str, object] | str) -> str:
    return "\n".join(event if isinstance(event, str) else json.dumps(event) for event in events)


@pytest.fixture
def repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    cli = tmp_path / "claude"
    cli.write_text("""#!/usr/bin/env python3
import json, os, sys
from pathlib import Path
Path("args").write_text(json.dumps(sys.argv[1:]))
Path("prompt").write_bytes(sys.stdin.buffer.read())
print(os.environ["EVENTS"], flush=True)
if os.environ.get("STATUS") == "signal":
    os.kill(os.getpid(), 15)
if os.environ.get("HANG"):
    sys.stdin.close()
    import time
    time.sleep(60)
sys.exit(int(os.getenv("STATUS", "0")))
""")
    cli.chmod(0o755)
    monkeypatch.setenv("PATH", f"{tmp_path}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.delenv("STATUS", raising=False)
    monkeypatch.delenv("HANG", raising=False)
    work = tmp_path / "work"
    work.mkdir()
    return work


def _rules(repo: Path) -> list[str]:
    return [f"Edit(/{path}/**)" for path in sorted({str(repo.absolute()), str(repo.resolve())})]


@pytest.mark.parametrize("read_only", [True, False])
def test_command(tmp_path: Path, read_only: bool) -> None:
    cmd = claude_agent.command(tmp_path, model="opus", effort="max", read_only=read_only)
    settings = json.loads(cmd[cmd.index("--settings") + 1])
    assert settings == {
        "sandbox": {
            "enabled": True,
            "failIfUnavailable": True,
            "allowUnsandboxedCommands": False,
            "autoAllowBashIfSandboxed": True,
            "network": {"allowedDomains": []},
        },
        "permissions": {"deny" if read_only else "allow": _rules(tmp_path)},
    }
    assert cmd == [
        "claude",
        "-p",
        "--output-format",
        "stream-json",
        "--verbose",
        "--no-session-persistence",
        "--setting-sources",
        "user",
        "--strict-mcp-config",
        "--disable-slash-commands",
        "--permission-mode",
        "dontAsk",
        "--permission-prompts",
        "none",
        "--settings",
        cmd[cmd.index("--settings") + 1],
        *(["--disallowedTools", "Edit,Write,NotebookEdit"] if read_only else []),
        "--model",
        "opus",
        "--effort",
        "max",
    ]
    assert "--bare" not in cmd


@pytest.mark.parametrize("name", ["repo*", "re?po", "[repo]", "repo{1,2}", "re(po)", "!repo"])
def test_command_refuses_glob_characters(tmp_path: Path, name: str) -> None:
    with pytest.raises(RuntimeError, match="a permission rule can't name a path with"):
        claude_agent.command(tmp_path / name, model=None, effort=None, read_only=False)


def test_command_without_model_or_effort(tmp_path: Path) -> None:
    cmd = claude_agent.command(tmp_path, model=None, effort=None, read_only=False)
    assert "--model" not in cmd and "--effort" not in cmd


def test_run_streams_progress(repo: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    tool_uses = [
        {"type": "text", "text": "Looking"},
        {"type": "tool_use", "name": "Bash", "input": {"command": "just\n  test\u001b[2J"}},
        {"type": "tool_use", "name": "Read", "input": {"file_path": "src/a.py"}},
        {"type": "tool_use", "name": "Grep", "input": {"path": "src", "pattern": "x" * 300}},
        {"type": "tool_use", "name": "TodoWrite", "input": {"todos": []}},
        {"type": "tool_use", "input": "bad"},
        "bad",
    ]
    monkeypatch.setenv(
        "EVENTS",
        _events(
            INIT,
            "",
            {
                "type": "system",
                "subtype": "api_retry",
                "attempt": 2,
                "max_retries": 10,
                "error_status": 529,
                "error": "overloaded",
                "retry_delay_ms": 1500,
            },
            {"type": "system", "subtype": "api_retry"},
            {"type": "system", "subtype": "api_retry", "attempt": 1, "retry_delay_ms": True},
            {"type": "assistant", "message": {"content": tool_uses}},
            {"type": "assistant", "message": "bad"},
            {"type": "user", "message": {"content": []}},
            {
                "type": "result",
                "subtype": "success",
                "is_error": False,
                "result": "Interim",
                "total_cost_usd": True,
                "usage": {},
            },
            {
                **RESULT,
                "usage": {
                    "input_tokens": 12345,
                    "cache_read_input_tokens": 6,
                    "cache_creation_input_tokens": "x",
                    "output_tokens": 67,
                },
                "total_cost_usd": 0.1234,
                "permission_denials": [{"tool_name": "WebFetch"}, "bad", {}],
            },
        ),
    )
    result = claude_agent.run(repo, "prompt Ω", model="opus", effort="high", read_only=True)
    assert result == claude_agent.Run("Final answer", "claude-opus-5-5")
    assert (repo / "prompt").read_text() == "prompt Ω"
    args = json.loads((repo / "args").read_text())
    assert args == claude_agent.command(repo, model="opus", effort="high", read_only=True)[1:]
    err = capsys.readouterr().err
    assert "Claude Code started with claude-opus-5-5." in err
    assert "Claude Code is retrying an API request (attempt 2 of 10, status 529, overloaded, in 1.5s)." in err
    assert "Claude Code is retrying an API request.\n" in err
    assert "Claude Code is retrying an API request (attempt 1)." in err
    assert "Claude Code tool: Bash: just test" in err
    assert "\u001b" not in err
    assert "Claude Code tool: Read: src/a.py" in err
    assert f"Claude Code tool: Grep: {'x' * 197}...\n" in err
    assert "Claude Code tool: TodoWrite\n" in err
    assert "Claude Code tool: unknown\n" in err
    assert "Looking" not in err
    assert "Claude Code finished (12,345 input, 6 cached input, 67 output tokens, $0.12)." in err
    assert "Claude Code finished." in err
    assert "Claude Code was denied: WebFetch, unknown" in err


def test_run_without_init_model(
    repo: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("EVENTS", _events({**INIT, "model": ""}, RESULT))
    assert claude_agent.run(repo, "p", model=None, effort=None, read_only=False).model is None
    assert "started with an unnamed model" in capsys.readouterr().err


@pytest.mark.parametrize(
    ("events", "status", "message"),
    [
        # An authentication failure reports subtype "success" with is_error true, and exits 2.
        (
            [INIT, {**RESULT, "is_error": True, "result": "Not logged in\u0007"}],
            "2",
            "Claude Code failed: Not logged in Claude Code exited with code 2.",
        ),
        ([INIT, {**RESULT, "is_error": True, "result": ""}], "0", "Claude Code failed: success"),
        ([INIT, {**RESULT, "is_error": None}], "0", "Claude Code failed: Final answer"),
        (
            [INIT, {"type": "result", "subtype": "error_max_turns", "is_error": False, "errors": ["too many"]}],
            "0",
            "Claude Code failed: ['too many']",
        ),
        ([INIT, {"type": "result", "is_error": False}], "0", "Claude Code failed: unknown error"),
        ([INIT, RESULT], "3", "Claude Code exited with code 3."),
        ([INIT, RESULT], "signal", "Claude Code was killed by signal 15."),
        ([INIT], "0", "Claude Code gave no result."),
        ([INIT, {**RESULT, "result": "  \n"}], "0", "Claude Code returned no final message."),
        ([INIT, {**RESULT, "result": None}], "0", "Claude Code returned no final message."),
        ([RESULT], "0", "reported no system/init event"),
        ([{**INIT, "sandbox_enabled": False}, RESULT], "0", "didn't turn its Bash sandbox on"),
        ([{**INIT, "sandbox_enabled": None}, RESULT], "0", "needs bubblewrap and socat"),
        (["not json"], "0", "isn't JSON"),
        (["[1]"], "0", "isn't a JSON object"),
    ],
)
def test_run_failures(
    repo: Path, monkeypatch: pytest.MonkeyPatch, events: list[Mapping[str, object] | str], status: str, message: str
) -> None:
    monkeypatch.setenv("EVENTS", _events(*events))
    monkeypatch.setenv("STATUS", status)
    with pytest.raises(RuntimeError, match=re.escape(message)):
        claude_agent.run(repo, "p", model=None, effort=None, read_only=True)


def test_sandbox_off_stops_claude(repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("EVENTS", _events({**INIT, "sandbox_enabled": False}))
    monkeypatch.setenv("HANG", "1")
    started = datetime.now(UTC)
    with pytest.raises(RuntimeError, match="sandbox"):
        claude_agent.run(repo, "p", model=None, effort=None, read_only=True)
    assert datetime.now(UTC) - started < timedelta(seconds=30)


def test_missing_executable(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PATH", str(tmp_path / "empty"))
    with pytest.raises(RuntimeError, match="Required executable not found: claude"):
        claude_agent.run(tmp_path, "p", model=None, effort=None, read_only=True)


NOW = datetime(2026, 12, 21, tzinfo=UTC)


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (NOW.timestamp() + 3 * 86400, "expires in 3 days (2026-12-24 00:00 UTC)"),
        ((NOW.timestamp() + 86400 + 60) * 1000, "expires in a day"),
        ((NOW + timedelta(hours=2)).isoformat(), "expires within a day"),
        ("2026-12-20T00:00:00", "has expired"),
        ("2026-12-21T10:00:00+10:00", "has expired (2026-12-21 00:00 UTC)"),
        (NOW.timestamp() + 30 * 86400, None),
        ("not a date", None),
        ("", None),
        (True, None),
        (1e30, None),
        (None, None),
    ],
)
def test_credential_expiry_warning(value: object, expected: str | None, capsys: pytest.CaptureFixture[str]) -> None:
    claude_agent._warn_expiry(value, NOW)  # pyright: ignore[reportPrivateUsage]
    err = capsys.readouterr().err
    if expected is None:
        assert err == ""
    else:
        assert f"Warning: Claude Code's sign-in {expected}" in err
        assert "claude auth login" in err


def test_result_warns_of_expiring_credentials(
    repo: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    soon = (datetime.now(UTC) + timedelta(days=2, hours=1)).isoformat()
    monkeypatch.setenv("EVENTS", _events(INIT, {**RESULT, "credential_expires_at": soon}))
    claude_agent.run(repo, "p", model=None, effort=None, read_only=True)
    assert "sign-in expires in 2 days" in capsys.readouterr().err


def test_configured_model(tmp_path: Path) -> None:
    assert claude_agent.configured_model(tmp_path) == "opus"
    (tmp_path / "pyproject.toml").write_text('[tool.repoutils.claude]\nmodel = " sonnet "\n')
    assert claude_agent.configured_model(tmp_path) == "sonnet"
    (tmp_path / "pyproject.toml").write_text("[tool.repoutils.claude]\nmodel = 3\n")
    with pytest.raises(config.ConfigError, match=r"\[tool.repoutils.claude\] model"):
        claude_agent.configured_model(tmp_path)


@pytest.mark.parametrize(
    ("given", "pyproject", "trusted", "expected"),
    [
        (None, None, True, "opus"),
        (None, "sonnet", True, "sonnet"),
        (None, "haiku", False, "opus"),
        ("fable", "sonnet", True, "fable"),
    ],
)
def test_harness_run_chooses_model(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    given: str | None,
    pyproject: str | None,
    trusted: bool,
    expected: str,
) -> None:
    if pyproject:
        (tmp_path / "pyproject.toml").write_text(f'[tool.repoutils.claude]\nmodel = "{pyproject}"\n')
    seen: list[dict[str, Any]] = []

    def run(repo_dir: Path, prompt: str, **kwargs: Any) -> claude_agent.Run:
        seen.append({"repo_dir": repo_dir, "prompt": prompt, **kwargs})
        return claude_agent.Run("Answer", "claude-x")

    monkeypatch.setattr(claude_agent, "run", run)
    result = issue_agent.run_agent_result(
        tmp_path, "p", harness="claude", model=given, effort=None, agy_cmd=["agy"], trusted_config=trusted
    )
    assert seen == [{"repo_dir": tmp_path, "prompt": "p", "model": expected, "effort": None, "read_only": True}]
    asked = f"Asking Claude Code for model {expected}." in capsys.readouterr().err
    assert asked == (given is None)
    assert result == agent_harness.AgentRun("Answer", agent_harness.AgentModel("claude-x", model_requested=True))


@pytest.mark.parametrize(
    ("reported", "effort", "ask_model", "footer"),
    [
        ("claude-opus-5-5", "xhigh", True, " (model `claude-opus-5-5`, requested effort `xhigh`)"),
        ("claude-opus-5-5", None, True, " (model `claude-opus-5-5`)"),
        (None, "low", True, " (requested effort `low`)"),
        (None, None, True, ""),
        ("claude-opus-5-5", "low", False, ""),
    ],
)
def test_harness_footer(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    reported: str | None,
    effort: str | None,
    ask_model: bool,
    footer: str,
) -> None:
    monkeypatch.setattr(claude_agent, "run", lambda *a, **kw: claude_agent.Run("Answer", reported))
    result = issue_agent.run_agent_result(
        tmp_path, "p", harness="claude", effort=effort, agy_cmd=["agy"], ask_model=ask_model
    )
    assert result.response == "Answer"
    assert agent_comments.footer("review-pr", result.model, "claude") == (
        f"---\n_Generated by AI: Claude Code (`claude`){footer}, run by `repoutils review-pr`._"
    )


def test_harness_selection_and_efforts() -> None:
    for command, location in [(plan_issue, []), (implement_issue, ["--on-host"]), (review_pr, ["--on-host"])]:
        args = command.parse_args(["url", *location, "--harness", "claude"])
        assert args.effort is None
        agent_harness.validate_harness(args)
        for effort in agent_harness.EFFORT_CHOICES:
            agent_harness.validate_harness(
                command.parse_args(["url", *location, "--harness", "claude", "--effort", effort])
            )


@pytest.mark.parametrize("option", ["--agy-cmd agy", "--sandbox", "--dangerously-skip-permissions"])
def test_reject_options(option: str, capsys: pytest.CaptureFixture[str]) -> None:
    assert plan_issue.main(["url", "--harness", "claude", *option.split()]) == 1
    assert f"--harness claude cannot be combined with {option.split()[0]}." in capsys.readouterr().err


def test_review_pr_include_untrusted_needs_isolate(capsys: pytest.CaptureFixture[str]) -> None:
    url = "https://github.com/o/r/pull/9"
    assert review_pr.main([url, "--harness", "claude", "--on-host", "--include-untrusted", "--no-setup"]) == 1
    assert "--include-untrusted needs --isolate" in capsys.readouterr().err
    assert review_pr.main([url, "--harness", "claude", "--isolate", "--include-untrusted"]) == 1
    assert "--include-untrusted needs --no-setup or --setup" in capsys.readouterr().err
    args = review_pr.parse_args([url, "--harness", "claude", "--isolate", "--include-untrusted", "--no-setup"])
    review_pr.validate_untrusted(args)
    agent_harness.validate_harness(args)


_IMPLEMENT_NOTE = " Say in the description which tests and checks you couldn't run, rather than claiming they pass."


@pytest.mark.parametrize("read_only", [True, False])
def test_sandbox_note(read_only: bool) -> None:
    note = agent_harness.sandbox_note("claude", read_only=read_only, isolate=False)
    assert note == claude_agent.sandbox_note(read_only=read_only) + ("" if read_only else _IMPLEMENT_NOTE)
    assert "no network access" in note
    assert ("can't use the Edit, Write or NotebookEdit tools" in note) == read_only
    assert ("can write only in the current working directory" in note) == (not read_only)
