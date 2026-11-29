import base64
import json
import os
import stat
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from repoutils import cli
from repoutils.commands import agy_sandbox


class _ExecCalled(BaseException):
    def __init__(self, file: str, cmd: list[str]) -> None:
        self.file = file
        self.cmd = cmd


def _completed(stdout: str = "", stderr: str = "", returncode: int = 0) -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess(["cmd"], returncode, stdout=stdout, stderr=stderr)


@pytest.mark.parametrize(
    ("stdout", "expected"),
    [
        ('{"volumes": [{"name": "agy-auth"}]}', True),
        ('{"volumes": [{"name": "other"}]}', False),
        ('["agy-auth", "other"]', True),
        ('["other"]', False),
        ("", False),
        ('{"volumes": null}', False),
        ("123", False),
    ],
)
def test_volume_exists(monkeypatch: pytest.MonkeyPatch, stdout: str, expected: bool) -> None:
    calls: list[list[str]] = []

    def fake_run(cmd: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        calls.append(cmd)
        return _completed(stdout=stdout)

    monkeypatch.setattr(subprocess, "run", fake_run)
    assert agy_sandbox.volume_exists("agy-auth") is expected
    assert calls == [["uvx", "microsandbox", "volume", "list", "--format=json"]]


def test_remove_volume_rm_succeeds(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    calls: list[list[str]] = []

    def fake_run(cmd: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        calls.append(cmd)
        return _completed(returncode=0)

    monkeypatch.setattr(subprocess, "run", fake_run)
    agy_sandbox.remove_volume("agy-auth")
    assert calls == [["uvx", "microsandbox", "volume", "rm", "agy-auth"]]
    assert capsys.readouterr().err == ""


def test_remove_volume_falls_back_to_delete(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    calls: list[list[str]] = []

    def fake_run(cmd: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        calls.append(cmd)
        return _completed(returncode=0 if cmd[3] == "delete" else 1)

    monkeypatch.setattr(subprocess, "run", fake_run)
    agy_sandbox.remove_volume("agy-auth")
    assert calls == [
        ["uvx", "microsandbox", "volume", "rm", "agy-auth"],
        ["uvx", "microsandbox", "volume", "delete", "agy-auth"],
    ]
    assert capsys.readouterr().err == ""


def test_remove_volume_warns_when_all_fail(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    monkeypatch.setattr(subprocess, "run", lambda cmd, **kwargs: _completed(returncode=1))
    agy_sandbox.remove_volume("agy-auth")
    assert "Warning: failed to remove partially created volume 'agy-auth'." in capsys.readouterr().err


def test_load_host_token_darwin_base64(monkeypatch: pytest.MonkeyPatch) -> None:
    token = b'{"access_token": "abc"}'
    encoded = "go-keyring-base64:" + base64.b64encode(token).decode("ascii")
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(subprocess, "run", lambda cmd, **kwargs: _completed(stdout=encoded + "\n"))
    assert agy_sandbox.load_host_token() == token


def test_load_host_token_darwin_invalid_base64(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(subprocess, "run", lambda cmd, **kwargs: _completed(stdout="go-keyring-base64:!!!not-b64"))
    assert agy_sandbox.load_host_token() is None


def test_load_host_token_darwin_plain_json(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(subprocess, "run", lambda cmd, **kwargs: _completed(stdout='{"token": 1}\n'))
    assert agy_sandbox.load_host_token() == b'{"token": 1}'


def test_load_host_token_darwin_missing_or_invalid(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(subprocess, "run", lambda cmd, **kwargs: _completed(returncode=44))
    assert agy_sandbox.load_host_token() is None

    monkeypatch.setattr(subprocess, "run", lambda cmd, **kwargs: _completed(stdout="not json"))
    assert agy_sandbox.load_host_token() is None

    monkeypatch.setattr(subprocess, "run", lambda cmd, **kwargs: _completed(stdout='["not", "a", "dict"]'))
    assert agy_sandbox.load_host_token() is None

    monkeypatch.setattr(subprocess, "run", lambda cmd, **kwargs: _completed(stdout="   "))
    assert agy_sandbox.load_host_token() is None


def test_load_host_token_linux(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))
    assert agy_sandbox.load_host_token() is None

    token_file = tmp_path / ".gemini" / "antigravity-cli" / "antigravity-oauth-token"
    token_file.parent.mkdir(parents=True)
    token_file.write_bytes(b'{"access_token": "xyz"}')
    assert agy_sandbox.load_host_token() == b'{"access_token": "xyz"}'

    token_file.write_bytes(b"\xff\xfe")
    assert agy_sandbox.load_host_token() is None


def test_seed_volume_with_token(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[list[str]] = []
    mounted_files: list[Path] = []

    def fake_run(cmd: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        calls.append(cmd)
        if cmd[2] == "run":
            for i, part in enumerate(cmd):
                if part == "--mount-file":
                    host_path = Path(cmd[i + 1].split(":")[0])
                    assert host_path.is_file()
                    assert stat.S_IMODE(host_path.stat().st_mode) == 0o600
                    mounted_files.append(host_path)
            assert json.loads(mounted_files[0].read_text()) == agy_sandbox.INITIAL_SETTINGS
            assert json.loads(mounted_files[1].read_text()) == agy_sandbox.INITIAL_ONBOARDING
            assert json.loads(mounted_files[2].read_text()) == {"token": "secret"}
        return _completed()

    monkeypatch.setattr(subprocess, "run", fake_run)
    agy_sandbox.seed_volume("agy-auth", b'{"token": "secret"}')

    assert calls[0] == ["uvx", "microsandbox", "volume", "create", "agy-auth"]
    assert len(calls) == 2
    assert len(mounted_files) == 3
    assert "antigravity-oauth-token" in calls[1][-1]
    for path in mounted_files:
        assert not path.exists()


def test_seed_volume_without_token(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[list[str]] = []

    def fake_run(cmd: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        calls.append(cmd)
        return _completed()

    monkeypatch.setattr(subprocess, "run", fake_run)
    agy_sandbox.seed_volume("agy-auth", None)

    assert len(calls) == 2
    assert calls[1].count("--mount-file") == 2
    assert "antigravity-oauth-token" not in calls[1][-1]


def test_seed_volume_removes_volume_and_cleans_temp_files_on_error(monkeypatch: pytest.MonkeyPatch) -> None:
    mounted_files: list[Path] = []
    removed: list[str] = []

    def fake_run(cmd: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        if cmd[2] == "run":
            for i, part in enumerate(cmd):
                if part == "--mount-file":
                    mounted_files.append(Path(cmd[i + 1].split(":")[0]))
            raise subprocess.CalledProcessError(1, cmd, stderr="boom")
        return _completed()

    monkeypatch.setattr(subprocess, "run", fake_run)
    monkeypatch.setattr(agy_sandbox, "remove_volume", removed.append)

    with pytest.raises(subprocess.CalledProcessError):
        agy_sandbox.seed_volume("agy-auth", None)

    assert removed == ["agy-auth"]
    assert len(mounted_files) == 2
    for path in mounted_files:
        assert not path.exists()


@pytest.mark.parametrize(
    ("args", "expected_tail"),
    [
        ([], ["sbx/antigravity-image:latest"]),
        (["-v", "/a:/b"], ["-v", "/a:/b", "sbx/antigravity-image:latest"]),
        (["-v", "/a:/b", "--", "--help"], ["-v", "/a:/b", "sbx/antigravity-image:latest", "--", "--help"]),
        (["--", "chat"], ["sbx/antigravity-image:latest", "--", "chat"]),
    ],
)
def test_build_run_command(args: list[str], expected_tail: list[str]) -> None:
    cmd = agy_sandbox.build_run_command(args)
    assert cmd[:8] == [
        "uvx",
        "microsandbox",
        "run",
        "-e",
        "TINI_SUBREAPER=1",
        "--mount-owned",
        "/home/agent/.gemini:uid=1000,gid=1000",
        "--mount-named",
    ]
    assert cmd[8] == "agy-auth:/home/agent/.gemini/antigravity-cli:uid=1000,gid=1000"
    assert cmd[9:] == expected_tail


def test_main_existing_volume_execs(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    monkeypatch.setattr(agy_sandbox, "volume_exists", lambda name: True)

    def fake_execvp(file: str, args: list[str]) -> None:
        raise _ExecCalled(file, args)

    monkeypatch.setattr(os, "execvp", fake_execvp)

    with pytest.raises(_ExecCalled) as exc_info:
        cli.main(["agy-sandbox", "-v", "/work:/work", "--", "--help"])

    assert exc_info.value.file == "uvx"
    assert exc_info.value.cmd[-4:] == ["/work:/work", agy_sandbox.IMAGE, "--", "--help"]
    assert capsys.readouterr().err == ""


@pytest.mark.parametrize(
    ("token", "expected_msg"),
    [
        (b'{"a": 1}', "Initializing named volume 'agy-auth' with host token, settings.json, and onboarding.json..."),
        (None, "No valid local token found; initializing 'agy-auth' with settings.json and onboarding.json only."),
    ],
)
def test_main_seeds_missing_volume(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    token: bytes | None,
    expected_msg: str,
) -> None:
    seeded: list[tuple[str, bytes | None]] = []
    monkeypatch.setattr(agy_sandbox, "volume_exists", lambda name: False)
    monkeypatch.setattr(agy_sandbox, "load_host_token", lambda: token)
    monkeypatch.setattr(agy_sandbox, "seed_volume", lambda name, t: seeded.append((name, t)))

    def fake_execvp(file: str, args: list[str]) -> None:
        raise _ExecCalled(file, args)

    monkeypatch.setattr(os, "execvp", fake_execvp)

    with pytest.raises(_ExecCalled):
        cli.main(["agy-sandbox"])

    assert seeded == [("agy-auth", token)]
    assert expected_msg in capsys.readouterr().err


def test_main_handles_missing_uvx(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    def raise_not_found(name: str) -> bool:
        raise FileNotFoundError("No such file or directory: 'uvx'")

    monkeypatch.setattr(agy_sandbox, "volume_exists", raise_not_found)
    assert cli.main(["agy-sandbox"]) == 1
    assert "repoutils agy-sandbox: can't run uvx:" in capsys.readouterr().err


def test_main_handles_called_process_error(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    def raise_error(name: str) -> bool:
        raise subprocess.CalledProcessError(2, ["uvx"], stderr="microsandbox failed\n")

    monkeypatch.setattr(agy_sandbox, "volume_exists", raise_error)
    assert cli.main(["agy-sandbox"]) == 2
    err = capsys.readouterr().err
    assert "microsandbox failed\n" in err
    assert "repoutils agy-sandbox: command failed with exit code 2" in err


def test_main_handles_called_process_error_without_stderr(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def raise_error(name: str) -> bool:
        raise subprocess.CalledProcessError(3, ["uvx"])

    monkeypatch.setattr(agy_sandbox, "volume_exists", raise_error)
    assert cli.main(["agy-sandbox"]) == 3
    assert capsys.readouterr().err == "repoutils agy-sandbox: command failed with exit code 3\n"
