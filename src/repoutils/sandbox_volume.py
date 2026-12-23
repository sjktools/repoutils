"""The guest-only login volumes that the Codex and Claude Code microsandbox VMs share code for."""

import contextlib
import shlex
import subprocess
import sys
from collections.abc import Generator, Sequence
from pathlib import Path

if sys.platform != "win32":  # pragma: no branch - Windows has no fcntl, nor microsandbox.
    import fcntl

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


def login_script(mount: str, keep: str, login: str) -> str:
    """A shell script that runs ``reset_script`` quietly, so an earlier guest's file names can't send escape
    sequences to the terminal, then execs the ``login`` command."""
    return f"{{\n{reset_script(mount, keep)}\n}} >/dev/null\nexec {login}"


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


def lock_path(volume: str) -> Path:
    """The host file that ``locked`` locks for ``volume``. Like the volume, it depends on the user alone,
    not on ``$XDG_CACHE_HOME``, so runs with different environments still take turns."""
    return Path.home() / ".cache" / "repoutils" / f"{volume}.lock"


@contextlib.contextmanager
def locked(volume: str) -> Generator[None]:
    """Hold a host lock on ``volume`` for a whole run, from before its reset until its VM is removed,
    waiting for any other run that holds it. Otherwise one run's reset deletes another's state,
    and a guest could write settings, such as hooks, that a VM running alongside it loads."""
    path = lock_path(volume)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            print(
                f"Waiting for another run that uses microsandbox volume {volume} (press Ctrl-C to stop)...",
                file=sys.stderr,
            )
            fcntl.flock(handle, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(handle, fcntl.LOCK_UN)
