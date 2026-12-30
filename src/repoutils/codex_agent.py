"""Run Codex on the host and check headless turns on the host or in microsandbox."""

import json
import os
import re
import subprocess
import sys
import tempfile
from collections.abc import Callable, Iterable, Sequence
from pathlib import Path
from typing import IO, Any, NamedTuple

from repoutils.commands import codex_usage

# The legacy read-only sandbox has no network setting, so a permission profile extends it with network access.
_PROFILE = "repoutils-read-only"
READ_ONLY_WITH_NETWORK = [
    "-c",
    f'default_permissions="{_PROFILE}"',
    "-c",
    f'permissions.{_PROFILE}.extends=":read-only"',
    "-c",
    f"permissions.{_PROFILE}.network.enabled=true",
]


def _setting(value: object) -> str | None:
    # Only publish identifiers, never arbitrary guest output or RPC diagnostics.
    return value if isinstance(value, str) and re.fullmatch(r"[a-zA-Z0-9_./:+-]{1,128}", value) else None


def discover(
    cmd: Sequence[str], cwd: Path | None, model: str | None, effort: str | None
) -> tuple[str | None, str | None]:
    """Resolve omitted settings for attribution without starting a turn or changing exec."""
    if model and effort:
        return model, effort
    params: dict[str, Any] = {"ephemeral": True, "sandbox": "read-only"}
    if model:
        params["model"] = model
    if effort:
        params["config"] = {"model_reasoning_effort": effort}
    try:
        with codex_usage.app_server(cmd, cwd=cwd) as rpc:
            thread = rpc.request(2, "thread/start", params)
            model = model or _setting(thread.get("model"))
            effort = effort or _setting(thread.get("reasoningEffort"))
            if model and not effort:
                page = rpc.request(3, "model/list", {"includeHidden": True})
                entries = page.get("data")
                if isinstance(entries, list):
                    for entry in entries:
                        if isinstance(entry, dict) and entry.get("model") == model:
                            effort = _setting(entry.get("defaultReasoningEffort"))
                            break
    except (EOFError, OSError, RuntimeError, subprocess.SubprocessError):
        print("Warning: could not determine all Codex defaults for the footer.", file=sys.stderr)
    return model, effort


def run(
    repo_dir: Path,
    prompt: str,
    *,
    model: str | None,
    effort: str | None,
    read_only: bool,
    project_doc_max_bytes: int | None = None,
) -> str:
    """Stream progress, keeping only the last message of a successful turn."""
    with tempfile.TemporaryDirectory(prefix="repoutils-codex-") as tmp:
        answer = Path(tmp) / "answer.md"
        cmd = [
            "codex",
            "exec",
            "--json",
            "--ephemeral",
            "--output-last-message",
            str(answer),
            *(READ_ONLY_WITH_NETWORK if read_only else ["--sandbox", "workspace-write"]),
            # Nobody can answer an approval prompt, so a user's approval_policy only adds a warning.
            "-c",
            'approval_policy="never"',
        ]
        if effort:
            cmd.extend(["-c", f'model_reasoning_effort="{effort}"'])
        if project_doc_max_bytes is not None:
            cmd.extend(["-c", f"project_doc_max_bytes={project_doc_max_bytes}"])
        env = None
        if not read_only:
            # Keep tool scratch files outside the staged copy. Only the child gets this TMPDIR.
            scratch = (Path(tmp) / "scratch").resolve()
            scratch.mkdir(mode=0o700)
            env = {**os.environ, "TMPDIR": str(scratch)}
            # implement-issue exports the working files without .git.
            # The host stages and pushes from a sibling checkout under the same temporary root.
            cmd.extend(
                [
                    "--skip-git-repo-check",
                    "-c",
                    "sandbox_workspace_write.exclude_slash_tmp=true",
                    "-c",
                    "sandbox_workspace_write.exclude_tmpdir_env_var=true",
                    "-c",
                    "sandbox_workspace_write.writable_roots=[]",
                    # Commands can read GitHub and the web, as agy's can, whatever a user's config.toml says.
                    "-c",
                    "sandbox_workspace_write.network_access=true",
                    "--add-dir",
                    str(scratch),
                ]
            )
        if model:
            cmd.extend(["--model", model])
        # Keep the prompt out of argv and avoid blocking on a full stdin pipe while reading progress.
        with tempfile.TemporaryFile() as source:
            source.write(prompt.encode())
            source.seek(0)
            stream([*cmd, "-"], cwd=repo_dir, env=env, source=source)
        response = answer.read_text(encoding="utf-8") if answer.is_file() else ""
        if not response.strip():
            raise RuntimeError("Codex returned no final message.")
        return response


def stream(cmd: list[str], *, cwd: Path | None, env: dict[str, str] | None, source: IO[bytes] | int) -> str | None:
    """Require a completed JSON turn and a successful process, locally or through msb exec."""
    turn, status = read_output(cmd, cwd=cwd, env=env, source=source, read=_progress)
    turn.check(status)
    return turn.answer


