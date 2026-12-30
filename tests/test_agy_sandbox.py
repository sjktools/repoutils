import argparse
import base64
import hashlib
import json
import os
import shutil
import stat
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from repoutils import cli, config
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
        ('[{"name": "other"}, {"name": "agy-auth", "kind": "dir"}]', True),
        ('[{"name": "other"}]', False),
        ('["agy-auth"]', False),
        ("[]", False),
        ("", False),
        ('{"name": "agy-auth"}', False),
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


def test_remove_volume_succeeds(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    calls: list[list[str]] = []

    def fake_run(cmd: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        calls.append(cmd)
        return _completed(returncode=0)

    monkeypatch.setattr(subprocess, "run", fake_run)
    agy_sandbox.remove_volume("agy-auth")
    assert calls == [["uvx", "microsandbox", "volume", "remove", "agy-auth"]]
    assert capsys.readouterr().err == ""


def test_remove_volume_warns_when_it_fails(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    monkeypatch.setattr(subprocess, "run", lambda cmd, **kwargs: _completed(returncode=1))
    agy_sandbox.remove_volume("agy-auth")
    err = capsys.readouterr().err
    assert "Warning: failed to remove partially created volume 'agy-auth'." in err
    assert "Remove it with `uvx microsandbox volume remove agy-auth` before you retry." in err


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

    assert calls[0] == ["uvx", "microsandbox", "volume", "create", "--quiet", "agy-auth"]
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
    monkeypatch.setattr(agy_sandbox, "remove_volume", lambda name, **_: removed.append(name))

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


def test_build_create_command() -> None:
    assert agy_sandbox.build_create_command("box", ["--mount-dir", "/a:/b"]) == [
        "uvx",
        "microsandbox",
        "create",
        "--quiet",
        "--name",
        "box",
        "-e",
        "TINI_SUBREAPER=1",
        "--mount-owned",
        "/home/agent/.gemini:uid=1000,gid=1000",
        "--mount-named",
        "agy-auth:/home/agent/.gemini/antigravity-cli:uid=1000,gid=1000",
        "--mount-dir",
        "/a:/b",
        "sbx/antigravity-image:latest",
    ]


def test_main_existing_volume_execs(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    monkeypatch.setattr(agy_sandbox, "volume_exists", lambda name, **_: True)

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
    monkeypatch.setattr(agy_sandbox, "volume_exists", lambda name, **_: False)
    monkeypatch.setattr(agy_sandbox, "load_host_token", lambda: token)
    monkeypatch.setattr(agy_sandbox, "seed_volume", lambda name, t, **_: seeded.append((name, t)))

    def fake_execvp(file: str, args: list[str]) -> None:
        raise _ExecCalled(file, args)

    monkeypatch.setattr(os, "execvp", fake_execvp)

    with pytest.raises(_ExecCalled):
        cli.main(["agy-sandbox"])

    assert seeded == [("agy-auth", token)]
    assert expected_msg in capsys.readouterr().err


def test_main_handles_missing_uvx(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    def raise_not_found(name: str, **_: Any) -> bool:
        raise FileNotFoundError("No such file or directory: 'uvx'")

    monkeypatch.setattr(agy_sandbox, "volume_exists", raise_not_found)
    assert cli.main(["agy-sandbox"]) == 1
    assert "repoutils agy-sandbox: can't run uvx:" in capsys.readouterr().err


def test_main_handles_called_process_error(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    def raise_error(name: str, **_: Any) -> bool:
        raise subprocess.CalledProcessError(2, ["uvx"], stderr="microsandbox failed\n")

    monkeypatch.setattr(agy_sandbox, "volume_exists", raise_error)
    assert cli.main(["agy-sandbox"]) == 2
    err = capsys.readouterr().err
    assert "microsandbox failed\n" in err
    assert "repoutils agy-sandbox: command failed with exit code 2" in err


def test_main_handles_called_process_error_without_stderr(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def raise_error(name: str, **_: Any) -> bool:
        raise subprocess.CalledProcessError(3, ["uvx"])

    monkeypatch.setattr(agy_sandbox, "volume_exists", raise_error)
    assert cli.main(["agy-sandbox"]) == 3
    assert capsys.readouterr().err == "repoutils agy-sandbox: command failed with exit code 3\n"


GH = agy_sandbox.install_gh_step()


def setup_args(*argv: str) -> argparse.Namespace:
    parser = argparse.ArgumentParser()
    parser.add_argument("--isolate", action="store_true")
    agy_sandbox.add_setup_arguments(parser)
    return parser.parse_args(list(argv))


@pytest.mark.parametrize(
    ("files", "expected"),
    [
        ({}, [GH, "uv tool install rust-just"]),
        ({"justfile": "default:\n"}, [GH, "uv tool install rust-just"]),
        ({"justfile": "set minimum-version := '1.58.0'\n"}, [GH, "uv tool install rust-just==1.58.0"]),
        (
            {"justfile": "set minimum-version := '1.0; rm -rf /'\n"},
            [GH, "uv tool install 'rust-just==1.0; rm -rf /'"],
        ),
        (
            {
                "justfile": "set minimum-version := '1.58.0'\n",
                "uv.lock": "",
                "pyproject.toml": '[dependency-groups]\ndev = ["pytest"]\n',
            },
            [GH, "uv tool install rust-just==1.58.0", "uv sync --locked --group dev"],
        ),
        (
            {"uv.lock": "", "pyproject.toml": '[project]\nname = "demo"\n'},
            [GH, "uv tool install rust-just", "uv sync --locked"],
        ),
        (
            {"uv.lock": "", "pyproject.toml": "not valid toml = [\n"},
            [GH, "uv tool install rust-just", "uv sync --locked"],
        ),
        ({"uv.lock": ""}, [GH, "uv tool install rust-just"]),
        (
            {"uv.lock": "", "pyproject.toml": '[tool.uv]\nrequired-version = ">=0.13.7, <0.14"\n'},
            [GH, "uv tool install rust-just", "uv tool install uv==0.13.7", "uv sync --locked"],
        ),
    ],
)
def test_default_setup(tmp_path: Path, files: dict[str, str], expected: list[str]) -> None:
    for name, content in files.items():
        (tmp_path / name).write_text(content)
    assert agy_sandbox.default_setup(tmp_path) == expected


@pytest.mark.parametrize(
    ("setup", "expected"),
    [
        ([], False),
        (["uv tool install rust-just"], False),
        (["uv tool install rust-just==1.58.0", "uv sync --locked --group dev"], True),
        (["uv sync --locked"], True),
    ],
)
def test_has_synced_env(setup: list[str], expected: bool) -> None:
    assert agy_sandbox.has_synced_env(setup) is expected


def test_setup_steps(tmp_path: Path) -> None:
    (tmp_path / "justfile").write_text("set minimum-version := '1.58.0'\n")
    (tmp_path / "uv.lock").write_text("")
    (tmp_path / "pyproject.toml").write_text('[dependency-groups]\ndev = ["pytest"]\n')
    assert agy_sandbox.setup_steps(setup_args("--isolate"), tmp_path) == [
        GH,
        "uv tool install rust-just==1.58.0",
        "uv sync --locked --group dev",
    ]
    (tmp_path / "pyproject.toml").write_text('[tool.repoutils.agy]\nsetup = ["just --version", "uv sync"]\n')
    # Without --isolate there are no setup commands, as there is no VM.
    assert agy_sandbox.setup_steps(setup_args(), tmp_path) == []
    assert agy_sandbox.setup_steps(setup_args("--isolate"), tmp_path) == ["just --version", "uv sync"]
    assert agy_sandbox.setup_steps(setup_args("--isolate", "--setup", "a", "--setup", "b"), tmp_path) == ["a", "b"]
    assert agy_sandbox.setup_steps(setup_args("--isolate", "--no-setup"), tmp_path) == []
    (tmp_path / "pyproject.toml").write_text("[tool.repoutils.agy]\nsetup = []\n")
    assert agy_sandbox.setup_steps(setup_args("--isolate"), tmp_path) == []


@pytest.mark.parametrize(
    ("argv", "message"),
    [
        (["--setup", "a"], "need --isolate"),
        (["--no-setup"], "need --isolate"),
        (["--isolate", "--setup", "a", "--no-setup"], "cannot be combined"),
    ],
)
def test_setup_steps_rejects(argv: list[str], message: str) -> None:
    with pytest.raises(ValueError, match=message):
        agy_sandbox.setup_steps(setup_args(*argv))


def test_setup_steps_rejects_a_bad_setting(tmp_path: Path) -> None:
    (tmp_path / "pyproject.toml").write_text('[tool.repoutils.agy]\nsetup = "uv sync"\n')
    with pytest.raises(config.ConfigError, match=r"\[tool.repoutils.agy\]"):
        agy_sandbox.setup_steps(setup_args("--isolate"), tmp_path)


def test_project_command(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    cmd = agy_sandbox.project_command(["bash", "-l"], ["uv sync", "echo 'a b'"])
    assert cmd[:3] == ["--mount-dir", f"{tmp_path.resolve()}:/home/agent/repo:uid=1000,gid=1000", "--"]
    assert cmd[3:5] == ["sh", "-c"]
    assert cmd[5].splitlines() == [
        "cd /home/agent/repo",
        agy_sandbox.GUEST_ENV_EXPORT,
        "printf 'Running setup command: %s\\n' 'uv sync' >&2",
        "( uv sync",
        ") || exit",
        "printf 'Running setup command: %s\\n' 'echo '\"'\"'a b'\"'\"'' >&2",
        "( echo 'a b'",
        ") || exit",
        'exec "$@"',
    ]
    assert cmd[6:] == ["_", "bash", "-l"]
    assert agy_sandbox.project_command([], [])[-2:] == ["_", "agy"]


@pytest.mark.parametrize(
    ("setup", "returncode", "stdout"),
    [
        (["echo one", "echo two # a comment"], 0, "one\ntwo\nran 1 2\n"),
        (["echo one", "false", "echo two"], 1, "one\n"),
    ],
)
def test_project_command_script(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, setup: list[str], returncode: int, stdout: str
) -> None:
    # Runs the script with this machine's sh, in tmp_path rather than the VM's repository.
    monkeypatch.setattr(agy_sandbox, "GUEST_REPO_DIR", str(tmp_path))
    cmd = agy_sandbox.project_command(["sh", "-c", 'echo ran "$@"', "x", "1", "2"], setup)
    result = subprocess.run(cmd[3:], capture_output=True, text=True, check=False)
    assert (result.returncode, result.stdout) == (returncode, stdout)
    assert "Running setup command: echo one" in result.stderr


def test_run_project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    (tmp_path / "pyproject.toml").write_text('[tool.repoutils.agy]\nsetup = ["just --version"]\n')
    monkeypatch.setattr(agy_sandbox, "volume_exists", lambda name, **_: True)

    def fake_execvp(file: str, args: list[str]) -> None:
        raise _ExecCalled(file, args)

    monkeypatch.setattr(os, "execvp", fake_execvp)
    with pytest.raises(_ExecCalled) as exc_info:
        cli.main(["agy-sandbox", "-v", "/a:/b", "--project", "--no-tty", "--", "bash"])
    cmd = exc_info.value.cmd
    assert cmd[9:] == [
        "--memory=4G",
        "-v",
        "/a:/b",
        "--no-tty",
        "--mount-dir",
        f"{tmp_path.resolve()}:/home/agent/repo:uid=1000,gid=1000",
        agy_sandbox.IMAGE,
        "--",
        "sh",
        "-c",
        cmd[-3],
        "_",
        "bash",
    ]
    assert "( just --version" in cmd[-3]

    with pytest.raises(_ExecCalled) as exc_info:
        cli.main(["agy-sandbox", "--project", "--no-setup"])
    assert "Running setup command" not in exc_info.value.cmd[-3]
    assert exc_info.value.cmd[-2:] == ["_", "agy"]


@pytest.mark.parametrize(
    ("argv", "memory"),
    [
        ([], ["--memory=6G"]),
        (["--memory", "2G"], ["--memory", "2G"]),
        (["--memory=2G"], ["--memory=2G"]),
        (["-m", "2G"], ["-m", "2G"]),
        (["-m2G"], ["-m2G"]),
    ],
)
def test_run_memory(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, argv: list[str], memory: list[str]) -> None:
    monkeypatch.chdir(tmp_path)
    (tmp_path / "pyproject.toml").write_text('[tool.repoutils.agy]\nmemory = "6G"\n')
    monkeypatch.setattr(agy_sandbox, "volume_exists", lambda name, **_: True)

    def fake_execvp(file: str, args: list[str]) -> None:
        raise _ExecCalled(file, args)

    monkeypatch.setattr(os, "execvp", fake_execvp)
    with pytest.raises(_ExecCalled) as exc_info:
        cli.main(["agy-sandbox", *argv])
    # microsandbox's own --memory replaces the setting, rather than giving the option twice.
    assert exc_info.value.cmd[9:] == [*memory, agy_sandbox.IMAGE]


def test_run_rejects_a_bad_memory_setting(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.chdir(tmp_path)
    (tmp_path / "pyproject.toml").write_text("[tool.repoutils.agy]\nmemory = 4\n")
    assert cli.main(["agy-sandbox"]) == 1
    assert "[tool.repoutils.agy] memory must be a size" in capsys.readouterr().err


def memory_args(*argv: str) -> argparse.Namespace:
    parser = argparse.ArgumentParser()
    parser.add_argument("--isolate", action="store_true")
    agy_sandbox.add_memory_argument(parser)
    return parser.parse_args(list(argv))


def test_memory(tmp_path: Path) -> None:
    assert agy_sandbox.memory(None, tmp_path) == "4G"
    (tmp_path / "pyproject.toml").write_text('[tool.repoutils.agy]\nmemory = " 8G "\n')
    assert agy_sandbox.memory(None, tmp_path) == "8G"
    assert agy_sandbox.memory(" 2048M ", tmp_path) == "2048M"
    for bad in ('""', "8", "[]"):
        (tmp_path / "pyproject.toml").write_text(f"[tool.repoutils.agy]\nmemory = {bad}\n")
        with pytest.raises(config.ConfigError, match=r"\[tool.repoutils.agy\] memory must be a size"):
            agy_sandbox.memory(None, tmp_path)
    assert agy_sandbox.memory_option("-x") == "--memory=-x"


def test_validate_memory_args() -> None:
    agy_sandbox.validate_memory_args(memory_args())
    agy_sandbox.validate_memory_args(memory_args("--isolate", "--memory", "8G"))
    with pytest.raises(ValueError, match="--memory needs --isolate"):
        agy_sandbox.validate_memory_args(memory_args("--memory", "8G"))
    with pytest.raises(ValueError, match="--memory must not be empty"):
        agy_sandbox.validate_memory_args(memory_args("--isolate", "--memory", " "))


@pytest.mark.parametrize(
    ("argv", "message"),
    [
        (["--setup", "a"], "need --project"),
        (["--no-setup", "--", "bash"], "need --project"),
        (["--project", "--setup", "a", "--no-setup"], "cannot be combined"),
    ],
)
def test_run_rejects_setup_options(argv: list[str], message: str, capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main(["agy-sandbox", *argv]) == 1
    assert message in capsys.readouterr().err


def test_microsandbox_command(monkeypatch: pytest.MonkeyPatch) -> None:
    assert agy_sandbox.microsandbox_command(None) == ["uvx", "microsandbox"]
    assert agy_sandbox.microsandbox_command(" 0.7.14 ") == ["uvx", "microsandbox==0.7.14"]
    monkeypatch.setenv(agy_sandbox.MSB_VERSION_ENV_VAR, " 0.7.13 ")
    assert agy_sandbox.microsandbox_command(None) == ["uvx", "microsandbox==0.7.13"]
    # The option wins over the environment variable.
    assert agy_sandbox.microsandbox_command("0.7.14") == ["uvx", "microsandbox==0.7.14"]
    # A blank environment variable counts as unset.
    monkeypatch.setenv(agy_sandbox.MSB_VERSION_ENV_VAR, " ")
    assert agy_sandbox.microsandbox_command(None) == ["uvx", "microsandbox"]


def test_validate_microsandbox_version() -> None:
    agy_sandbox.validate_microsandbox_version(None, isolate=False)
    agy_sandbox.validate_microsandbox_version("0.7.14")
    with pytest.raises(ValueError, match="--microsandbox-version needs --sandbox"):
        agy_sandbox.validate_microsandbox_version("0.7.14", isolate=False, needs="--sandbox")
    with pytest.raises(ValueError, match="--microsandbox-version must not be empty"):
        agy_sandbox.validate_microsandbox_version(" ")


def test_run_microsandbox_version(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    listed: list[list[str]] = []

    def fake_run(cmd: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        listed.append(cmd)
        return _completed('[{"name": "agy-auth"}]')

    def fake_execvp(file: str, args: list[str]) -> None:
        raise _ExecCalled(file, args)

    monkeypatch.setattr(subprocess, "run", fake_run)
    monkeypatch.setattr(os, "execvp", fake_execvp)
    with pytest.raises(_ExecCalled) as exc_info:
        cli.main(["agy-sandbox", "--microsandbox-version", "0.7.14", "--no-tty"])
    assert listed == [["uvx", "microsandbox==0.7.14", "volume", "list", "--format=json"]]
    assert exc_info.value.cmd[:3] == ["uvx", "microsandbox==0.7.14", "run"]
    # The option doesn't go on to `microsandbox run`.
    assert exc_info.value.cmd[9:] == ["--memory=4G", "--no-tty", agy_sandbox.IMAGE]

    monkeypatch.setenv(agy_sandbox.MSB_VERSION_ENV_VAR, "0.7.13")
    with pytest.raises(_ExecCalled) as exc_info:
        cli.main(["agy-sandbox"])
    assert exc_info.value.cmd[:3] == ["uvx", "microsandbox==0.7.13", "run"]


def test_run_rejects_an_empty_microsandbox_version(capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main(["agy-sandbox", "--microsandbox-version="]) == 1
    assert "--microsandbox-version must not be empty" in capsys.readouterr().err


def test_seed_volume_failure_names_the_microsandbox_version(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def fake_run(cmd: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        if cmd[2] == "run":
            raise subprocess.CalledProcessError(1, cmd)
        return _completed(returncode=1 if cmd[2:4] == ["volume", "remove"] else 0)

    monkeypatch.setattr(subprocess, "run", fake_run)
    with pytest.raises(subprocess.CalledProcessError):
        agy_sandbox.seed_volume("agy-auth", None, msb_cmd=["uvx", "microsandbox==0.7.14"])
    assert "`uvx microsandbox==0.7.14 volume remove agy-auth`" in capsys.readouterr().err


_GH_TOOLS = ("sh", "grep", "sha256sum", "tar", "gzip", "mkdir", "cp", "rm", "mktemp", "cat")
# The system's own tools, not wrappers that the user's PATH may put first.
_SYSTEM_PATH = os.pathsep.join(["/usr/bin", "/bin", "/usr/local/bin"])


@pytest.mark.skipif(
    any(shutil.which(tool, path=_SYSTEM_PATH) is None for tool in _GH_TOOLS),
    reason="needs the Linux tools that the guest has",
)
@pytest.mark.parametrize(
    ("machine", "checksum", "installed"),
    [("x86_64", "good", True), ("aarch64", "good", True), ("x86_64", "bad", False), ("riscv64", "good", False)],
)
def test_install_gh_step(tmp_path: Path, machine: str, checksum: str, installed: bool) -> None:
    arch = {"x86_64": "amd64", "aarch64": "arm64"}.get(machine, machine)
    name = f"gh_9.9.9_linux_{arch}"
    release = tmp_path / "release"
    (release / name / "bin").mkdir(parents=True)
    (release / name / "bin" / "gh").write_text("#!/bin/sh\necho fake gh\n")
    (release / name / "bin" / "gh").chmod(0o755)
    tarball = release / f"{name}.tar.gz"
    subprocess.run(["tar", "-czf", str(tarball), "-C", str(release), name], check=True)
    digest = hashlib.sha256(tarball.read_bytes() if checksum == "good" else b"other").hexdigest()
    (release / "gh_9.9.9_checksums.txt").write_text(
        f"{'0' * 64}  gh_9.9.9_linux_other.tar.gz\n{digest}  {name}.tar.gz\n"
    )
    tools = tmp_path / "tools"
    tools.mkdir()
    for tool in _GH_TOOLS:
        (tools / tool).symlink_to(str(shutil.which(tool, path=_SYSTEM_PATH)))
    (tools / "uname").write_text(f"#!/bin/sh\necho {machine}\n")
    # Each download is the release file that the URL ends with.
    (tools / "curl").write_text(f'#!/bin/sh\nfor url; do :; done\ncat "{release}/${{url##*/}}" > "${{url##*/}}"\n')
    for fake in ("uname", "curl"):
        (tools / fake).chmod(0o755)
    bin_dir = tmp_path / "home" / "bin"
    step = agy_sandbox.install_gh_step("9.9.9", str(bin_dir))
    assert "https://github.com/cli/cli/releases/download/v9.9.9" in step
    result = subprocess.run(
        ["sh", "-c", step], env={"PATH": str(tools)}, capture_output=True, text=True, check=False, cwd=tmp_path
    )
    assert (result.returncode == 0) == installed, result.stderr
    assert (bin_dir / "gh").is_file() == installed
    if (bin_dir / "gh").exists():
        (bin_dir / "gh").unlink()
    # In a list, as project_command runs each step, where sh ignores set -e.
    script = f"( {step}\n) || exit\necho ran"
    assert f"( {step}\n) || exit" in agy_sandbox.project_command([], [step])[-3]
    listed = subprocess.run(["sh", "-c", script], env={"PATH": str(tools)}, capture_output=True, text=True, check=False)
    assert (listed.returncode == 0) == installed, listed.stderr
    assert ("ran" in listed.stdout) == installed
    assert (bin_dir / "gh").is_file() == installed
    # With gh already on PATH, it downloads nothing.
    (tools / "gh").symlink_to(release / name / "bin" / "gh")
    (tools / "curl").write_text("#!/bin/sh\nexit 1\n")
    assert subprocess.run(["sh", "-c", step], env={"PATH": str(tools)}, check=False).returncode == 0
