"""Host harness selection and Codex's non-interactive protocol."""

import json
import os
import subprocess
from pathlib import Path
from unittest.mock import Mock

import pytest

from repoutils import agent_comments, agent_harness, config, issue_agent
from repoutils.commands import implement_issue, plan_issue, review_pr


def test_harness_selection() -> None:
    for command, location in [(plan_issue, []), (implement_issue, ["--on-host"]), (review_pr, ["--on-host"])]:
        defaults = command.parse_args(["url", *location])
        assert defaults.harness == "agy" and defaults.effort == "medium"
        assert command.parse_args(["url", *location, "--harness", "agy"]).harness == "agy"
        args = command.parse_args(["url", "--harness", "codex", "--isolate"])
        agent_harness.validate_harness(args)
        assert args.isolate and args.harness == "codex" and args.effort is None


@pytest.mark.parametrize("option", ["--agy-cmd agy", "--sandbox", "--dangerously-skip-permissions", "--effort max"])
def test_reject_options(option: str, capsys: pytest.CaptureFixture[str]) -> None:
    assert plan_issue.main(["url", "--harness", "codex", *option.split()]) == 1
    assert option.split()[0] in capsys.readouterr().err


@pytest.fixture
def repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    cli = tmp_path / "codex"
    cli.write_text("""#!/usr/bin/env python3
import json, os, sys, tempfile
from pathlib import Path
args = sys.argv[1:]
if args == ["app-server"]:
    if os.getenv("NO_PROBE"):
        sys.exit("private diagnostic")
    for line in sys.stdin:
        req = json.loads(line)
        if "id" not in req:
            continue
        result = {}
        if req["method"] == "thread/start":
            assert req["params"]["ephemeral"]
            Path("params").write_text(json.dumps(req["params"]))
            result = {"model": req["params"].get("model", "host-model"), "reasoningEffort": os.getenv("LEVEL")}
        elif req["method"] == "model/list":
            result = {"data": [{"model":"other"}, {"model":"host-model","defaultReasoningEffort":"low"}]}
            if "REPOUTILS_TEST_MODEL_LIST" in os.environ:
                result = json.loads(os.environ["REPOUTILS_TEST_MODEL_LIST"])
        print(json.dumps({"id":req["id"],"result":result}), flush=True)
    sys.exit(0)
if "workspace-write" in args:
    with tempfile.NamedTemporaryFile(delete=False) as scratch:
        scratch.write(b"build output")
    assert Path(scratch.name).parent == Path(os.environ["TMPDIR"])
    Path("scratch-path").write_text(scratch.name)
Path("args").write_text(json.dumps(args))
Path("prompt").write_bytes(sys.stdin.buffer.read())
if "ANSWER" in os.environ:
    Path(args[args.index("--output-last-message")+1]).write_text(os.environ["ANSWER"])
if os.environ.get("STATUS") == "signal":
    os.kill(os.getpid(), 15)
print(os.environ["EVENTS"])
sys.exit(int(os.getenv("STATUS", "0")))
""")
    cli.chmod(0o755)
    monkeypatch.setenv("PATH", f"{tmp_path}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.delenv("STATUS", raising=False)
    monkeypatch.setenv("ANSWER", "Final answer")
    work = tmp_path / "work"
    work.mkdir()
    return work


@pytest.mark.parametrize("read_only", [True, False])
def test_codex(
    repo: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], read_only: bool
) -> None:
    monkeypatch.setenv(
        "EVENTS",
        """{"type":"thread.started"}
{"type":"turn.started"}

{"type":"error","message":"Reconnecting\\u001b[0m"}
{"type":"item.started"}
{"type":"item.started","item":{"type":"command_execution"}}
{"type":"item.started","item":{"type":"command_execution","command":"just\\n  test"}}
{"type":"item.completed","item":{"type":"command_execution","command":"just test","exit_code":1}}
{"type":"item.completed","item":{"type":"file_change","changes":[{"kind":"update","path":"a.py"},"bad"]}}
{"type":"item.completed","item":{"type":"file_change","changes":"bad"}}
{"type":"item.completed","item":{"type":"mcp_tool_call","server":"docs\\u001b[2J","tool":"search"}}
{"type":"item.completed","item":{"type":"\\u001b]0;x\\u0007"}}
{"type":"item.completed","item":{"type":"web_search","query":"xxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx"}}
{"type":"item.completed","item":{"type":"error","message":"Retrying\\u001b[0m\\nnow"}}
{"type":"item.completed","item":{"type":"error"}}
{"type":"item.completed","item":{"type":"agent_message","text":"Interim\\nupdate"}}
{"type":"item.completed","item":{"type":"agent_message","text":null}}
{"type":"turn.completed","usage":{"input_tokens":12345,"cached_input_tokens":"bad","output_tokens":67}}""",
    )
    model = "test-model" if read_only else None
    result = issue_agent.run_agent_result(
        repo, "prompt Ω", harness="codex", model=model, effort="high", agy_cmd=["agy"], read_only=read_only
    )
    assert result.response == "Final answer"
    assert (repo / "prompt").read_text() == "prompt Ω"
    args = json.loads((repo / "args").read_text())
    assert args[:4] == ["exec", "--json", "--ephemeral", "--output-last-message"]
    assert not Path(args[4]).exists()
    scratch = Path(args[4]).resolve().parent / "scratch"
    if not read_only:
        assert Path((repo / "scratch-path").read_text()).parent == scratch
        assert not scratch.is_relative_to(repo.resolve())
        assert not scratch.exists()
    assert args[5:] == [
        *(
            [
                "-c",
                'default_permissions="repoutils-read-only"',
                "-c",
                'permissions.repoutils-read-only.extends=":read-only"',
                "-c",
                "permissions.repoutils-read-only.network.enabled=true",
            ]
            if read_only
            else ["--sandbox", "workspace-write"]
        ),
        "-c",
        'approval_policy="never"',
        "-c",
        'model_reasoning_effort="high"',
        *(
            ["--model", model]
            if read_only
            else [
                "--skip-git-repo-check",
                "-c",
                "sandbox_workspace_write.exclude_slash_tmp=true",
                "-c",
                "sandbox_workspace_write.exclude_tmpdir_env_var=true",
                "-c",
                "sandbox_workspace_write.writable_roots=[]",
                "-c",
                "sandbox_workspace_write.network_access=true",
                "--add-dir",
                str(scratch),
            ]
        ),
        "-",
    ]
    footer = agent_comments.footer("plan-issue", result.model, "codex")
    assert "Codex" in footer
    assert ("requested model `test-model`" in footer) == read_only
    assert "requested effort `high`" in footer
    if read_only:
        assert not (repo / "params").exists()
    else:
        assert "default model `host-model`" in footer
        assert json.loads((repo / "params").read_text())["config"] == {"model_reasoning_effort": "high"}
    captured = capsys.readouterr()
    assert not captured.out
    assert captured.err.splitlines()[2:] == [
        "Codex item.started: command_execution",
        "Codex item.started: command_execution: just test",
        "Codex item.completed: command_execution: just test (exit code 1)",
        "Codex item.completed: file_change: update a.py",
        "Codex item.completed: file_change",
        "Codex item.completed: mcp_tool_call: docs [2J/search",
        "Codex item.completed: ]0;x",
        f"Codex item.completed: web_search: {'x' * 197}...",
        "Codex item.completed: error: Retrying [0m now",
        "Codex item.completed: error",
        "Codex item.completed: agent_message: Interim update",
        "Codex item.completed: agent_message",
        "Codex completed its turn (12,345 input, 67 output tokens).",
    ]
    assert "Codex: Reconnecting [0m\n" in captured.err


