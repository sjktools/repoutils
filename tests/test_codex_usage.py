import json
import subprocess
import sys
from importlib.metadata import PackageNotFoundError
from types import SimpleNamespace
from typing import Any

import pytest

from repoutils import cli
from repoutils.commands import codex_usage

SAMPLE_ACCOUNT: dict[str, Any] = {
    "account": {
        "type": "chatgpt",
        "email": "user@domain.com",
        "planType": "plus",
        "workspaceName": None,
    },
    "userId": "user-4ABCEffghHiJkmoPQTuVWyYZ",
    "requiresOpenaiAuth": True,
    "workspaceRouting": {
        "chatgptAccountId": "7d165fe7-e285-48d7-99a1-399f6ff2b7a6",
        "backendOrigin": "https://chatgpt.com",
        "accountRoutingOverride": "NO_CONSTRAINT",
    },
}

SAMPLE_RATE_LIMITS: dict[str, Any] = {
    "ordinaryUsageAllowed": True,
    "rateLimits": {
        "limitId": "codex",
        "limitName": None,
        "normalModelSlug": None,
        "primary": {
            "usedPercent": 0,
            "windowDurationMins": 300,
            "resetsAt": 1797123498,
        },
        "secondary": {
            "usedPercent": 1,
            "windowDurationMins": 10080,
            "resetsAt": 1797662631,
        },
        "credits": {
            "hasCredits": False,
            "unlimited": False,
            "balance": "0",
        },
        "individualLimit": None,
        "spendControlReached": False,
        "planType": "plus",
        "rateLimitReachedType": None,
    },
    "rateLimitsByLimitId": {
        "codex": {
            "limitId": "codex",
            "limitName": None,
            "normalModelSlug": None,
            "primary": {
                "usedPercent": 0,
                "windowDurationMins": 300,
                "resetsAt": 1797123498,
            },
            "secondary": {
                "usedPercent": 1,
                "windowDurationMins": 10080,
                "resetsAt": 1797662631,
            },
            "credits": {
                "hasCredits": False,
                "unlimited": False,
                "balance": "0",
            },
            "individualLimit": None,
            "spendControlReached": False,
            "planType": "plus",
            "rateLimitReachedType": None,
        }
    },
    "rateLimitResetCredits": {
        "availableCount": 0,
        "credits": [],
    },
    "accountId": "7d165fe7-e285-48d7-99a1-399f6ff2b7a6",
    "rateLimitUpsell": None,
}

SAMPLE_USAGE: dict[str, Any] = {
    "summary": {
        "lifetimeTokens": 1147087,
        "peakDailyTokens": 1147087,
        "longestRunningTurnSec": 197,
        "currentStreakDays": 1,
        "longestStreakDays": 1,
    },
    "dailyUsageBuckets": [
        {
            "startDate": "2026-10-11",
            "tokens": 1147087,
        }
    ],
    "threadUsage": None,
}


def _python_cmd(script: str) -> list[str]:
    return [sys.executable, "-c", script]


