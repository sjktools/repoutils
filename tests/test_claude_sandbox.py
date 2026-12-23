"""Exercise the Claude Code VM protocol without a hypervisor, sign-in or model call."""

import contextlib
import fcntl
import json
import subprocess
import sys
import threading
from collections.abc import Generator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from repoutils import agent_harness, claude_sandbox, issue_agent, sandbox_volume

# Imported before conftest's fixture replaces it for every test.
from repoutils.sandbox_volume import lock_path as real_lock_path

# Stand in for microsandbox, recording each invocation and mapping the guest's
# prompt and login volume onto temporary files. Run the actual guest shell redirection and reset.
MSB = r"""
import json, os, shlex, subprocess, sys
from pathlib import Path
root = Path(__file__).parent
args = sys.argv[1:]
with (root / "calls").open("a") as log:
    print(json.dumps(args), file=log)
failure = os.getenv("REPOUTILS_TEST_MSB_FAILURE")
home = root / "home"
home.mkdir(exist_ok=True)
signed_in = home / ".credentials.json"
claude = ["/usr/bin/env", "CLAUDE_CONFIG_DIR=/mnt/claude-auth", "DISABLE_AUTOUPDATER=1",
          "/home/agent/.local/bin/claude"]
if args[0] == "volume":
    if args[1] == "create":
        assert args[2:] == ["--quiet", "claude-auth"]
        (root / "volume").touch()
        sys.exit(0)
    if failure == "list":
        sys.exit("volume service offline")
    missing = failure == "missing" and not (root / "volume").exists()
    print(json.dumps([] if missing else [{"name": "claude-auth"}]))
elif args[0] == "create":
    (root / "source").write_text(args[args.index("--mount-file")+1].split(":")[0])
elif args[0] == "exec":
    cmd = args[args.index("--")+1:]
    if cmd[:2] == ["sh", "-c"] and cmd[2].startswith("cd /mnt/claude-auth"):
        assert "--no-stdin" in args
        if failure == "reset":
            sys.exit("disk full")
        cmd[2] = cmd[2].replace("/mnt/claude-auth", shlex.quote(str(home)), 1)
        sys.exit(subprocess.call(cmd))
    if cmd == [*claude, "auth", "status", "--json"]:
        assert "--no-stdin" in args
        if failure == "status":
            print("claude: not found", file=sys.stderr)
            sys.exit(127)
        print(json.dumps({"loggedIn": signed_in.is_file(), "authMethod": "claude.ai"}, indent=2))
        sys.exit(0 if signed_in.is_file() else 1)
    if cmd == [*claude, "auth", "login"]:
        assert "--tty" in args and "--no-stdin" not in args
        print("Login instructions")
        if failure == "cancel":
            sys.exit(1)
        if failure != "reject":
            signed_in.write_text("{}")
        sys.exit(0)
    if "--stream" in args:
        assert "--no-stdin" in args and sys.stdin.read() == ""
        assert cmd[4:8] == [*claude]
        source = (root / "source").read_text()
        cmd[2] = cmd[2].replace("/tmp/repoutils-prompt", shlex.quote(source))
        (root / "agent-args").write_text(json.dumps(cmd[8:]))
        cmd[4:] = ["cat"]
        prompt = subprocess.check_output(cmd).decode()
        print(json.dumps({"type": "system", "subtype": "init", "model": "claude-opus-5-5", "sandbox_enabled": False}))
        result = {"type": "result", "subtype": "success", "is_error": failure == "result", "result": prompt}
        if expires := os.getenv("REPOUTILS_TEST_EXPIRES"):
            result["credential_expires_at"] = expires
        print(json.dumps(result))
        sys.exit(int(failure == "result"))
    assert "--no-stdin" in args
    assert cmd[-1].endswith("setup step")
    sys.exit(int(failure == "setup"))
else:
    assert args[0] == "remove"
"""

PROMPT = "-a\n$(echo nope) 'Ω' $HOME\n" + "a" * 150000


