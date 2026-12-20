"""Codex-specific mounts, authentication and commands for the shared agent VM."""

import re
import shlex
import subprocess
import sys
from collections.abc import Sequence
from pathlib import Path

from repoutils import codex_agent
from repoutils.commands import agy_sandbox, codex_usage

IMAGE = "sbx/codex:latest"
VOLUME = "codex-auth"
# The image installs Codex under ~/.codex/packages. Mounting over ~/.codex hides the CLI.
HOME = "/mnt/codex-auth"
ENV = ["/usr/bin/env", f"CODEX_HOME={HOME}"]
AUTH_MOUNT = f"{VOLUME}:{HOME}:{agy_sandbox.GUEST_UID_GID}"
AUTH_OPTIONS = ["--mount-named", AUTH_MOUNT, "--env", f"CODEX_HOME={HOME}"]
PROMPT = "/tmp/repoutils-prompt"
ANSWER = "/tmp/repoutils-answer.md"


def create_command(name: str, options: list[str], prompt: Path, msb_cmd: Sequence[str]) -> list[str]:
    """Use a guest-only login. Never seed the volume from host credentials."""
    try:
        exists = agy_sandbox.volume_exists(VOLUME, msb_cmd=msb_cmd)
    except FileNotFoundError as exc:
        raise RuntimeError(f"Required executable not found: {msb_cmd[0]}") from exc
    except subprocess.CalledProcessError as exc:
        details = (exc.stderr or "").strip() or f"exit code {exc.returncode}"
        raise RuntimeError(f"Failed to list microsandbox volumes: {details}") from exc
    if not exists:
        print(f"Creating microsandbox volume {VOLUME}...", file=sys.stderr)
        subprocess.run([*msb_cmd, "volume", "create", "--quiet", VOLUME], check=True)
    return [
        *msb_cmd,
        "create",
        "--quiet",
        "--name",
        name,
        *AUTH_OPTIONS,
        "--mount-file",
        f"{prompt}:{PROMPT}:ro,{agy_sandbox.GUEST_UID_GID}",
        *options,
        IMAGE,
    ]


def _login(msb_cmd: Sequence[str]) -> str:
    cmd = [*msb_cmd, "run", "--memory=4G", *AUTH_OPTIONS, IMAGE, "--", "login", "--device-auth"]
    return f"`{shlex.join(cmd)}`"


def resolve_codex(name: str, msb_cmd: Sequence[str]) -> str:
    """Keep setup-installed tools on PATH from shadowing the image's Codex."""
    # Bash loads the image's BASH_ENV. Mark the result so startup output cannot become the path.
    script = (
        'path=$(type -P codex) || { echo "codex missing from PATH=$PATH" >&2; exit 127; }; echo "repoutils-codex=$path"'
    )
    cmd = [*msb_cmd, "exec", "--no-stdin", name, "--", "/bin/bash", "-c", script]
    result = subprocess.run(cmd, capture_output=True, text=True, check=False)
    if result.returncode:
        detail = result.stderr.strip() or "no diagnostic from microsandbox"
        raise RuntimeError(f"Could not locate Codex in microsandbox (exit {result.returncode}): {detail}")
    paths = [
        line.removeprefix("repoutils-codex=")
        for line in result.stdout.splitlines()
        if line.startswith("repoutils-codex=")
    ]
    if len(paths) != 1 or not paths[0].startswith("/"):
        raise RuntimeError("Could not locate Codex in microsandbox: Bash returned no unique absolute path.")
    return paths[0]


