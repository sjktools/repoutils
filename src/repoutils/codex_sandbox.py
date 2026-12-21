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
    # Name the shell rather than rely on the image's entrypoint. Bash loads BASH_ENV, which puts Codex on PATH.
    cmd = [
        *msb_cmd,
        "run",
        "--memory=4G",
        *AUTH_OPTIONS,
        "--entrypoint",
        "/bin/bash",
        IMAGE,
        "--",
        "-c",
        "codex login --device-auth",
    ]
    return f"`{shlex.join(cmd)}`"


# Delete everything in the login volume but the login itself. Codex reads instructions, skills, memories,
# rules, plugins and a .env from CODEX_HOME, and an earlier run's guest could have written any of them.
_RESET = f"""cd {HOME} || exit 1
[ -L auth.json ] && rm -f auth.json
for entry in * .[!.]* ..?*; do
  {{ [ -e "$entry" ] || [ -L "$entry" ]; }} || continue
  [ "$entry" = auth.json ] && [ -f auth.json ] && continue
  printf '%s\\n' "$entry"
  rm -rf -- "$entry" || exit 1
done"""


def reset_state(name: str, msb_cmd: Sequence[str]) -> None:
    """Keep only the login, before any setup or repository code runs in the new VM."""
    result = subprocess.run(
        [*msb_cmd, "exec", "--no-stdin", name, "--", "sh", "-c", _RESET],
        capture_output=True,
        text=True,
        # An earlier guest picks the names. One that isn't UTF-8 must not stop the reset.
        errors="replace",
        check=False,
    )
    if result.returncode:
        detail = result.stderr.strip() or f"exit code {result.returncode}"
        raise RuntimeError(f"Could not clear Codex state in microsandbox: {codex_agent.printable(detail)}")
    removed = [codex_agent.printable(line) for line in result.stdout.splitlines() if line]
    if removed:
        print(f"Removed from {VOLUME}, keeping only auth.json: {', '.join(removed)}", file=sys.stderr)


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
    reset_state(name, msb_cmd)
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
    name: str,
    msb_cmd: Sequence[str],
    *,
    executable: str,
    model: str | None,
    effort: str | None,
    read_only: bool,
    project_doc_max_bytes: int | None = None,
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
        "--ignore-rules",
        "--ephemeral",
        "--sandbox",
        "danger-full-access",
        "-c",
        'approval_policy="never"',
    ]
    if effort:
        cmd.extend(["-c", f'model_reasoning_effort="{effort}"'])
    if project_doc_max_bytes is not None:
        cmd.extend(["-c", f"project_doc_max_bytes={project_doc_max_bytes}"])
    if not read_only:
        cmd.append("--skip-git-repo-check")
    if model:
        cmd.extend(["--model", model])
    answer = codex_agent.stream([*cmd, "-"], cwd=None, env=None, source=subprocess.DEVNULL)
    if not answer or not answer.strip():
        raise RuntimeError("Codex returned no final message in microsandbox.")
    return answer