def _fake_server_script(
    responses: dict[str, dict[str, Any]],
    *,
    extra_before: list[str] | None = None,
    stderr_lines: list[str] | None = None,
    close_stderr_early: bool = False,
    chunked: bool = False,
    exit_after: str | None = None,
    close_stdin: bool = False,
) -> str:
    return (
        "import json, os, sys, time\n"
        f"responses = {responses!r}\n"
        f"extra_before = {extra_before or []!r}\n"
        f"stderr_lines = {stderr_lines or []!r}\n"
        f"close_stderr_early = {close_stderr_early!r}\n"
        f"chunked = {chunked!r}\n"
        f"exit_after = {exit_after!r}\n"
        "for line in stderr_lines:\n"
        "    sys.stderr.write(line)\n"
        "sys.stderr.flush()\n"
        "if close_stderr_early:\n"
        "    sys.stderr.close()\n"
        "methods = ['initialize', 'initialized', 'account/read', 'account/rateLimits/read', 'account/usage/read']\n"
        "for index, raw in enumerate(sys.stdin):\n"
        "    msg = json.loads(raw)\n"
        "    method = msg.get('method')\n"
        "    assert method == methods[index]\n"
        "    if method == 'initialized':\n"
        "        assert 'id' not in msg and msg['params'] == {}\n"
        "        continue\n"
        "    req_id = msg['id']\n"
        "    if method == 'initialize':\n"
        "        info = msg['params']['clientInfo']\n"
        "        assert info['name'] == 'repoutils' and info['title'] == 'repoutils codex-usage'\n"
        "        assert isinstance(info['version'], str) and info['version']\n"
        "        reply = {'id': req_id, 'result': {'serverInfo': {'name': 'codex'}}}\n"
        "    else:\n"
        "        assert msg['params'] == (None if method == 'account/rateLimits/read' else {})\n"
        "        for extra in extra_before:\n"
        "            sys.stdout.write(extra + '\\n')\n"
        "            sys.stdout.flush()\n"
        "        spec = responses.get(method, {'result': {}})\n"
        "        reply = {'id': req_id, **spec}\n"
        # Close the read end before replying so the next request always hits a broken pipe.
        f"    if exit_after == method and {close_stdin!r}:\n"
        "        os.close(0)\n"
        "    payload = json.dumps(reply) + '\\n'\n"
        "    if chunked:\n"
        "        mid = len(payload) // 2\n"
        "        sys.stdout.write(payload[:mid])\n"
        "        sys.stdout.flush()\n"
        "        time.sleep(0.01)\n"
        "        sys.stdout.write(payload[mid:])\n"
        "    else:\n"
        "        sys.stdout.write(payload)\n"
        "    sys.stdout.flush()\n"
        "    if exit_after == method:\n"
        f"        if not {close_stdin!r}:\n"
        "            sys.stdin.readline()\n"
        "        sys.exit(2)\n"
    )


def test_collect_usage_happy_path_json(capsys: pytest.CaptureFixture[str]) -> None:
    script = _fake_server_script(
        {
            "account/read": {"result": SAMPLE_ACCOUNT},
            "account/rateLimits/read": {"result": SAMPLE_RATE_LIMITS},
            "account/usage/read": {"result": SAMPLE_USAGE},
        }
    )
    assert codex_usage.main(json_output=True, cmd=_python_cmd(script), timeout=5.0) == 0
    out, err = capsys.readouterr()
    assert err == ""
    assert json.loads(out) == {
        "ok": True,
        "account": SAMPLE_ACCOUNT,
        "rate_limits": SAMPLE_RATE_LIMITS,
        "usage": SAMPLE_USAGE,
        "errors": {},
    }


def test_collect_usage_happy_path_human_readable(capsys: pytest.CaptureFixture[str]) -> None:
    script = _fake_server_script(
        {
            "account/read": {"result": SAMPLE_ACCOUNT},
            "account/rateLimits/read": {"result": SAMPLE_RATE_LIMITS},
            "account/usage/read": {"result": SAMPLE_USAGE},
        }
    )
    assert codex_usage.main(json_output=False, cmd=_python_cmd(script), timeout=5.0) == 0
    out, err = capsys.readouterr()
    assert err == ""
    assert "Account:" in out
    assert "Email: user@domain.com" in out
    assert "Plan: plus" in out
    assert "Type: chatgpt" in out
    assert "Rate limits:" in out
    assert "Primary (5h): 0% used, resets 2026-12-13 00:58 UTC" in out
    assert "Secondary (7d): 1% used, resets 2026-12-19 06:43 UTC" in out
    assert "Credits: none" in out
    assert "Usage:" in out
    assert "Lifetime tokens: 1,147,087" in out
    assert "Peak daily tokens: 1,147,087" in out
    assert "Longest turn: 197s" in out
    assert "Streak: 1d current, 1d longest" in out
    assert "2026-10-11: 1,147,087 tokens" in out