def _authenticated(name: str, msb_cmd: Sequence[str], executable: str) -> bool:
    """Probe the guest login without reading credentials into the host or spending a model turn."""
    # A distinct guest exit status avoids treating an msb error as a missing login.
    probe = subprocess.run(
        [*msb_cmd, "exec", "--no-stdin", name, "--", "sh", "-c", f"test -s {HOME}/auth.json || exit 42"],
        check=False,
    )
    if probe.returncode == 42:
        return False
    probe.check_returncode()

    # The RPC handshake needs bidirectional pipes. The agent turn still uses --no-stdin.
    cmd = [*msb_cmd, "exec", "--stream", name, "--", *ENV, executable, "app-server"]
    try:
        with codex_usage.app_server(cmd) as rpc:
            try:
                result = rpc.request(2, "account/rateLimits/read", None)
            except codex_usage.RpcError as exc:
                # Only retry authentication for explicit rejection. A backend failure, quota
                # limit or unsupported method must not replace a working session.
                if re.search(
                    r"authentication required to read rate limits|\b401 Unauthorized\b|"
                    r"refresh_token_(?:expired|reused|revoked)|invalid_grant",
                    exc.message,
                    re.IGNORECASE,
                ):
                    return False
                raise
    except (RuntimeError, EOFError, OSError) as exc:
        # RPC errors can include response bodies or app-server stderr.
        raise RuntimeError("Could not check Codex rate limits in microsandbox. Check connectivity and retry.") from exc
    if not isinstance(result.get("rateLimits"), dict):
        raise RuntimeError("Unexpected Codex rate limits response in microsandbox.")
    return True


def check_login(name: str, msb_cmd: Sequence[str], executable: str) -> None:
    """Authenticate in the VM before any repository setup, at most once per run."""
    print("Checking Codex authentication in microsandbox...", file=sys.stderr)
    if _authenticated(name, msb_cmd, executable):
        return
    if not sys.stderr.isatty():
        raise RuntimeError(f"Codex login required. Retry in a terminal or sign in with {_login(msb_cmd)}.")
    print("Sign in to Codex for microsandbox using the device instructions below.", file=sys.stderr)
    result = subprocess.run(
        [*msb_cmd, "exec", "--stream", "--no-stdin", name, "--", *ENV, executable, "login", "--device-auth"],
        stdout=sys.stderr,
        check=False,
    )
    if result.returncode or not _authenticated(name, msb_cmd, executable):
        raise RuntimeError("Codex device login failed in microsandbox. Check device sign-in and retry.")


def discovery_command(name: str, msb_cmd: Sequence[str], executable: str) -> list[str]:
    # exec ignores user config. Avoid reporting different settings from a persistent guest config.
    script = f'{agy_sandbox.GUEST_ENV_EXPORT}; test ! -e {HOME}/config.toml && exec "$@"'
    return [
        *msb_cmd,
        "exec",
        "--stream",
        "--workdir",
        agy_sandbox.GUEST_REPO_DIR,
        name,
        "--",
        "sh",
        "-c",
        script,
        "_",
        *ENV,
        executable,
        "app-server",
    ]


def run(
    name: str, msb_cmd: Sequence[str], *, executable: str, model: str | None, effort: str | None, read_only: bool
) -> str:
    """The VM and its repository mount enforce isolation, including read-only access."""
    prefix = [*msb_cmd, "exec", "--no-stdin", "--workdir", agy_sandbox.GUEST_REPO_DIR]
    # Read the mounted prompt on guest stdin. Neither shell source nor argv contains issue text.
    script = f'{agy_sandbox.GUEST_ENV_EXPORT}; exec "$@" < {PROMPT}'
    cmd = [
        *prefix,
        "--stream",
        name,
        "--",
        "sh",
        "-c",
        script,
        "_",
        *ENV,
        executable,
        "exec",
        "--ignore-user-config",
        "--json",
        "--ephemeral",
        "--output-last-message",
        ANSWER,
        "--sandbox",
        "danger-full-access",
        "-c",
        'approval_policy="never"',
    ]
    if effort:
        cmd.extend(["-c", f'model_reasoning_effort="{effort}"'])
    if not read_only:
        cmd.append("--skip-git-repo-check")
    if model:
        cmd.extend(["--model", model])
    codex_agent.stream([*cmd, "-"], cwd=None, env=None, source=subprocess.DEVNULL)
    result = subprocess.run([*prefix, name, "--", "cat", ANSWER], capture_output=True, encoding="utf-8", check=False)
    if result.returncode or not result.stdout.strip():
        raise RuntimeError("Codex returned no final message in microsandbox.")
    return result.stdout