def read_output[T](
    cmd: list[str],
    *,
    cwd: Path | None,
    env: dict[str, str] | None,
    source: IO[bytes] | int,
    read: Callable[[Iterable[bytes]], T],
) -> tuple[T, int]:
    """Run ``cmd``, pass its stdout's lines to ``read`` as they come, and return what ``read`` returns and
    the exit status. If ``read`` raises, stop ``cmd`` (killing it if it doesn't exit within 5 seconds)."""
    try:
        proc = subprocess.Popen(cmd, cwd=cwd, env=env, stdin=source, stdout=subprocess.PIPE)
    except FileNotFoundError as exc:
        raise RuntimeError(f"Required executable not found: {cmd[0]}") from exc
    with proc:
        assert proc.stdout is not None
        try:
            parsed = read(proc.stdout)
            status = proc.wait()
        except BaseException:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
            raise
    return parsed, status


class _Turn(NamedTuple):
    completed: bool
    failure: str | None
    last_error: str | None
    answer: str | None

    def check(self, status: int) -> None:
        errors: list[str] = []
        if self.failure is not None:
            errors.append(f"Codex turn failed: {self.failure}")
        if status < 0:
            errors.append(f"Codex was killed by signal {-status}.")
        elif status:
            errors.append(f"Codex exited with code {status}.")
        if not errors and not self.completed:
            errors.append("Codex did not complete its turn.")
        if errors:
            if self.last_error and self.last_error != self.failure:
                errors.append(self.last_error)
            raise RuntimeError(" ".join(errors))


def _progress(lines: Iterable[bytes]) -> _Turn:
    failure = last_error = answer = None
    active = completed = False
    for line in lines:
        if not line.strip():
            continue
        event = json.loads(line)
        if not isinstance(event, dict):
            raise ValueError("Invalid Codex event.")
        kind = event.get("type")
        if kind == "error":
            # Reconnect notices can precede a successful turn.
            last_error = printable(str(event.get("message") or "Unknown Codex error"))
            print(f"Codex: {last_error}", file=sys.stderr)
        elif kind == "turn.failed":
            error = event.get("error")
            failure = printable(str(error.get("message") if isinstance(error, dict) else error or "unknown error"))
        elif kind == "turn.completed":
            active = False
            completed = True
            print(f"Codex completed its turn{_usage(event.get('usage'))}.", file=sys.stderr)
        elif kind == "turn.started":
            active = True
            answer = None
            completed = False
            print("Codex started a turn.", file=sys.stderr)
        elif kind in ("item.started", "item.completed"):
            item = event.get("item")
            if isinstance(item, dict):
                if active and kind == "item.completed" and item.get("type") == "agent_message":
                    # Older models omit phase. Keep only the last message from this turn.
                    text = item.get("text")
                    answer = text if item.get("phase") in (None, "final_answer") and isinstance(text, str) else None
                print(f"Codex {kind}: {_describe(item)}", file=sys.stderr)
    return _Turn(completed, failure, last_error, answer)


_MAX_DETAIL = 200


def _describe(item: dict[str, Any]) -> str:
    """Show messages in full and keep other progress details short."""
    kind = item.get("type")
    detail = ""
    if kind in ("error", "agent_message"):
        message = item.get("message" if kind == "error" else "text")
        if isinstance(message, str):
            detail = message
    elif kind == "command_execution":
        detail = str(item.get("command") or "")
        if isinstance(item.get("exit_code"), int):
            detail += f" (exit code {item['exit_code']})"
    elif kind == "file_change" and isinstance(changes := item.get("changes"), list):
        detail = ", ".join(
            f"{change.get('kind')} {change.get('path')}" for change in changes if isinstance(change, dict)
        )
    elif kind == "mcp_tool_call":
        detail = f"{item.get('server')}/{item.get('tool')}"
    elif kind == "web_search":
        detail = str(item.get("query") or "")
    detail = printable(detail)
    if kind not in ("error", "agent_message") and len(detail) > _MAX_DETAIL:
        detail = detail[: _MAX_DETAIL - 3] + "..."
    kind = printable(str(kind))
    return f"{kind}: {detail}" if detail else kind


def printable(text: str) -> str:
    """``text`` on one line, with control characters such as ESC replaced, so it can't send
    escape sequences to the terminal."""
    return " ".join("".join(char if char.isprintable() else " " for char in text).split())


def _usage(usage: object) -> str:
    """The token counts of a completed turn's ``usage``, as a parenthesised note, or nothing."""
    if not isinstance(usage, dict):
        return ""
    names = {"input_tokens": "input", "cached_input_tokens": "cached input", "output_tokens": "output"}
    counts = [f"{usage[key]:,} {name}" for key, name in names.items() if isinstance(usage.get(key), int)]
    return f" ({', '.join(counts)} tokens)" if counts else ""
