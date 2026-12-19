"""Host harness selection and Codex's non-interactive protocol."""

import json
import os
import subprocess
from pathlib import Path
from unittest.mock import Mock

import pytest

from repoutils import agent_comments, issue_agent
from repoutils.commands import implement_issue, plan_issue, review_pr


def test_harness_selection(capsys: pytest.CaptureFixture[str]) -> None:
    for command, location in [(plan_issue, []), (implement_issue, ["--on-host"]), (review_pr, ["--on-host"])]:
        assert command.parse_args(["url", *location]).harness == "agy"
        assert command.parse_args(["url", *location, "--harness", "agy"]).harness == "agy"
        assert command.main(["url", "--harness", "codex", "--isolate"]) == 1
        assert "--harness codex cannot be combined with --isolate" in capsys.readouterr().err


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

{"type":"error","message":"Reconnecting"}
{"type":"item.started"}
{"type":"item.started","item":{"type":"command_execution"}}
{"type":"item.completed","item":{"type":"agent_message","text":"Interim"}}
{"type":"turn.completed"}""",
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
        "--sandbox",
        "read-only" if read_only else "workspace-write",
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
                "--add-dir",
                str(scratch),
            ]
        ),
        "-",
    ]
    footer = agent_comments.footer("plan-issue", result.model, "codex")
    assert "Codex" in footer
    assert ("requested model `test-model`" in footer) == read_only
    captured = capsys.readouterr()
    assert not captured.out
    assert "Reconnecting" in captured.err
    assert "command_execution" in captured.err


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
        ('{"type":"turn.failed","error":{"message":"Bad model"}}', "3", "partial", "Bad model.*code 3"),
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