def _run(root: Path, *, read_only: bool = True, effort: str | None = "high") -> agent_harness.AgentRun:
    script = root / "msb.py"
    script.write_text(MSB)
    (root / "repo").mkdir(exist_ok=True)
    return issue_agent.run_agent_result(
        root / "repo",
        PROMPT,
        harness="claude",
        agy_cmd=[],
        effort=effort,
        isolate=True,
        name_prefix="test",
        memory="8G",
        setup=["setup step"],
        read_only=read_only,
        msb_cmd=[sys.executable, str(script)],
    )


def _sign_in(root: Path) -> None:
    (root / "home").mkdir(exist_ok=True)
    (root / "home" / ".credentials.json").write_text("{}")


def _calls(root: Path) -> list[list[str]]:
    return [json.loads(line) for line in (root / "calls").read_text().splitlines()]


def test_vm_runs(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    monkeypatch.setenv("GITHUB_TOKEN", "host-only-token")
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", "/private/host/claude")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "host-only-key")
    _sign_in(tmp_path)
    for read_only in (True, False):
        result = _run(tmp_path, read_only=read_only)
        assert result.response == PROMPT
        assert result.model == agent_harness.AgentModel(
            "claude-opus-5-5", effort="high", model_requested=True, effort_requested=True
        )
    calls = _calls(tmp_path)
    assert len(calls) == 14
    for secret in ("host-only-token", "/private/host/claude", "host-only-key", "agy-auth", "$(echo nope)"):
        assert secret not in str(calls)
    names = set()
    for index, mode in [(0, "ro,"), (7, "")]:
        volume, create, reset, status, setup, execute, remove = calls[index : index + 7]
        assert volume == ["volume", "list", "--format=json"]
        assert create[-1] == "sbx/claude:latest"
        assert "--memory=8G" in create
        assert create[create.index("--env") + 1] == "CLAUDE_CONFIG_DIR=/mnt/claude-auth"
        assert create[create.index("--mount-named") + 1] == "claude-auth:/mnt/claude-auth:uid=1000,gid=1000"
        assert f"{tmp_path.resolve()}/repo:/home/agent/repo:{mode}uid=1000,gid=1000" in create
        mount = create[create.index("--mount-file") + 1]
        assert mount.endswith(":/tmp/repoutils-prompt:ro,uid=1000,gid=1000")
        assert not Path(mount.split(":")[0]).exists()
        name = create[create.index("--name") + 1]
        names.add(name)
        assert all(name in cmd for cmd in (reset, status, setup, execute))
        assert reset[-1].startswith("cd /mnt/claude-auth")
        assert status[-3:] == ["auth", "status", "--json"]
        assert execute[execute.index("--workdir") + 1] == "/home/agent/repo"
        assert remove == ["remove", "--force", "--quiet", name]
    assert len(names) == 2
    assert json.loads((tmp_path / "agent-args").read_text()) == [
        "-p",
        "--output-format",
        "stream-json",
        "--verbose",
        "--no-session-persistence",
        "--setting-sources",
        "user",
        "--strict-mcp-config",
        "--disable-slash-commands",
        "--dangerously-skip-permissions",
        "--model",
        "opus",
        "--effort",
        "high",
    ]
    err = capsys.readouterr().err
    assert "Claude Code started with claude-opus-5-5" in err
    assert "Removed from" not in err


def test_vm_runs_without_effort(tmp_path: Path) -> None:
    _sign_in(tmp_path)
    (tmp_path / "repo").mkdir()
    (tmp_path / "repo" / "pyproject.toml").write_text('[tool.repoutils.claude]\nmodel = "sonnet"\n')
    result = _run(tmp_path, effort=None)
    assert result.model == agent_harness.AgentModel("claude-opus-5-5", model_requested=True)
    args = json.loads((tmp_path / "agent-args").read_text())
    assert args[-2:] == ["--model", "sonnet"]
    assert "--effort" not in args


def test_creates_volume_on_first_use(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("REPOUTILS_TEST_MSB_FAILURE", "missing")
    _sign_in(tmp_path)
    for _ in range(2):
        _run(tmp_path)
    calls = _calls(tmp_path)
    assert sum(cmd[:2] == ["volume", "create"] for cmd in calls) == 1


@pytest.mark.parametrize(
    ("failure", "signed_in", "message"),
    [
        ("list", True, "Failed to list microsandbox volumes: volume service offline"),
        ("reset", True, "Could not clear Claude Code state in microsandbox: disk full"),
        ("status", True, r"Could not check Claude Code's sign-in in microsandbox \(exit code 127\): claude: not found"),
        (None, False, "Claude Code sign-in required. Retry in a terminal or sign in with `"),
        ("setup", True, "Command failed"),
        ("result", True, "Claude Code failed"),
    ],
)
def test_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failure: str | None, signed_in: bool, message: str
) -> None:
    if failure:
        monkeypatch.setenv("REPOUTILS_TEST_MSB_FAILURE", failure)
    if signed_in:
        _sign_in(tmp_path)
    with pytest.raises(RuntimeError, match=message) as exc:
        _run(tmp_path)
    calls = _calls(tmp_path)
    assert "login" not in str(calls)
    if failure == "list":
        assert len(calls) == 1
        return
    assert calls[-1][0] == "remove"
    assert not Path((tmp_path / "source").read_text()).exists()
    if failure != "setup" and failure != "result":
        assert "setup step" not in str(calls)
    if not signed_in:
        login = str(exc.value)
        assert "run --memory=4G --mount-named claude-auth:/mnt/claude-auth:uid=1000,gid=1000" in login
        assert "--entrypoint /bin/sh sbx/claude:latest -- -c '{\ncd /mnt/claude-auth || exit 1\n" in login
        assert "\n} >/dev/null\nexec " in login
        assert "exec /usr/bin/env CLAUDE_CONFIG_DIR=/mnt/claude-auth DISABLE_AUTOUPDATER=1" in login
        assert login.endswith("/home/agent/.local/bin/claude auth login'` while no other run uses the volume.")


def test_sign_in_needs_terminal_input(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys.stderr, "isatty", lambda: True)
    monkeypatch.setattr(sys.stdin, "isatty", lambda: False)
    with pytest.raises(RuntimeError, match="sign-in required"):
        _run(tmp_path)


def test_sign_in_and_reuse(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capfd: pytest.CaptureFixture[str]) -> None:
    monkeypatch.setattr(sys.stderr, "isatty", lambda: True)
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True)
    for _ in range(2):
        assert _run(tmp_path).response == PROMPT
    calls = _calls(tmp_path)
    logins = [i for i, cmd in enumerate(calls) if cmd[-2:] == ["auth", "login"]]
    assert len(logins) == 1
    assert calls[logins[0] + 1][-3:] == ["auth", "status", "--json"]
    assert calls[logins[0] + 2][-1].endswith("setup step")
    out, err = capfd.readouterr()
    assert not out
    assert err.count("Login instructions") == 1


