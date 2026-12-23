"""Running Antigravity (``agy``) headless for ``issue_agent``, kept apart from it for length.

It builds agy's command, directly or in a microsandbox VM, asks agy which model it runs,
and runs it, logging the progress in its stream-json output."""

import errno
import json
import subprocess
import sys
import time
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from repoutils.commands import agy_sandbox

# Parameter keys in agy's tool_info.parameters to surface in progress logs, in priority order.
TOOL_DETAIL_KEYS = (
    "CommandLine",
    "Path",
    "TargetFile",
    "AbsolutePath",
    "DirectoryPath",
    "query",
    "Query",
    "SearchPath",
    "Url",
    "Pattern",
    "Role",
)
PATH_DETAIL_KEYS = frozenset({"Path", "TargetFile", "AbsolutePath", "DirectoryPath", "SearchPath"})
MAX_TOOL_DETAIL_LEN = 120


def _relativize_path(raw_path: str, repo_dir: Path | None) -> str:
    """Return ``raw_path`` relative to ``repo_dir`` when it lies inside it."""
    if repo_dir is None:
        return raw_path
    path = Path(raw_path)
    for base in (repo_dir, repo_dir.resolve()):
        try:
            return str(path.relative_to(base))
        except ValueError:
            continue
    return raw_path


def _format_tool_detail(step: dict[str, Any], *, repo_dir: Path | None = None) -> str | None:
    """Extract a concise one-line summary of a tool call from a ``step_update`` payload."""
    tool_info = step.get("tool_info")
    if not isinstance(tool_info, dict):
        return None
    params = tool_info.get("parameters")
    if not isinstance(params, dict):
        return None

    for key in TOOL_DETAIL_KEYS:
        raw = params.get(key)
        if not isinstance(raw, str):
            continue
        value = raw.strip()
        if not value:
            continue
        line_range = ""
        if key in PATH_DETAIL_KEYS:
            value = _relativize_path(value, repo_dir)
            start = params.get("StartLine")
            end = params.get("EndLine")
            if isinstance(start, int) and not isinstance(start, bool):
                line_range = f":{start}-{end}" if isinstance(end, int) and not isinstance(end, bool) else f":{start}-"
        # Replace control characters such as ESC, so a value can't send escape sequences to the terminal.
        detail = "".join(char if char.isprintable() else " " for char in value)
        detail = " ".join(detail.split())
        limit = MAX_TOOL_DETAIL_LEN - len(line_range)
        if len(detail) > limit:
            detail = f"{detail[: limit - 3]}..."
        return f"{detail}{line_range}"
    return None


def _handle_stream_event(event: dict[str, Any], *, repo_dir: Path | None = None) -> dict[str, Any] | None:
    """Log progress for one streaming event and return the result payload if present."""
    event_type = event.get("event")
    if event_type == "init":
        conv_id = event.get("conversation_id", "")
        print(f"[agy] started (conversation {conv_id})", file=sys.stderr)
    elif event_type == "step_update":
        step = event.get("step_update")
        if isinstance(step, dict):
            step_type = step.get("step_type", "")
            state = step.get("state", "")
            if step_type == "tool" and state == "ACTIVE":
                tool_name = step.get("tool_name") or "unknown"
                detail = _format_tool_detail(step, repo_dir=repo_dir)
                suffix = f": {detail}" if detail else "..."
                print(f"[agy] tool: {tool_name}{suffix}", file=sys.stderr)
            elif step_type == "agent_response" and state == "DONE":
                dur = step.get("duration_seconds")
                suffix = f" ({dur:.1f}s)" if isinstance(dur, int | float) else ""
                print(f"[agy] response ready{suffix}", file=sys.stderr)
    elif event_type == "result":
        raw_result = event.get("result")
        return raw_result if isinstance(raw_result, dict) else {}
    return None


def ensure_sandbox_volume(*, msb_cmd: Sequence[str] = agy_sandbox.MSB_CMD) -> None:
    """Initialize the agy-auth microsandbox volume, translating errors to RuntimeError."""
    try:
        agy_sandbox.ensure_volume(msb_cmd=msb_cmd)
    except FileNotFoundError as exc:
        raise RuntimeError(f"Required executable not found: {msb_cmd[0]}") from exc
    except subprocess.CalledProcessError as exc:
        stderr = (exc.stderr or "").strip()
        details = stderr or f"exit code {exc.returncode}"
        raise RuntimeError(f"Failed to initialize microsandbox volume: {details}") from exc


def build_antigravity_command(
    prompt: str,
    *,
    model: str | None = None,
    effort: str,
    agy_cmd: list[str],
    sandbox: bool = False,
    dangerously_skip_permissions: bool = False,
    sandbox_name: str | None = None,
    msb_cmd: Sequence[str] = agy_sandbox.MSB_CMD,
) -> list[str]:
    """Build the command to run Antigravity directly, or in the microsandbox VM
    ``sandbox_name`` with ``msb_cmd``."""
    inner_cmd = [*agy_cmd, "-p", prompt]
    if model is not None:
        inner_cmd.extend(["--model", model])
    inner_cmd.extend(["--effort", effort])
    if sandbox:
        inner_cmd.append("--sandbox")
    if dangerously_skip_permissions:
        inner_cmd.append("--dangerously-skip-permissions")
    inner_cmd.extend(["--disable-slash-commands", "--output-format", "stream-json"])
    return in_sandbox(inner_cmd, sandbox_name, msb_cmd)


