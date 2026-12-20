"""Codex-specific mounts, authentication and commands for the shared agent VM."""

import shlex
import subprocess
from collections.abc import Sequence
from pathlib import Path

from repoutils import codex_agent
from repoutils.commands import agy_sandbox

IMAGE = "sbx/codex:latest"
VOLUME = "codex-auth"
AUTH_MOUNT = f"{VOLUME}:{agy_sandbox.GUEST_HOME_DIR}/.codex:{agy_sandbox.GUEST_UID_GID}"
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
        raise RuntimeError(
            f"Missing {VOLUME} volume. Run `{shlex.join([*msb_cmd, 'volume', 'create', VOLUME])}` "
            f"and then {_login(msb_cmd)}."
        )
    return [
        *msb_cmd,
        "create",
        "--quiet",
        "--name",
        name,
        "--mount-named",
        AUTH_MOUNT,
        "--mount-file",
        f"{prompt}:{PROMPT}:ro,{agy_sandbox.GUEST_UID_GID}",
        *options,
        IMAGE,
    ]


def _login(msb_cmd: Sequence[str]) -> str:
    cmd = [*msb_cmd, "run", "--memory=4G", "--mount-named", AUTH_MOUNT, IMAGE, "--", "login", "--device-auth"]
    return f"`{shlex.join(cmd)}`"


def check_login(name: str, msb_cmd: Sequence[str]) -> None:
    """Check before running repository setup. Discard account information."""
    result = subprocess.run(
        [*msb_cmd, "exec", "--no-stdin", name, "--", "codex", "login", "status"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        check=False,
    )
    if result.returncode:
        raise RuntimeError(f"Could not verify Codex login in {VOLUME}. Sign in with {_login(msb_cmd)}.")


def run(name: str, msb_cmd: Sequence[str], *, model: str | None, effort: str, read_only: bool) -> str:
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
        "codex",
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
        "-c",
        f'model_reasoning_effort="{effort}"',
    ]
    if not read_only:
        cmd.append("--skip-git-repo-check")
    if model:
        cmd.extend(["--model", model])
    codex_agent.stream([*cmd, "-"], cwd=None, env=None, source=subprocess.DEVNULL)
    result = subprocess.run([*prefix, name, "--", "cat", ANSWER], capture_output=True, encoding="utf-8", check=False)
    if result.returncode or not result.stdout.strip():
        raise RuntimeError("Codex returned no final message in microsandbox.")
    return result.stdout
