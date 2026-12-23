"""Tests for repoutils.agy_agent."""

import json
import subprocess
from pathlib import Path
from typing import Any

import pytest

from repoutils import agy_agent
from repoutils.commands import agy_sandbox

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
            f"{LONG_CMD[: agy_agent.MAX_TOOL_DETAIL_LEN - 3]}...",
        ),
        ({"parameters": {"CommandLine": "echo \x1b[31mred\x07"}}, REPO, "echo [31mred"),
        ({"parameters": {"Path": "/repo/src/app.py", "StartLine": 1, "EndLine": 20}}, REPO, "src/app.py:1-20"),
        ({"parameters": {"Path": "/repo/README.md", "StartLine": 5}}, REPO, "README.md:5-"),
        ({"parameters": {"Path": "/repo/a.py", "StartLine": True, "EndLine": 2}}, REPO, "a.py"),
        (
            {"parameters": {"Path": LONG_PATH, "StartLine": 10, "EndLine": 20}},
            REPO,
            f"{LONG_PATH.removeprefix('/repo/')[: agy_agent.MAX_TOOL_DETAIL_LEN - 9]}...:10-20",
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
    assert agy_agent._format_tool_detail(step, repo_dir=repo_dir) == expected


def test_stream_tool_details(capsys: pytest.CaptureFixture[str]) -> None:
    def tool_event(tool_info: dict[str, Any]) -> dict[str, Any]:
        step = {"step_type": "tool", "state": "ACTIVE", "tool_name": "read_file", "tool_info": tool_info}
        return {"event": "step_update", "step_update": step}

    agy_agent._handle_stream_event(tool_event({"parameters": {"Path": "/repo/src/app.py"}}), repo_dir=REPO)
    agy_agent._handle_stream_event(tool_event({"parameters": {}}), repo_dir=REPO)

    assert capsys.readouterr().err.splitlines() == [
        "[agy] tool: read_file: src/app.py",
        "[agy] tool: read_file...",
    ]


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
    assert expected in agy_agent.exit_error(returncode, isolated=isolated)


@pytest.mark.parametrize(
    ("seconds", "expected"),
    [(0.4, "0s"), (59.6, "1m 0s"), (125.4, "2m 5s"), (3723, "1h 2m 3s")],
)
def test_format_duration(seconds: float, expected: str) -> None:
    assert agy_agent.format_duration(seconds) == expected


def test_ensure_sandbox_volume_names_msb_cmd(monkeypatch: pytest.MonkeyPatch) -> None:
    def raise_missing(**kwargs: Any) -> None:
        assert kwargs == {"msb_cmd": ["uvx", "microsandbox==0.7.14"]}
        raise FileNotFoundError

    monkeypatch.setattr(agy_sandbox, "ensure_volume", raise_missing)
    with pytest.raises(RuntimeError, match="Required executable not found: uvx"):
        agy_agent.ensure_sandbox_volume(msb_cmd=["uvx", "microsandbox==0.7.14"])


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
            ("gemini-4-neon-medium", "Gemini 4 Neon (Medium)"),
        ),
        (
            json.dumps({"event": "command_result", "command": {"data": {"id": "m", "label": ""}}}),
            ("m", None),
        ),
        (json.dumps({"event": "command_result", "command": {"data": {"id": ""}}}), None),
        (json.dumps({"event": "command_result", "command": "x"}), None),
        ("", None),
    ],
)
def test_query_model(
    stdout: str,
    expected: tuple[str, str | None] | None,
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
    assert agy_agent.query_model(model=None, effort="medium", agy_cmd=["agy"], cwd=tmp_path) == expected
    assert seen == [["agy", "-p", "/model", "--effort", "medium", "--output-format", "stream-json"]]
    if expected is None:
        assert "Warning: agy's /model gave no model (exit code 2)." in capsys.readouterr().err


def test_query_model_in_the_vm_with_a_model(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[list[str]] = []

    def fake_run(cmd: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        seen.append(cmd)
        return subprocess.CompletedProcess(cmd, 0, stdout=MODEL_RESULT, stderr="")

    monkeypatch.setattr(subprocess, "run", fake_run)
    agy_agent.query_model(model="m1", effort="low", agy_cmd=["agy"], cwd=None, sandbox_name="vm", msb_cmd=["msb"])
    assert seen[0][:7] == ["msb", "exec", "--stream", "--no-stdin", "--workdir", agy_sandbox.GUEST_REPO_DIR, "vm"]
    assert seen[0][-9:] == ["agy", "-p", "/model", "--model", "m1", "--effort", "low", "--output-format", "stream-json"]


@pytest.mark.parametrize("error", [OSError("no agy"), subprocess.TimeoutExpired(["agy"], 120)])
def test_query_model_failure_only_warns(
    error: Exception, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def fail(cmd: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        raise error

    monkeypatch.setattr(subprocess, "run", fail)
    assert agy_agent.query_model(model=None, effort="low", agy_cmd=["agy"], cwd=None) is None
    assert "Warning: couldn't ask agy for its model" in capsys.readouterr().err