def test_interleaved_notifications_blank_lines_chunked_and_large_stderr() -> None:
    script = _fake_server_script(
        {
            "account/read": {"result": {"account": {"email": "a@b.c"}}},
            "account/rateLimits/read": {"result": None},
            "account/usage/read": {"result": {}},
        },
        extra_before=[
            "",
            json.dumps({"method": "notification/ping", "params": {}}),
            json.dumps({"id": 999, "result": {"ignored": True}}),
        ],
        stderr_lines=["x" * 70000 + "\n"],
        close_stderr_early=True,
        chunked=True,
    )
    data = codex_usage.collect_usage(cmd=_python_cmd(script), timeout=5.0)
    assert data["ok"] is True
    assert data["account"] == {"account": {"email": "a@b.c"}}
    assert data["rate_limits"] == {}
    assert data["usage"] == {}
    assert data["errors"] == {}


def test_partial_endpoint_error(capsys: pytest.CaptureFixture[str]) -> None:
    script = _fake_server_script(
        {
            "account/read": {"result": SAMPLE_ACCOUNT},
            "account/rateLimits/read": {"error": {"code": -32000, "message": "rate limit unavailable"}},
            "account/usage/read": {"result": SAMPLE_USAGE},
        }
    )
    assert codex_usage.main(json_output=False, cmd=_python_cmd(script), timeout=5.0) == 1
    out, err = capsys.readouterr()
    assert "Email: user@domain.com" in out
    assert "Lifetime tokens: 1,147,087" in out
    assert "repoutils codex-usage: rate_limits: account/rateLimits/read failed:" in err


def test_partial_endpoint_error_json(capsys: pytest.CaptureFixture[str]) -> None:
    script = _fake_server_script(
        {
            "account/read": {"result": SAMPLE_ACCOUNT},
            "account/rateLimits/read": {"result": ["not", "a", "dict"]},
            "account/usage/read": {"result": SAMPLE_USAGE},
        }
    )
    assert codex_usage.main(json_output=True, cmd=_python_cmd(script), timeout=5.0) == 1
    data = json.loads(capsys.readouterr().out)
    assert data["ok"] is False
    assert data["account"] == SAMPLE_ACCOUNT
    assert data["rate_limits"] is None
    assert data["usage"] == SAMPLE_USAGE
    assert "unexpected result: list" in data["errors"]["rate_limits"]


def test_handshake_failure_sets_fatal_error() -> None:
    script = (
        "import json, sys\n"
        "msg = json.loads(sys.stdin.readline())\n"
        "sys.stdout.write(json.dumps({'id': msg['id'], 'error': 'bad handshake'}) + '\\n')\n"
        "sys.stdout.flush()\n"
    )
    data = codex_usage.collect_usage(cmd=_python_cmd(script), timeout=5.0)
    assert data["ok"] is False
    assert "initialize failed: bad handshake" in data["errors"]["fatal"]


@pytest.mark.parametrize("stream", ["stdin", "stdout"])
def test_server_crash_mid_session_short_circuits_and_includes_stderr(stream: str) -> None:
    script = _fake_server_script(
        {"account/read": {"result": SAMPLE_ACCOUNT}},
        stderr_lines=["fatal backend crash\n"],
        exit_after="account/read",
        close_stdin=stream == "stdin",
    )
    data = codex_usage.collect_usage(cmd=_python_cmd(script), timeout=5.0)
    assert data["ok"] is False
    assert data["account"] == SAMPLE_ACCOUNT
    assert data["rate_limits"] is None
    assert data["usage"] is None
    assert list(data["errors"]) == ["rate_limits"]
    assert f"closed {stream} unexpectedly" in data["errors"]["rate_limits"]
    assert "fatal backend crash" in data["errors"]["rate_limits"]


def test_server_eof_without_stderr() -> None:
    data = codex_usage.collect_usage(cmd=_python_cmd("import sys; sys.stdin.readline()"), timeout=5.0)
    assert data["ok"] is False
    assert data["errors"]["fatal"] == "codex app-server closed stdout unexpectedly"


@pytest.mark.parametrize(
    ("stdout_line", "expected"),
    [
        ("not-json\n", "invalid JSON"),
        ("[1, 2, 3]\n", "unexpected JSON value: list"),
    ],
)
def test_invalid_stdout_json(stdout_line: str, expected: str) -> None:
    script = f"import sys\nsys.stdin.readline()\nsys.stdout.write({stdout_line!r})\nsys.stdout.flush()\n"
    data = codex_usage.collect_usage(cmd=_python_cmd(script), timeout=5.0)
    assert data["ok"] is False
    assert expected in data["errors"]["fatal"]