@pytest.mark.parametrize("failure", ["cancel", "reject"])
def test_sign_in_failure_stops_before_setup(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failure: str) -> None:
    monkeypatch.setattr(sys.stderr, "isatty", lambda: True)
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True)
    monkeypatch.setenv("REPOUTILS_TEST_MSB_FAILURE", failure)
    with pytest.raises(RuntimeError, match="sign-in failed"):
        _run(tmp_path)
    calls = _calls(tmp_path)
    assert sum(cmd[-2:] == ["auth", "login"] for cmd in calls) == 1
    assert "setup step" not in str(calls)
    assert calls[-1][0] == "remove"


@pytest.mark.parametrize("link", [False, True])
def test_reset_keeps_only_credentials(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], link: bool
) -> None:
    home = tmp_path / "home"
    for directory in ("skills/planted", "agents", "plugins", "projects"):
        (home / directory).mkdir(parents=True)
    planted = ("settings.json", "CLAUDE.md", ".claude.json", "..odd", "line\x1bbreak")
    for name in planted:
        (home / name).write_text("planted")
    if link:
        (home / "elsewhere.json").write_text("{}")
        (home / ".credentials.json").symlink_to("elsewhere.json")
        monkeypatch.setattr(sys.stderr, "isatty", lambda: False)
        with pytest.raises(RuntimeError, match="sign-in required"):
            _run(tmp_path)
    else:
        (home / ".credentials.json").write_text("{}")
        assert _run(tmp_path).response == PROMPT
    assert [path.name for path in home.iterdir()] == ([] if link else [".credentials.json"])
    err = capsys.readouterr().err
    assert "Removed from claude-auth, keeping only .credentials.json: " in err
    for name in (*planted[:4], "skills", "agents", "plugins", "projects"):
        assert name in err
    assert "\x1b" not in err