def in_sandbox(inner_cmd: list[str], sandbox_name: str | None, msb_cmd: Sequence[str]) -> list[str]:
    """``inner_cmd``, run in the microsandbox VM ``sandbox_name`` with ``msb_cmd`` unless that is None."""
    if sandbox_name is None:
        return inner_cmd
    # `microsandbox run` holds back a command's output until it exits when stdin isn't a terminal,
    # but `exec --stream` passes each line on as it comes, so the progress log keeps up.
    exec_cmd = [
        *msb_cmd,
        "exec",
        "--stream",
        "--no-stdin",
        "--workdir",
        agy_sandbox.GUEST_REPO_DIR,
        sandbox_name,
    ]
    return [*exec_cmd, "--", "sh", "-c", f'{agy_sandbox.GUEST_ENV_EXPORT}; exec "$@"', "_", *inner_cmd]


def query_model(
    *,
    model: str | None,
    effort: str,
    agy_cmd: list[str],
    cwd: Path | None,
    sandbox_name: str | None = None,
    msb_cmd: Sequence[str] = agy_sandbox.MSB_CMD,
) -> tuple[str, str | None] | None:
    """The ID and optional label of the model that agy runs with for ``model`` (its default if None) and
    ``effort``, from its ``/model`` command, or None, with a warning, if that fails, as the model only goes
    into a footer."""
    inner_cmd = [*agy_cmd, "-p", "/model"]
    if model is not None:
        inner_cmd.extend(["--model", model])
    inner_cmd.extend(["--effort", effort, "--output-format", "stream-json"])
    try:
        result = subprocess.run(
            in_sandbox(inner_cmd, sandbox_name, msb_cmd),
            cwd=cwd,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=120,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        print(f"Warning: couldn't ask agy for its model: {error}", file=sys.stderr)
        return None
    for line in result.stdout.splitlines():
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue
        command = event.get("command") if isinstance(event, dict) and event.get("event") == "command_result" else None
        data = command.get("data") if isinstance(command, dict) else None
        if not isinstance(data, dict):
            continue
        model_id, label = data.get("id"), data.get("label")
        if isinstance(model_id, str) and model_id:
            return model_id, label if isinstance(label, str) and label else None
    print(f"Warning: agy's /model gave no model (exit code {result.returncode}).", file=sys.stderr)
    return None


def format_duration(seconds: float) -> str:
    """``seconds`` as whole hours, minutes and seconds, such as ``1h 2m 3s``, ``4m 5s`` or ``6s``."""
    minutes, secs = divmod(round(seconds), 60)
    hours, minutes = divmod(minutes, 60)
    if hours:
        return f"{hours}h {minutes}m {secs}s"
    return f"{minutes}m {secs}s" if minutes else f"{secs}s"


def exit_error(returncode: int, *, isolated: bool) -> str:
    """The error for agy exiting with ``returncode``, which says when a signal
    probably killed it: ``microsandbox exec`` exits with 255 for a command a
    signal killed, and ``subprocess`` gives ``-N`` for signal N."""
    if returncode < 0:
        return f"Antigravity was killed by signal {-returncode}."
    if returncode == 255 and isolated:
        return (
            "Antigravity exited with code 255, which microsandbox gives a command that a signal killed, "
            "often because the VM ran out of memory (give it more with --memory)."
        )
    return f"Antigravity exited with code {returncode}."


def stream(cmd: list[str], *, cwd: Path | None, display_repo_dir: Path, isolated: bool = False) -> str:
    """Run ``cmd``, log the progress in its stream-json output, log how long
    it ran, and return the response. ``isolated`` says ``cmd`` runs agy with
    ``microsandbox exec``."""
    start = time.monotonic()
    try:
        proc = subprocess.Popen(
            cmd,
            cwd=cwd,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=None,  # Let agy diagnostics/warnings stream directly to terminal.
            text=True,
            bufsize=1,
        )
    except FileNotFoundError as exc:
        raise RuntimeError(f"Required executable not found: {cmd[0]}") from exc
    except OSError as exc:
        if exc.errno == errno.E2BIG:
            raise RuntimeError("Prompt is too large to pass to agy on the command line.") from exc
        raise

    result_payload: dict[str, Any] | None = None
    with proc:
        try:
            assert proc.stdout is not None
            for raw_line in proc.stdout:
                line = raw_line.strip()
                if not line:
                    continue
                try:
                    event = json.loads(line)
                except json.JSONDecodeError:
                    # Surface any unexpected non-JSON line on stderr.
                    print(f"[agy] {line}", file=sys.stderr)
                    continue
                if not isinstance(event, dict):
                    print(f"[agy] {line}", file=sys.stderr)
                    continue
                payload = _handle_stream_event(event, repo_dir=display_repo_dir)
                if payload is not None:
                    result_payload = payload
            returncode = proc.wait()
        except BaseException:
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait()
            raise
    print(f"[agy] finished in {format_duration(time.monotonic() - start)}", file=sys.stderr)

    if result_payload is not None and result_payload.get("status") != "SUCCESS":
        status = result_payload.get("status")
        error_msg = result_payload.get("error") or f"status={status}"
        suffix = f" (exit code {returncode})" if returncode != 0 else ""
        raise RuntimeError(f"Antigravity headless run failed{suffix}: {error_msg}")
    if returncode != 0:
        raise RuntimeError(exit_error(returncode, isolated=isolated))
    if result_payload is None:
        raise RuntimeError("Antigravity stream ended without a final result event.")

    response = str(result_payload.get("response") or "").strip()
    if not response:
        raise RuntimeError("Antigravity returned an empty response.")
    return response
