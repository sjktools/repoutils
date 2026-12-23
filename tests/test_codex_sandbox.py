"""Exercise the Codex VM protocol without a hypervisor, login or model call."""

import json
import locale
import os
import sys
from pathlib import Path

import pytest

from repoutils import agent_harness, issue_agent

# Stand in for microsandbox, recording each invocation and mapping the guest's
# prompt onto a temporary file. Run the actual guest shell redirection.
MSB = r"""
import json, os, shlex, subprocess, sys
from pathlib import Path
root = Path(__file__).parent
args = sys.argv[1:]
with (root / "calls").open("a") as log:
    print(json.dumps(args), file=log)
failure = os.getenv("REPOUTILS_TEST_MSB_FAILURE")
logged_in = root / "logged-in"
if args[0] == "volume":
    if args[1] == "create":
        assert args[2:] == ["--quiet", "codex-auth"]
        (root / "volume").touch()
        sys.exit(0)
    if failure == "list":
        sys.exit("volume service offline")
    missing = failure == "missing" and not (root / "volume").exists()
    print(json.dumps([] if missing else [{"name": "codex-auth"}]))
elif args[0] == "create":
    (root / "source").write_text(args[args.index("--mount-file")+1].split(":")[0])
elif args[0] == "exec":
    cmd = args[args.index("--")+1:]
    codex = ["/usr/bin/env", "CODEX_HOME=/mnt/codex-auth", str(root / "codex")]
    if cmd[:2] == ["/bin/bash", "-c"]:
        if failure == "lookup":
            sys.exit("VM unavailable")
        if failure == "path":
            print("repoutils-codex=relative")
            sys.exit(0)
        tool = root / "codex"
        tool.touch(mode=0o755)
        print("image startup", flush=True)
        sys.exit(subprocess.call(cmd, env={"PATH": str(root)}))
    discovery = cmd[4:] == [*codex, "app-server"]
    if discovery or cmd == [*codex, "app-server"]:
        assert "--stream" in args and "--no-stdin" not in args
        for method in ("initialize", "initialized", "thread/start" if discovery else "account/rateLimits/read"):
            request = json.loads(sys.stdin.readline())
            assert request["method"] == method
            if method == "initialized":
                continue
            reply = {"id": request["id"], "result": {}}
            if method == "thread/start":
                assert "--workdir" in args and "/mnt/codex-auth/config.toml" in cmd[2]
                assert request["params"]["ephemeral"]
                reply["result"] = {"model": "guest-model", "reasoningEffort": "high"}
            if method == "account/rateLimits/read":
                assert request["params"] is None
                errors = {"login": "401 Unauthorized", "revoked": "refresh_token_revoked",
                          "unavailable": "503 Service Unavailable", "quota": "429 Too Many Requests",
                          "invalid": "codex account authentication required to read rate limits",
                          "reject": "401 Unauthorized", "cancel": "401 Unauthorized"}
                if failure in errors and (not logged_in.exists() or failure == "reject"):
                    reply = {"id": request["id"], "error": {"message": errors[failure] + " private account details"}}
                elif failure != "malformed":
                    reply["result"] = {"rateLimits": {"primary": {"usedPercent": 100}}}
            print(json.dumps(reply), flush=True)
        sys.exit(0)
    assert "--no-stdin" in args
    if cmd[:2] == ["sh", "-c"] and cmd[2].startswith("cd /mnt/codex-auth"):
        if failure == "reset":
            sys.exit("disk full")
        home = root / "home"
        home.mkdir(exist_ok=True)
        cmd[2] = cmd[2].replace("/mnt/codex-auth", shlex.quote(str(home)), 1)
        sys.exit(subprocess.call(cmd))
    if cmd[:2] == ["sh", "-c"] and "auth.json" in cmd[2]:
        auth = root / "auth.json"
        if not auth.exists() and failure != "missing":
            auth.write_text("" if failure == "empty" else "{}")
        assert "/mnt/codex-auth/auth.json" in cmd[2]
        cmd[2] = cmd[2].replace("/mnt/codex-auth/auth.json", shlex.quote(str(auth)))
        sys.exit(subprocess.call(cmd))
    elif cmd == [*codex, "login", "--device-auth"]:
        assert "--stream" in args
        print("Device instructions")
        if failure == "cancel":
            sys.exit(1)
        (root / "auth.json").write_text("{}")
        logged_in.touch()
    elif "--stream" in args:
        assert sys.stdin.read() == ""
        assert cmd[4:8] == [*codex, "exec"]
        assert "--output-last-message" not in cmd
        source = (root / "source").read_text()
        cmd[2] = cmd[2].replace("/tmp/repoutils-prompt", shlex.quote(source))
        cmd[4:] = ["cat"]
        answer = subprocess.check_output(cmd).decode()
        print('{"type":"turn.started"}')
        def message(text, **fields):
            print(json.dumps({"type": "item.completed", "item": {"type": "agent_message", "text": text, **fields}}))
        message("Interim", phase="commentary")
        if failure == "partial":
            message("Incomplete", phase="partial_answer")
        elif failure == "previous":
            message("Earlier answer")
            print('{"type":"turn.completed"}')
            print('{"type":"turn.started"}')
        elif failure != "answer":
            message(answer, **({"phase": "final_answer"} if "--model" in cmd else {}))
        print(json.dumps({"type": "turn.failed" if failure == "turn" else "turn.completed"}))
        message("Outside the completed turn")
    else:
        assert cmd[-1].endswith("setup step")
        sys.exit(int(failure == "setup"))
else:
    assert args[0] == "remove"
"""


