"""The guest-only login volumes that the Codex and Claude Code microsandbox VMs share code for."""

import shlex
import subprocess
import sys
from collections.abc import Sequence

from repoutils.codex_agent import printable
from repoutils.commands import agy_sandbox


def ensure(volume: str, msb_cmd: Sequence[str]) -> None:
    """Create the microsandbox volume ``volume`` if it doesn't exist, empty. Never seed it from the host."""
    try:
        exists = agy_sandbox.volume_exists(volume, msb_cmd=msb_cmd)
    except FileNotFoundError as exc:
        raise RuntimeError(f"Required executable not found: {msb_cmd[0]}") from exc
    except subprocess.CalledProcessError as exc:
        details = (exc.stderr or "").strip() or f"exit code {exc.returncode}"
        raise RuntimeError(f"Failed to list microsandbox volumes: {details}") from exc
    if not exists:
        print(f"Creating microsandbox volume {volume}...", file=sys.stderr)
        subprocess.run([*msb_cmd, "volume", "create", "--quiet", volume], check=True)


def reset_script(mount: str, keep: str) -> str:
    """A shell script that deletes everything in ``mount`` but a regular file ``keep``, printing each name."""
    path = shlex.quote(keep)
    return f"""cd {shlex.quote(mount)} || exit 1
[ -L {path} ] && rm -f {path}
for entry in * .[!.]* ..?*; do
  {{ [ -e "$entry" ] || [ -L "$entry" ]; }} || continue
  [ "$entry" = {path} ] && [ -f {path} ] && continue
  printf '%s\\n' "$entry"
  rm -rf -- "$entry" || exit 1
done"""


def reset(name: str, msb_cmd: Sequence[str], *, volume: str, mount: str, keep: str, agent: str) -> None:
    """Delete everything but the login ``keep`` from ``volume``, mounted at ``mount`` in VM ``name``,
    before any setup or repository code runs in the VM, as an earlier guest could have written anything there."""
    result = subprocess.run(
        [*msb_cmd, "exec", "--no-stdin", name, "--", "sh", "-c", reset_script(mount, keep)],
        capture_output=True,
        text=True,
        # An earlier guest picks the names. One that isn't UTF-8 must not stop the reset.
        errors="replace",
        check=False,
    )
    if result.returncode:
        detail = result.stderr.strip() or f"exit code {result.returncode}"
        raise RuntimeError(f"Could not clear {agent} state in microsandbox: {printable(detail)}")
    removed = [printable(line) for line in result.stdout.splitlines() if line]
    if removed:
        print(f"Removed from {volume}, keeping only {keep}: {', '.join(removed)}", file=sys.stderr)