def test_expiry_warning_names_the_vm_sign_in(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("REPOUTILS_TEST_EXPIRES", (datetime.now(UTC) + timedelta(days=2, hours=1)).isoformat())
    _sign_in(tmp_path)
    _run(tmp_path)
    err = capsys.readouterr().err
    assert "Warning: Claude Code's sign-in expires in 2 days" in err
    assert "claude auth login'` while no other run uses the volume." in err


def test_status_without_json(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def fake(cmd: list[str], **_kwargs: object) -> object:
        return type("Result", (), {"stdout": "oops", "stderr": "", "returncode": 0})()

    monkeypatch.setattr(subprocess, "run", fake)
    with pytest.raises(RuntimeError, match=r"\(exit code 0\)$"):
        claude_sandbox._authenticated("vm", ["msb"])  # pyright: ignore[reportPrivateUsage]


def test_command_without_model_or_effort() -> None:
    cmd = claude_sandbox.command("vm", ["msb"], executable="/bin/claude", model=None, effort=None)
    assert cmd[-1] == "--dangerously-skip-permissions"
    assert "--model" not in cmd and "--effort" not in cmd


def test_run_holds_the_volume_lock(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    held: list[bool] = []
    real = sandbox_volume.locked

    @contextlib.contextmanager
    def spy(volume: str) -> Generator[None]:
        with real(volume):
            held.append(volume == "claude-auth")
            yield
            # The VM is gone before the lock is released.
            held.append(json.loads((tmp_path / "calls").read_text().splitlines()[-1])[0] == "remove")

    monkeypatch.setattr(sandbox_volume, "locked", spy)
    _sign_in(tmp_path)
    _run(tmp_path)
    assert held == [True, True]


def test_lock_waits_for_another_run(capsys: pytest.CaptureFixture[str]) -> None:
    path = sandbox_volume.lock_path("claude-auth")
    path.parent.mkdir(parents=True, exist_ok=True)
    entered = threading.Event()
    with path.open("a") as other:
        fcntl.flock(other, fcntl.LOCK_EX)

        def run() -> None:
            with sandbox_volume.locked("claude-auth"):
                entered.set()

        thread = threading.Thread(target=run)
        thread.start()
        assert not entered.wait(0.5)
        fcntl.flock(other, fcntl.LOCK_UN)
        thread.join(5)
    assert entered.is_set()
    assert (
        "Waiting for another run that uses microsandbox volume claude-auth (press Ctrl-C to stop)"
        in capsys.readouterr().err
    )
    with sandbox_volume.locked("claude-auth"), path.open("a") as again, pytest.raises(BlockingIOError):
        fcntl.flock(again, fcntl.LOCK_EX | fcntl.LOCK_NB)


def test_login_script_resets_quietly(tmp_path: Path) -> None:
    (tmp_path / "planted\x1b[2J").write_text("planted")
    (tmp_path / ".credentials.json").write_text("{}")
    script = sandbox_volume.login_script(str(tmp_path), ".credentials.json", "echo signed in")
    result = subprocess.run(["sh", "-c", script], capture_output=True, text=True, check=True)
    assert result.stdout == "signed in\n"
    assert [path.name for path in tmp_path.iterdir()] == [".credentials.json"]


def test_lock_path_depends_on_the_user_alone(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "elsewhere"))
    assert real_lock_path("claude-auth") == tmp_path / ".cache" / "repoutils" / "claude-auth.lock"
