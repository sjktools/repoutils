import subprocess
from typing import Any

import pytest

from repoutils import cli
from repoutils.commands import agy_sandbox, agy_usage


def _completed(stdout: str = "", stderr: str = "", returncode: int = 0) -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess(["cmd"], returncode, stdout=stdout, stderr=stderr)


def test_build_command_host() -> None:
    assert agy_usage.build_command(sandbox=False, json_output=False) == ["agy", "-p", "/usage"]
    assert agy_usage.build_command(sandbox=False, json_output=True) == [
        "agy",
        "--output-format",
        "json",
        "-p",
        "/usage",
    ]


def test_build_command_sandbox() -> None:
    assert agy_usage.build_command(sandbox=True, json_output=False) == agy_sandbox.build_run_command(
        ["--", "agy", "-p", "/usage"]
    )
    assert agy_usage.build_command(sandbox=True, json_output=True) == agy_sandbox.build_run_command(
        ["--no-tty", "--", "agy", "--output-format", "json", "-p", "/usage"]
    )


def test_host_normal_mode(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[list[str]] = []

    def fail_ensure() -> None:
        raise AssertionError("ensure_volume should not be called without --sandbox")

    def fake_run(cmd: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        calls.append(cmd)
        assert "stdout" not in kwargs
        return _completed(returncode=0)

    monkeypatch.setattr(agy_sandbox, "ensure_volume", fail_ensure)
    monkeypatch.setattr(subprocess, "run", fake_run)

    assert cli.main(["agy-usage"]) == 0
    assert calls == [["agy", "-p", "/usage"]]


def test_sandbox_normal_mode_propagates_exit_code(monkeypatch: pytest.MonkeyPatch) -> None:
    ensured: list[bool] = []
    calls: list[list[str]] = []

    monkeypatch.setattr(agy_sandbox, "ensure_volume", lambda **_: ensured.append(True))

    def fake_run(cmd: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        calls.append(cmd)
        return _completed(returncode=5)

    monkeypatch.setattr(subprocess, "run", fake_run)

    assert cli.main(["agy-usage", "--sandbox"]) == 5
    assert ensured == [True]
    assert calls == [agy_sandbox.build_run_command(["--", "agy", "-p", "/usage"])]


@pytest.mark.parametrize("sandbox", [False, True])
def test_json_mode_pretty_prints(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], sandbox: bool
) -> None:
    ensured: list[bool] = []
    calls: list[list[str]] = []

    monkeypatch.setattr(agy_sandbox, "ensure_volume", lambda **_: ensured.append(True))

    def fake_run(cmd: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        calls.append(cmd)
        assert kwargs.get("stdout") == subprocess.PIPE
        assert kwargs.get("text") is True
        return _completed(stdout='{"plan":"pro","remaining":42}\n')

    monkeypatch.setattr(subprocess, "run", fake_run)

    argv = ["agy-usage", "--json", *(["--sandbox"] if sandbox else [])]
    assert cli.main(argv) == 0
    assert ensured == ([True] if sandbox else [])
    assert calls == [agy_usage.build_command(sandbox=sandbox, json_output=True)]
    assert capsys.readouterr().out == '{\n  "plan": "pro",\n  "remaining": 42\n}\n'


def test_json_mode_rejects_invalid_json(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    monkeypatch.setattr(subprocess, "run", lambda cmd, **kwargs: _completed(stdout="not json\n"))

    assert cli.main(["agy-usage", "--json"]) == 1
    out, err = capsys.readouterr()
    assert out == ""
    assert "repoutils agy-usage: output is not valid JSON:" in err


@pytest.mark.parametrize(("stdout", "expected_err"), [("error details\n", "error details\n"), ("", "")])
def test_json_mode_propagates_nonzero_exit(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], stdout: str, expected_err: str
) -> None:
    monkeypatch.setattr(subprocess, "run", lambda cmd, **kwargs: _completed(stdout=stdout, returncode=7))

    assert cli.main(["agy-usage", "--json"]) == 7
    out, err = capsys.readouterr()
    assert out == ""
    assert err == expected_err


def test_handles_missing_executable(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    def raise_not_found(cmd: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        raise FileNotFoundError("No such file or directory: 'agy'")

    monkeypatch.setattr(subprocess, "run", raise_not_found)

    assert cli.main(["agy-usage"]) == 1
    assert "repoutils agy-usage: can't run agy:" in capsys.readouterr().err


@pytest.mark.parametrize(("stderr", "expected_prefix"), [("volume error\n", "volume error\n"), (None, "")])
def test_handles_ensure_volume_error(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    stderr: str | None,
    expected_prefix: str,
) -> None:
    def raise_error(**_: Any) -> None:
        raise subprocess.CalledProcessError(2, ["uvx"], stderr=stderr)

    monkeypatch.setattr(agy_sandbox, "ensure_volume", raise_error)

    assert cli.main(["agy-usage", "--sandbox"]) == 2
    assert capsys.readouterr().err == f"{expected_prefix}repoutils agy-usage: command failed with exit code 2\n"


def test_sandbox_microsandbox_version(monkeypatch: pytest.MonkeyPatch) -> None:
    msb_cmds: list[list[str]] = []
    monkeypatch.setattr(agy_sandbox, "ensure_volume", lambda **kw: msb_cmds.append(list(kw["msb_cmd"])))
    calls: list[list[str]] = []

    def fake_run(cmd: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        calls.append(cmd)
        return _completed()

    monkeypatch.setattr(subprocess, "run", fake_run)
    assert cli.main(["agy-usage", "--sandbox", "--microsandbox-version", "0.7.14"]) == 0
    assert msb_cmds == [["uvx", "microsandbox==0.7.14"]]
    assert calls == [
        agy_sandbox.build_run_command(["--", "agy", "-p", "/usage"], msb_cmd=["uvx", "microsandbox==0.7.14"])
    ]


def test_microsandbox_version_needs_sandbox(capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main(["agy-usage", "--microsandbox-version", "0.7.14"]) == 1
    assert "--microsandbox-version needs --sandbox" in capsys.readouterr().err