@pytest.mark.parametrize("usage", ['"bad"', "{}"])
def test_usage_without_counts(
    repo: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], usage: str
) -> None:
    monkeypatch.setenv("EVENTS", f'{{"type":"turn.completed","usage":{usage}}}')
    issue_agent.run_agent(repo, "prompt", harness="codex", effort="medium", agy_cmd=["agy"])
    assert "Codex completed its turn.\n" in capsys.readouterr().err


def test_review_rejects_include_untrusted(capsys: pytest.CaptureFixture[str]) -> None:
    assert (
        review_pr.main(["https://github.com/o/r/pull/1", "--on-host", "--harness", "codex", "--include-untrusted"]) == 1
    )
    assert "--include-untrusted needs --isolate" in capsys.readouterr().err


def test_codex_prompts_note_the_sandbox() -> None:
    implement = implement_issue.build_prompt("context", harness="codex")
    assert "can write only in the current working directory" in implement
    assert "which tests and checks you couldn't run" in implement
    review = review_pr.build_prompt("context", base_ref="main", merge_base="abc", harness="codex")
    assert "can't write files" in review
    assert "Don't take such a failure as a problem" in review
    assert "can't write files" in plan_issue.build_prompt("context", harness="codex")
    assert "sandbox" not in plan_issue.build_prompt("context")
    assert "sandbox" not in implement_issue.build_prompt("context")
    assert "sandbox" not in review_pr.build_prompt("context", base_ref="main", merge_base="abc")