def test_timeout_and_kill_fallback(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(codex_usage, "_TERMINATE_TIMEOUT", 0.05)
    script = "import signal, time\nsignal.signal(signal.SIGTERM, signal.SIG_IGN)\ntime.sleep(30)\n"
    data = codex_usage.collect_usage(cmd=_python_cmd(script), timeout=0.1)
    assert data["ok"] is False
    assert "Timed out waiting for codex app-server response" in data["errors"]["fatal"]


def test_missing_executable(capsys: pytest.CaptureFixture[str]) -> None:
    cmd = ["no-such-codex-binary-for-test"]
    assert codex_usage.main(json_output=False, cmd=cmd) == 1
    out, err = capsys.readouterr()
    assert out == ""
    assert "repoutils codex-usage: fatal: can't run no-such-codex-binary-for-test:" in err

    assert codex_usage.main(json_output=True, cmd=cmd) == 1
    data = json.loads(capsys.readouterr().out)
    assert data["ok"] is False
    assert "can't run no-such-codex-binary-for-test:" in data["errors"]["fatal"]


def test_json_rpc_client_requires_pipes() -> None:
    proc = subprocess.Popen(_python_cmd("pass"))
    try:
        with pytest.raises(RuntimeError, match="pipes are not available"):
            codex_usage.JsonRpcClient(proc)
    finally:
        proc.wait()


def test_client_version_fallback(monkeypatch: pytest.MonkeyPatch) -> None:
    def raise_not_found(_: str) -> str:
        raise PackageNotFoundError("repoutils")

    monkeypatch.setattr(codex_usage, "package_version", raise_not_found)
    assert codex_usage._client_version() == "0.0.0"


@pytest.mark.parametrize("bad_timeout", ["0", "-1", "nan", "inf"])
def test_cli_rejects_invalid_timeout(capsys: pytest.CaptureFixture[str], bad_timeout: str) -> None:
    assert cli.main(["codex-usage", "--timeout", bad_timeout]) == 1
    assert "--timeout must be a positive finite number" in capsys.readouterr().err


def test_cli_passes_options_to_main(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[bool, float]] = []

    def fake_main(*, json_output: bool = False, timeout: float = codex_usage.DEFAULT_TIMEOUT, **_: Any) -> int:
        calls.append((json_output, timeout))
        return 0

    monkeypatch.setattr(codex_usage, "main", fake_main)
    assert cli.main(["codex-usage", "--json", "--timeout", "2.5"]) == 0
    assert calls == [(True, 2.5)]


def test_format_usage_variants() -> None:
    data: dict[str, Any] = {
        "account": {
            "account": {
                "email": "a@example.com",
                "planType": "pro",
                "type": "chatgpt",
                "workspaceName": "Acme",
            }
        },
        "rate_limits": {
            "ordinaryUsageAllowed": False,
            "rateLimitsByLimitId": {
                "codex": {
                    "limitName": "Codex",
                    "primary": {"usedPercent": 50, "windowDurationMins": 45},
                    "secondary": {"usedPercent": 10, "windowDurationMins": 90},
                    "credits": {"unlimited": True},
                    "spendControlReached": True,
                },
                "extra": {
                    "primary": {"usedPercent": 20},
                    "credits": {"hasCredits": True, "balance": "12.50"},
                },
                "other": {
                    "credits": {"hasCredits": True},
                },
            },
        },
        "usage": {
            "summary": {
                "lifetimeTokens": 500,
                "peakDailyTokens": True,  # ignored bool
                "longestRunningTurnSec": 10,
                "currentStreakDays": 2,
                "longestStreakDays": 5,
            },
            "dailyUsageBuckets": [
                *[{"startDate": f"2026-10-0{i}", "tokens": i * 10} for i in range(1, 10)],
            ],
        },
    }
    text = codex_usage.format_usage(data)
    assert "Workspace: Acme" in text
    assert "Ordinary usage allowed: no" in text
    assert "Codex (codex):" in text
    assert "Primary (45m): 50% used" in text
    assert "Secondary (90m): 10% used" in text
    assert "Credits: unlimited" in text
    assert "Spend control reached: yes" in text
    assert "extra:" in text
    assert "Credits: 12.50" in text
    assert "other:" in text
    assert "Credits: available" in text
    assert "Peak daily tokens" not in text
    assert "2026-10-01" not in text
    assert "2026-10-03: 30 tokens" in text
    mixed = ["not-a-dict", {"startDate": "bad", "tokens": True}, {"startDate": "today", "tokens": 1}]
    assert (
        codex_usage.format_usage({"usage": {"dailyUsageBuckets": mixed}})
        == "Usage:\n  Daily usage:\n    today: 1 tokens"
    )
    assert "2026-10-09: 90 tokens" in text


def test_format_usage_fallback_and_empty_sections() -> None:
    # Falls back to rateLimits when rateLimitsByLimitId is absent.
    fallback = codex_usage.format_usage(
        {
            "account": {},
            "rate_limits": {"rateLimits": {"primary": {"usedPercent": 5}}},
            "usage": {"summary": {}, "dailyUsageBuckets": []},
        }
    )
    assert fallback == "Rate limits:\n  Primary: 5% used"
    # Completely empty sections produce empty string.
    assert codex_usage.format_usage({"account": None, "rate_limits": {}, "usage": {}}) == ""


@pytest.mark.parametrize("timestamp", [1797100000000, 10**100, float("inf"), float("nan")])
def test_invalid_reset_preserves_percentage(timestamp: int | float) -> None:
    limits = {"primary": {"usedPercent": 42, "resetsAt": timestamp}}
    assert codex_usage.format_usage({"rate_limits": {"rateLimits": limits}}) == "Rate limits:\n  Primary: 42% used"


@pytest.mark.parametrize("entry", [None, {}, {"primary": {}}, {"secondary": {"resetsAt": 10**100}}])
def test_unusable_limits_fall_back(entry: object) -> None:
    limits = {
        "ordinaryUsageAllowed": False,
        "rateLimitsByLimitId": {"codex": entry},
        "rateLimits": {"primary": {"usedPercent": 42}},
    }
    assert codex_usage.format_usage({"rate_limits": limits}) == (
        "Rate limits:\n  Ordinary usage allowed: no\n  Primary: 42% used"
    )


@pytest.mark.parametrize("limit", [4, 8192])
def test_broken_pipe_drains_pending_stderr(monkeypatch: pytest.MonkeyPatch, limit: int) -> None:
    monkeypatch.setattr(codex_usage, "_MAX_STDERR_BYTES", limit)
    script = "import sys; sys.stdin.readline(); sys.stderr.write('late crash' + 'x' * 4096)"
    with subprocess.Popen(
        _python_cmd(script), stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, bufsize=0
    ) as proc:
        client = codex_usage.JsonRpcClient(proc)
        try:
            client.send({"method": "initialized"})
            proc.wait(timeout=5)
            with pytest.raises(EOFError) as error:
                client.send({"id": 2})
            assert str(error.value).endswith(": " + ("late crash" + "x" * 4096)[:limit])
            assert proc.stderr is not None
            assert proc.stderr.read() == (b"x" * 10 if limit == 4 else b"")
        finally:
            client.close()


def test_notification_does_not_extend_deadline(monkeypatch: pytest.MonkeyPatch) -> None:

    ticks = iter([0.0, 0.1, 1.1])
    monkeypatch.setattr(codex_usage, "time", SimpleNamespace(monotonic=lambda: next(ticks)))
    script = """import sys
sys.stdin.readline()
print('{"method":"notification/ping"}', flush=True)
sys.stdin.readline()
"""
    data = codex_usage.collect_usage(cmd=_python_cmd(script), timeout=1)
    assert data["errors"] == {"fatal": "Timed out waiting for codex app-server response"}


def test_empty_command_returns_fatal_error() -> None:
    data = codex_usage.collect_usage(cmd=[])
    assert data["ok"] is False
    assert data["errors"] == {"fatal": "codex app-server command cannot be empty"}