def _run(root: Path, *, read_only: bool = True) -> str:
    script = root / "msb.py"
    script.write_text(MSB)
    return issue_agent.run_agent(
        root / "repo",
        PROMPT,
        harness="codex",
        agy_cmd=["agy"],
        model="example" if read_only else None,
        effort="high",
        isolate=True,
        name_prefix="test",
        memory="8G",
        setup=["setup step"],
        read_only=read_only,
        msb_cmd=[sys.executable, str(script)],
    )


PROMPT = "-a\n$(echo nope) 'Ω' $HOME\n" + "a" * 150000


def _calls(root: Path) -> list[list[str]]:
    return [json.loads(line) for line in (root / "calls").read_text().splitlines()]


def test_vm_recreation(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    monkeypatch.setattr(locale, "getencoding", lambda: "ascii")
    monkeypatch.setenv("GITHUB_TOKEN", "host-only-token")
    monkeypatch.setenv("CODEX_HOME", "/private/host/codex")
    (tmp_path / "repo").mkdir()
    for read_only in (True, False):
        assert _run(tmp_path, read_only=read_only) == PROMPT
    calls = _calls(tmp_path)
    assert len(calls) == 18
    assert "host-only-token" not in str(calls)
    assert "/private/host/codex" not in str(calls)
    assert "agy-auth" not in str(calls)
    assert "$(echo nope)" not in str(calls)
    names = set()
    for index, mode in [(0, "ro,"), (9, "")]:
        volume, create, lookup, reset, probe, login, setup, execute, remove = calls[index : index + 9]
        assert volume == ["volume", "list", "--format=json"]
        assert create[-1] == "sbx/codex:latest"
        assert "--memory=8G" in create
        assert create[create.index("--env") + 1] == "CODEX_HOME=/mnt/codex-auth"
        assert "codex-auth:/mnt/codex-auth:uid=1000,gid=1000" in create
        assert f"{tmp_path.resolve()}/repo:/home/agent/repo:{mode}uid=1000,gid=1000" in create
        mount = create[create.index("--mount-file") + 1]
        assert mount.endswith(":/tmp/repoutils-prompt:ro,uid=1000,gid=1000")
        assert not Path(mount.split(":")[0]).exists()
        name = create[create.index("--name") + 1]
        names.add(name)
        assert all(name in cmd for cmd in (login, setup, execute))
        assert "type -P codex" in lookup[-1]
        assert reset[-1].startswith("cd /mnt/codex-auth")
        assert "auth.json" in probe[-1]
        assert login[-2:] == [str(tmp_path / "codex"), "app-server"]
        assert "--json" in execute and "--ephemeral" in execute
        assert "--ignore-user-config" in execute and "--ignore-rules" in execute
        assert execute[execute.index("--sandbox") + 1] == "danger-full-access"
        assert 'model_reasoning_effort="high"' in execute
        if mode:
            assert execute[-3:] == ["--model", "example", "-"]
        else:
            assert "--model" not in execute
        assert ("--skip-git-repo-check" in execute) == (mode == "")
        assert remove == ["remove", "--force", "--quiet", name]
    assert len(names) == 2
    err = capsys.readouterr().err
    assert "private account details" not in err
    assert "Codex completed its turn" in err


@pytest.mark.parametrize(
    ("failure", "message"),
    [
        ("list", "Failed to list microsandbox volumes: volume service offline"),
        ("reset", "Could not clear Codex state in microsandbox: disk full"),
        ("path", "no unique absolute path"),
        ("lookup", "exit 1.*VM unavailable"),
        ("missing", r"--entrypoint /bin/bash sbx/codex:latest -- -c '\{\ncd /mnt/codex-auth \|\| exit 1\n"),
        ("unavailable", "Could not check Codex rate limits"),
        ("quota", "Could not check Codex rate limits"),
        ("malformed", "Unexpected Codex rate limits"),
        ("login", "login --device-auth"),
        ("setup", "Command failed"),
        ("turn", "turn failed"),
        ("answer", "no final message"),
        ("partial", "no final message"),
        ("previous", "no final message"),
    ],
)
def test_failure(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failure: str, message: str) -> None:
    monkeypatch.setattr(sys.stderr, "isatty", lambda: failure in ("unavailable", "quota", "malformed"))
    monkeypatch.setenv("REPOUTILS_TEST_MSB_FAILURE", failure)
    with pytest.raises(RuntimeError, match=message) as exc:
        _run(tmp_path)
    assert "private account details" not in str(exc.value)
    if failure == "missing":
        assert "\n} >/dev/null\nexec codex login --device-auth'` while no other run uses the volume." in str(exc.value)
        assert "--mount-named codex-auth:/mnt/codex-auth:uid=1000,gid=1000 --env CODEX_HOME=/mnt/codex-auth" in str(
            exc.value
        )
    calls = _calls(tmp_path)
    assert "--device-auth" not in str(calls)
    if failure == "list":
        assert len(calls) == 1
        return
    assert calls[-1][0] == "remove"
    assert not Path((tmp_path / "source").read_text()).exists()
    if failure in ("login", "setup"):
        assert "--ephemeral" not in str(calls)
    if failure == "turn":
        assert "cat" not in str(calls)


def test_missing_microsandbox(tmp_path: Path) -> None:
    with pytest.raises(RuntimeError, match=r"Required executable not found: .*missing-msb"):
        issue_agent.run_agent(
            tmp_path,
            "prompt",
            harness="codex",
            agy_cmd=["agy"],
            effort="medium",
            isolate=True,
            msb_cmd=[str(tmp_path / "missing-msb")],
        )


@pytest.mark.parametrize("failure", ["missing", "empty", "login", "revoked", "invalid"])
def test_device_login_and_reuse(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capfd: pytest.CaptureFixture[str], failure: str
) -> None:
    monkeypatch.setattr(sys.stderr, "isatty", lambda: True)
    monkeypatch.setenv("REPOUTILS_TEST_MSB_FAILURE", failure)
    for _ in range(2):
        assert _run(tmp_path) == PROMPT
    calls = _calls(tmp_path)
    assert sum(cmd[:2] == ["volume", "create"] for cmd in calls) == int(failure == "missing")
    assert sum("--device-auth" in cmd for cmd in calls) == 1
    login = next(i for i, cmd in enumerate(calls) if "--device-auth" in cmd)
    assert calls[login + 2][-1] == "app-server"
    assert calls[login + 3][-1].endswith("setup step")
    out, err = capfd.readouterr()
    assert not out
    assert err.count("Device instructions") == 1
    assert "private account details" not in err


@pytest.mark.parametrize("failure", ["cancel", "reject"])
def test_login_failure_stops_before_setup(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failure: str) -> None:
    monkeypatch.setattr(sys.stderr, "isatty", lambda: True)
    monkeypatch.setenv("REPOUTILS_TEST_MSB_FAILURE", failure)
    with pytest.raises(RuntimeError, match="device login failed"):
        _run(tmp_path)
    calls = _calls(tmp_path)
    assert sum("--device-auth" in cmd for cmd in calls) == 1
    assert "setup step" not in str(calls)
    assert calls[-1][0] == "remove"


def test_guest_defaults(tmp_path: Path) -> None:
    script = tmp_path / "msb.py"
    script.write_text(MSB)
    result = issue_agent.run_agent_result(
        tmp_path / "repo",
        PROMPT,
        harness="codex",
        effort=None,
        agy_cmd=[],
        isolate=True,
        msb_cmd=[sys.executable, str(script)],
    )
    assert result.model == agent_harness.AgentModel("guest-model", effort="high")
    calls = _calls(tmp_path)
    assert "model_reasoning_effort" not in str(calls)
    assert "project_doc_max_bytes" not in str(calls)
    assert calls[-2][-1] == "app-server" and calls[-1][0] == "remove"


@pytest.mark.parametrize("link", [False, True])
def test_reset_keeps_only_login(tmp_path: Path, capsys: pytest.CaptureFixture[str], link: bool) -> None:
    home = tmp_path / "home"
    (home / "skills" / "planted").mkdir(parents=True)
    (home / "memories").mkdir()
    for name in ("AGENTS.md", "AGENTS.override.md", ".env", "config.toml", "..odd", "line\x1bbreak"):
        (home / name).write_text("planted")
    if link:
        (home / "elsewhere.json").write_text("{}")
        (home / "auth.json").symlink_to("elsewhere.json")
    else:
        (home / "auth.json").write_text("{}")
    (tmp_path / "repo").mkdir()
    assert _run(tmp_path) == PROMPT
    assert [path.name for path in home.iterdir()] == ([] if link else ["auth.json"])
    err = capsys.readouterr().err
    assert "Removed from codex-auth, keeping only auth.json: " in err
    for name in ("AGENTS.md", "AGENTS.override.md", ".env", "config.toml", "..odd", "skills", "memories"):
        assert name in err
    assert "\x1b" not in err


def test_reset_with_nothing_to_remove(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    (tmp_path / "repo").mkdir()
    assert _run(tmp_path) == PROMPT
    assert "Removed from" not in capsys.readouterr().err


def test_reset_reports_a_name_that_is_not_utf8(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    home = tmp_path / "home"
    home.mkdir()
    try:
        (home / os.fsdecode(b"bad\xffname")).write_text("planted")
    except OSError:
        pytest.skip("this file system accepts only UTF-8 names")
    (tmp_path / "repo").mkdir()
    assert _run(tmp_path) == PROMPT
    assert not list(home.iterdir())
    assert "bad\ufffdname" in capsys.readouterr().err


def test_guest_passes_raised_agents_md_limit(tmp_path: Path) -> None:
    (tmp_path / "repo").mkdir()
    (tmp_path / "repo" / "pyproject.toml").write_text("[tool.repoutils.agents-md]\nmax-bytes = 40000\n")
    _run(tmp_path)
    execute = next(cmd for cmd in _calls(tmp_path) if "--ephemeral" in cmd)
    assert execute[execute.index("project_doc_max_bytes=40000") - 1] == "-c"
    assert sum("project_doc_max_bytes" in arg for cmd in _calls(tmp_path) for arg in cmd) == 1