@pytest.mark.parametrize(
    ("event", "status", "answer", "error"),
    [
        ('{"type":"turn.failed"}', "0", "partial", "turn failed"),
        ('{"type":"turn.started"}', "0", "partial", "did not complete"),
        ('{"type":"turn.completed"}', "1", "partial", "code 1"),
        ('{"type":"turn.completed"}', "0", None, "no final message"),
        ('{"type":"turn.completed"}', "0", "  ", "no final message"),
        ("", "signal", "partial", "signal 15"),
        ("", "2", "partial", "code 2"),
        ('{"type":"error","message":"Login required"}', "1", "partial", "code 1.*Login required"),
        ('{"type":"turn.failed","error":{"message":"Bad\\u001bmodel"}}', "3", "partial", "Bad model.*code 3"),
        ("[]", "0", "partial", "Invalid Codex event"),
        ("broken", "0", "partial", "Expecting value"),
    ],
)
def test_failure(
    repo: Path, monkeypatch: pytest.MonkeyPatch, event: str, status: str, answer: str | None, error: str
) -> None:
    monkeypatch.setenv("EVENTS", event)
    monkeypatch.setenv("STATUS", status)
    if answer is None:
        monkeypatch.delenv("ANSWER")
    else:
        monkeypatch.setenv("ANSWER", answer)
    with pytest.raises((RuntimeError, ValueError), match=error):
        issue_agent.run_agent(repo, "prompt", harness="codex", effort="medium", agy_cmd=["agy"])


