"""Claude Code-specific mounts, sign-in and commands for the shared agent VM."""

import json
import shlex
import subprocess
import sys
from collections.abc import Sequence
from pathlib import Path

from repoutils import claude_agent, sandbox_volume
from repoutils.codex_agent import printable
from repoutils.commands import agy_sandbox

IMAGE = "sbx/claude:latest"
VOLUME = "claude-auth"
HOME = "/mnt/claude-auth"
CREDENTIALS = ".credentials.json"
EXECUTABLE = f"{agy_sandbox.GUEST_HOME_DIR}/.local/bin/claude"
# The image installs Claude Code under the home directory, so the login volume gets its own mount point.
# Turn off the auto-updater, so each run uses the image's Claude Code.
ENV = ["/usr/bin/env", f"CLAUDE_CONFIG_DIR={HOME}", "DISABLE_AUTOUPDATER=1"]
AUTH_MOUNT = f"{VOLUME}:{HOME}:{agy_sandbox.GUEST_UID_GID}"
AUTH_OPTIONS = ["--mount-named", AUTH_MOUNT, "--env", f"CLAUDE_CONFIG_DIR={HOME}"]
PROMPT = "/tmp/repoutils-prompt"


def create_command(name: str, options: list[str], prompt: Path, msb_cmd: Sequence[str]) -> list[str]:
    """Use a guest-only login. Never seed the volume from host credentials."""
    sandbox_volume.ensure(VOLUME, msb_cmd)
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


def login_command(msb_cmd: Sequence[str]) -> str:
    """The command that signs in to Claude Code in a VM of its own, with the login volume, as Markdown code.
    It first clears what an earlier guest left in the volume, as a run does."""
    script = sandbox_volume.login_script(HOME, CREDENTIALS, shlex.join([*ENV, EXECUTABLE, "auth", "login"]))
    cmd = [*msb_cmd, "run", "--memory=4G", *AUTH_OPTIONS, "--entrypoint", "/bin/sh", IMAGE, "--", "-c", script]
    return f"`{shlex.join(cmd)}`"


# The sign-in command resets the volume without the lock that runs take.
_ALONE = " while no other run uses the volume"


def reset_state(name: str, msb_cmd: Sequence[str]) -> None:
    """Keep only the login, before any setup or repository code runs in the new VM. Claude Code reads settings
    with hooks, ``CLAUDE.md``, skills, agents, plugins and MCP servers in ``.claude.json`` from
    CLAUDE_CONFIG_DIR, and an earlier run's guest could have written any of them."""
    sandbox_volume.reset(name, msb_cmd, volume=VOLUME, mount=HOME, keep=CREDENTIALS, agent="Claude Code")


def _authenticated(name: str, msb_cmd: Sequence[str]) -> bool:
    """Ask the guest's ``claude auth status``, which spends no model turn, whether it's signed in."""
    cmd = [*msb_cmd, "exec", "--no-stdin", name, "--", *ENV, EXECUTABLE, "auth", "status", "--json"]
    result = subprocess.run(cmd, capture_output=True, text=True, errors="replace", check=False)
    try:
        status = json.loads(result.stdout)
    except json.JSONDecodeError:
        status = None
    logged_in = status.get("loggedIn") if isinstance(status, dict) else None
    # It exits with 1 when not signed in, so read the answer rather than the exit code alone.
    if logged_in is False:
        return False
    if logged_in is True and result.returncode == 0:
        return True
    lines = result.stderr.strip().splitlines()
    detail = f": {printable(lines[-1])}" if lines else ""
    raise RuntimeError(f"Could not check Claude Code's sign-in in microsandbox (exit code {result.returncode}){detail}")


def check_login(name: str, msb_cmd: Sequence[str]) -> str:
    """Clear the login volume and check the sign-in, signing in from a terminal if needed, before any setup.
    Return the guest's Claude Code executable."""
    reset_state(name, msb_cmd)
    print("Checking Claude Code's sign-in in microsandbox...", file=sys.stderr)
    if _authenticated(name, msb_cmd):
        return EXECUTABLE
    if not (sys.stdin.isatty() and sys.stderr.isatty()):
        raise RuntimeError(
            f"Claude Code sign-in required. Retry in a terminal or sign in with {login_command(msb_cmd)}{_ALONE}."
        )
    print("Sign in to Claude Code for microsandbox using the instructions below.", file=sys.stderr)
    # The sign-in asks for a code, so it needs the terminal's input.
    result = subprocess.run(
        [*msb_cmd, "exec", "--tty", name, "--", *ENV, EXECUTABLE, "auth", "login"],
        stdout=sys.stderr,
        check=False,
    )
    if result.returncode or not _authenticated(name, msb_cmd):
        raise RuntimeError("Claude Code sign-in failed in microsandbox. Check the sign-in and retry.")
    return EXECUTABLE


def command(name: str, msb_cmd: Sequence[str], *, executable: str, model: str | None, effort: str | None) -> list[str]:
    """The command that runs Claude Code in VM ``name`` with the mounted prompt on its stdin.

    The VM and its repository mount enforce isolation, including read-only access, so Claude Code skips its
    permission checks and runs no Bash sandbox. It still loads only the guest's user settings (which the reset
    removed) and connects no ``.mcp.json`` servers."""
    # Read the mounted prompt on guest stdin. Neither shell source nor argv contains issue text.
    script = f'{agy_sandbox.GUEST_ENV_EXPORT}; exec "$@" < {PROMPT}'
    cmd = [
        *msb_cmd,
        "exec",
        "--no-stdin",
        "--workdir",
        agy_sandbox.GUEST_REPO_DIR,
        "--stream",
        name,
        "--",
        "sh",
        "-c",
        script,
        "_",
        *ENV,
        executable,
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
    ]
    if model:
        cmd.extend(["--model", model])
    if effort:
        cmd.extend(["--effort", effort])
    return cmd


def run(
    name: str, msb_cmd: Sequence[str], *, executable: str, model: str | None, effort: str | None
) -> claude_agent.Run:
    """Run Claude Code in VM ``name``, streaming progress to stderr, and return its final answer."""
    cmd = command(name, msb_cmd, executable=executable, model=model, effort=effort)
    return claude_agent.stream(
        cmd, cwd=None, source=subprocess.DEVNULL, permission_mode=None, login=login_command(msb_cmd) + _ALONE
    )