def test_scratch_cleanup_on_failure(repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TMPDIR", str(repo.parent))
    monkeypatch.setenv("EVENTS", '{"type":"turn.failed"}')
    with pytest.raises(RuntimeError, match="turn failed"):
        issue_agent.run_agent(repo, "prompt", harness="codex", effort="medium", agy_cmd=["agy"], read_only=False)
    assert os.environ["TMPDIR"] == str(repo.parent)
    assert not Path((repo / "scratch-path").read_text()).parent.exists()


def test_missing_cli(repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PATH", str(repo))
    with pytest.raises(RuntimeError, match="Required executable not found: codex"):
        issue_agent.run_agent(repo, "prompt", harness="codex", effort="medium", agy_cmd=["agy"])


@pytest.mark.parametrize("timeout", [True, False])
def test_interrupt(repo: Path, monkeypatch: pytest.MonkeyPatch, timeout: bool) -> None:
    proc = Mock()
    proc.__enter__ = Mock(return_value=proc)
    proc.__exit__ = Mock(return_value=False)
    proc.stdout = Mock()
    proc.stdout.__iter__ = Mock(side_effect=KeyboardInterrupt)
    if timeout:
        proc.wait.side_effect = subprocess.TimeoutExpired("codex", 5)
    monkeypatch.setattr(subprocess, "Popen", Mock(return_value=proc))
    with pytest.raises(KeyboardInterrupt):
        issue_agent.run_agent(repo, "prompt", harness="codex", effort="medium", agy_cmd=["agy"])
    proc.terminate.assert_called_once()
    proc.wait.assert_called_once_with(timeout=5)
    assert proc.kill.called == timeout


@pytest.mark.parametrize("level", [None, "high"])
def test_host_defaults(repo: Path, monkeypatch: pytest.MonkeyPatch, level: str | None) -> None:
    monkeypatch.setenv("EVENTS", '{"type":"turn.completed"}')
    if level:
        monkeypatch.setenv("LEVEL", level)
    result = issue_agent.run_agent_result(repo, "prompt", harness="codex", effort=None, agy_cmd=[])
    args = (repo / "args").read_text()
    assert "--model" not in args and "model_reasoning_effort" not in args
    assert "project_doc_max_bytes" not in args
    assert json.loads((repo / "params").read_text()) == {"ephemeral": True, "sandbox": "read-only"}
    footer = agent_comments.footer("review-pr", result.model, "codex")
    assert f"default model `host-model`, default effort `{level or 'low'}`" in footer


def test_footer_probe_failure(repo: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    monkeypatch.setenv("EVENTS", '{"type":"turn.completed"}')
    monkeypatch.setenv("NO_PROBE", "1")
    result = issue_agent.run_agent_result(repo, "prompt", harness="codex", model="chosen", effort=None, agy_cmd=[])
    assert result.response == "Final answer"
    assert "requested model `chosen`" in agent_comments.footer("review-pr", result.model, "codex")
    assert "private diagnostic" not in capsys.readouterr().err


@pytest.mark.parametrize(
    "page", [{}, {"data": [{"model": "other", "defaultReasoningEffort": "high"}]}], ids=["missing-data", "no-match"]
)
def test_unknown_default_effort(repo: Path, monkeypatch: pytest.MonkeyPatch, page: dict[str, object]) -> None:
    monkeypatch.setenv("EVENTS", '{"type":"turn.completed"}')
    monkeypatch.delenv("LEVEL", raising=False)
    monkeypatch.setenv("REPOUTILS_TEST_MODEL_LIST", json.dumps(page))
    result = issue_agent.run_agent_result(repo, "prompt", harness="codex", effort=None, agy_cmd=[])
    assert result.response == "Final answer"
    footer = agent_comments.footer("review-pr", result.model, "codex")
    assert "default model `host-model`" in footer
    assert "effort" not in footer


def test_host_passes_raised_agents_md_limit(repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("EVENTS", '{"type":"turn.completed"}')
    (repo / "pyproject.toml").write_text("[tool.repoutils.agents-md]\nmax-bytes = 65536\n")
    issue_agent.run_agent(repo, "prompt", harness="codex", effort=None, agy_cmd=[])
    args = json.loads((repo / "args").read_text())
    assert args[args.index("project_doc_max_bytes=65536") - 1] == "-c"


def test_host_bad_agents_md_limit_stops_before_codex(repo: Path) -> None:
    (repo / "pyproject.toml").write_text("[tool.repoutils.agents-md]\nmax-bytes = 'big'\n")
    with pytest.raises(config.ConfigError, match="max-bytes"):
        issue_agent.run_agent(repo, "prompt", harness="codex", effort=None, agy_cmd=[])
    assert not (repo / "args").exists()


def test_host_ignores_untrusted_agents_md_limit(repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("EVENTS", '{"type":"turn.completed"}')
    (repo / "pyproject.toml").write_text("[tool.repoutils.agents-md]\nmax-bytes = 'big'\n")
    issue_agent.run_agent(repo, "prompt", harness="codex", effort=None, agy_cmd=[], trusted_config=False)
    assert "project_doc_max_bytes" not in (repo / "args").read_text()
